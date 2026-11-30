import hashlib
import json
import os
import secrets as secret_values
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy/ontology/docker-compose.yml"
DARWIN_TEST_COMPOSE = ROOT / "deploy/ontology/docker-compose.darwin-test.yml"
ENV_EXAMPLE = ROOT / "deploy/ontology/.env.example"
CONTAINER_PROBE = ROOT / "scripts/ontology/container_probe.py"
DEFAULT_VERIFIER = ROOT / "deploy/ontology/open-ontologies-x86_64-unknown-linux-gnu"
DEFAULT_FIXTURE_IMAGE = (
    "docker.io/library/python@sha256:"
    "5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)
EXPECTED_VERIFIER_SHA256 = (
    "ead03c7148a66ea0fe01cbdaa289d47361c2a4d54619a60f805a72a2c57e81bb"
)
FIXTURE_PORTS = {
    "model": 11434,
    "embedding": 8080,
    "parser": 11235,
    "unapproved": 18080,
}


def _required() -> bool:
    return os.getenv("ONTOLOGY_INTEGRATION_REQUIRED") == "1"


def _missing(message: str) -> None:
    if _required():
        pytest.fail(message)
    pytest.skip(message)


def _api_container_state(stack: "OntologyStack") -> str:
    result = stack.compose("ps", "-a", "api", check=False, timeout=30)
    return result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _run(
    command: list[str],
    *,
    env: dict[str, str],
    timeout: int = 60,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        # A bound is a result, not a crash: probes treat a timeout as
        # unreachable and compose callers report the failure themselves.
        return subprocess.CompletedProcess(
            command, 124, stdout="", stderr=f"timed out after {error.timeout}s"
        )


@dataclass
class OntologyStack:
    project: str
    env: dict[str, str]
    temporary_directory: Path
    api_url: str
    ui_url: str
    password: str
    operator_token: str

    def isolate_protected_networks(self) -> bool:
        """Deny the protected bridges a route to the host's own services.

        Docker's default internal bridge still forwards to host services
        listening on the bridge address. The isolated gateway mode removes
        that route. Compose has no schema key for it yet, so the suite asks the
        daemon to recreate the bridges with it; fixtures can be recreated under
        the same profiles afterwards. Returns whether isolation is in effect.
        """
        isolated = True
        for network in ("app", "endpoints", "database"):
            name = f"{self.project}_{network}"
            result = _run(
                [
                    "docker",
                    "network",
                    "create",
                    "--internal",
                    "--opt",
                    "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                    "--opt",
                    "com.docker.network.bridge.gateway_mode_ipv6=isolated",
                    name,
                ],
                env=self.env,
                timeout=60,
            )
            isolated = isolated and result.returncode == 0
        if not isolated:
            return False
        # Recreate the services so they attach to the isolated bridges.
        self.compose(
            "--profile",
            "test",
            "up",
            "-d",
            "--no-build",
            "--force-recreate",
            timeout=240,
        )
        return True

    def wait_for_api(self, timeout: float = 240) -> None:
        """Point api_url at the address this stack verified as serving the API.

        The API client fixture, the runtime tests and the API URL all read this
        one value, so a stack is never reported ready on a route the tests
        cannot use.
        """
        deadline = time.monotonic() + timeout
        last_error = ""
        while time.monotonic() < deadline:
            for candidate in self.api_candidates():
                if self._health_ok(candidate):
                    self.api_url = candidate
                    return
            last_error = _api_container_state(self)
            time.sleep(2)
        raise AssertionError(
            f"API did not become healthy ({last_error})\n{self.logs()}"
        )

    def api_candidates(self) -> list[str]:
        """Loopback addresses that could serve this stack's API, verified first."""
        candidates = [self.api_url]
        for service, target in (
            ("api", "5055/tcp"),
            ("darwin-loopback-ingress", "15055/tcp"),
        ):
            published = self._published_loopback(service, target)
            if published and published not in candidates:
                candidates.append(published)
        return candidates

    def _published_loopback(self, service: str, target: str) -> str | None:
        result = self.compose("ps", "-q", service, check=False)
        container_id = result.stdout.strip().splitlines()
        if not container_id:
            return None
        published = _run(
            ["docker", "port", container_id[0], target],
            env=self.env,
            timeout=30,
        )
        if published.returncode:
            return None
        for line in published.stdout.strip().splitlines():
            address, _, port = line.rpartition(":")
            if address.startswith(("127.0.0.1", "0.0.0.0", "[::]")):
                host = "127.0.0.1" if address != "[::]" else "[::1]"
                return f"http://{host}:{port}"
        return None

    def compose(
        self,
        *args: str,
        check: bool = True,
        timeout: int = 60,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        compose_files = [COMPOSE]
        # A daemon that never publishes ports for internal-only networks needs
        # the test-only ingress. Docker Desktop always does; Linux does when the
        # suite asks for it (the protected CI job).
        if (
            sys.platform == "darwin"
            or os.environ.get("ONTOLOGY_TEST_LOOPBACK_INGRESS") == "1"
        ):
            compose_files.append(DARWIN_TEST_COMPOSE)
        file_arguments = [
            argument for path in compose_files for argument in ("-f", str(path))
        ]
        result = _run(
            [
                "docker",
                "compose",
                "--env-file",
                str(ENV_EXAMPLE),
                "-p",
                self.project,
                *file_arguments,
                *args,
            ],
            env=self.env,
            timeout=timeout,
            input_text=input_text,
        )
        if check and result.returncode:
            raise AssertionError(
                f"Compose command failed: {' '.join(args)}\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def exec_python(
        self, service: str, source: str, *args: str, timeout: int = 45
    ) -> subprocess.CompletedProcess[str]:
        return self.compose(
            "exec",
            "-T",
            service,
            "/app/.venv/bin/python",
            "-c",
            source,
            *args,
            timeout=timeout,
        )

    def logs(self) -> str:
        return self.compose(
            "--profile",
            "test",
            "logs",
            "--no-color",
            "--tail",
            "150",
            check=False,
        ).stdout

    def down(self) -> None:
        self.compose(
            "--profile",
            "test",
            "down",
            "-v",
            "--remove-orphans",
            check=False,
            timeout=90,
        )

    def network_probe(self, service: str, denied_urls: list[str]) -> dict:
        approved = [
            f"http://model:{FIXTURE_PORTS['model']}/health",
            f"http://embedding:{FIXTURE_PORTS['embedding']}/health",
            f"http://parser:{FIXTURE_PORTS['parser']}/health",
        ]
        result = self.exec_python(
            service,
            CONTAINER_PROBE.read_text(encoding="utf-8"),
            ",".join(approved),
            ",".join(denied_urls),
            timeout=60,
        )
        return json.loads(result.stdout.strip().splitlines()[-1])

    def fixture_hits(self, fixture: str) -> list[dict]:
        source = (
            "import json,urllib.request; "
            "print(json.dumps(json.load(urllib.request.urlopen("
            f"'http://{fixture}:{FIXTURE_PORTS[fixture]}/__hits'))))"
        )
        result = self.exec_python("api", source)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def gateway_url(self, port: int) -> str | None:
        result = _run(
            ["docker", "network", "inspect", f"{self.project}_endpoints"],
            env=self.env,
        )
        if result.returncode:
            return None
        network = json.loads(result.stdout)[0]
        for config in network.get("IPAM", {}).get("Config", []):
            if config.get("Gateway"):
                return f"http://{config['Gateway']}:{port}/"
        return None

    @staticmethod
    def _health_ok(url: str) -> bool:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=3) as response:
                return response.status == 200
        except Exception:
            return False

    def fixture_image(self) -> str:
        return self.env.get("ONTOLOGY_FIXTURE_IMAGE", DEFAULT_FIXTURE_IMAGE)


class _HostHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"status":"host-control"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="session")
def host_http_server() -> Iterator[int]:
    server = ThreadingHTTPServer(("0.0.0.0", 0), _HostHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="session")
def ontology_stack(host_http_server: int) -> Iterator[OntologyStack]:
    if shutil.which("docker") is None:
        _missing("Docker CLI is required for ontology integration tests")
    environment = os.environ.copy()
    docker_info = _run(
        ["docker", "info", "--format", "{{.ServerVersion}}"], env=environment
    )
    if docker_info.returncode:
        _missing("A reachable Docker daemon is required for ontology integration tests")
    compose_version = _run(["docker", "compose", "version"], env=environment)
    if compose_version.returncode:
        _missing("Docker Compose v2 is required for ontology integration tests")
    if _required() and not environment.get("ONTOLOGY_APP_IMAGE"):
        pytest.fail(
            "Set ONTOLOGY_APP_IMAGE to the locally built PR image in required mode"
        )

    verifier = Path(
        environment.get("ONTOLOGY_VERIFIER_HOST_PATH", str(DEFAULT_VERIFIER))
    ).resolve()
    if not verifier.is_file():
        _missing(f"Pinned Linux AMD64 verifier is unavailable: {verifier}")
    actual_digest = hashlib.sha256(verifier.read_bytes()).hexdigest()
    if actual_digest != EXPECTED_VERIFIER_SHA256:
        pytest.fail(f"Verifier digest mismatch for {verifier}: {actual_digest}")

    with tempfile.TemporaryDirectory(prefix="ontology-integration-") as temporary:
        temporary_path = Path(temporary)
        secret_files = {}
        for name in (
            "app_password",
            "encryption_key",
            "operator_token",
            "surreal_password",
        ):
            path = temporary_path / name
            path.write_text(secret_values.token_hex(32), encoding="utf-8")
            # The image runs as root on Docker Desktop but as an unprivileged
            # user on Linux CI, so the fixture secrets must be readable by both.
            # Production operators create their own secrets at 0400 and mount
            # them for the same user the container runs as.
            path.chmod(0o644)
            secret_files[name] = path

        environment.update(
            {
                "ONTOLOGY_APP_PASSWORD_FILE": str(secret_files["app_password"]),
                "ONTOLOGY_ENCRYPTION_KEY_FILE": str(secret_files["encryption_key"]),
                "ONTOLOGY_OPERATOR_TOKEN_FILE": str(secret_files["operator_token"]),
                "ONTOLOGY_SURREAL_PASSWORD_FILE": str(secret_files["surreal_password"]),
                "ONTOLOGY_VERIFIER_HOST_PATH": str(verifier),
                "ONTOLOGY_VERIFIER_SHA256": EXPECTED_VERIFIER_SHA256,
                "ONTOLOGY_OPERATOR_ID": "integration-operator",
                "ONTOLOGY_UI_PORT": str(_free_port()),
                "ONTOLOGY_FIXTURE_IMAGE": environment.get(
                    "ONTOLOGY_FIXTURE_IMAGE", DEFAULT_FIXTURE_IMAGE
                ),
            }
        )
        project = f"ontology-it-{os.getpid()}-{secret_values.token_hex(4)}"
        # The daemon may publish the requested port under another host port, so
        # ask the kernel for one it reports as free instead of binding a probe.
        environment["ONTOLOGY_API_PORT"] = str(_free_port())
        stack = OntologyStack(
            project=project,
            env=environment,
            temporary_directory=temporary_path,
            api_url=f"http://127.0.0.1:{environment['ONTOLOGY_API_PORT']}",
            ui_url=f"http://127.0.0.1:{environment['ONTOLOGY_UI_PORT']}",
            password=secret_files["app_password"].read_text(encoding="utf-8"),
            operator_token=secret_files["operator_token"].read_text(encoding="utf-8"),
        )
        try:
            stack.compose("--profile", "test", "up", "-d", "--no-build", timeout=240)
            stack.isolate_protected_networks()
            stack.wait_for_api()

            probe = stack.network_probe("api", [])
            unreachable = [item for item in probe["approved"] if not item["reachable"]]
            if unreachable:
                raise AssertionError(f"Synthetic services are not ready: {unreachable}")
            yield stack
        finally:
            logs = stack.logs()
            if logs:
                print(logs)
            stack.down()


@pytest.fixture(scope="session")
def api_client(ontology_stack: OntologyStack) -> Iterator[httpx.Client]:
    with httpx.Client(
        base_url=ontology_stack.api_url,
        headers={"Authorization": f"Bearer {ontology_stack.password}"},
        timeout=45,
    ) as client:
        yield client
