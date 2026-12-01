"""Shared fixtures for ontology database tests.

The tests run against a real SurrealDB v2 over its RPC endpoint because the
schema, transactions and record links are what is under test. Set
``SURREAL_URL`` (and ``SURREAL_USER``/``SURREAL_PASSWORD``) to point at one;
otherwise the suite starts the pinned ``surrealdb/surrealdb:v2`` image on a
free local port for the session. When neither is available the tests skip,
unless ``ONTOLOGY_DB_REQUIRED=1`` turns that into a failure in CI.
"""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "surrealdb/surrealdb:v2"


def _required() -> bool:
    return os.getenv("ONTOLOGY_DB_REQUIRED") == "1"


def _missing(message: str) -> None:
    if _required():
        pytest.fail(message)
    pytest.skip(message)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _accepts_connections(port: int) -> bool:
    # A listening socket answers a TCP connect before its server is ready to
    # speak HTTP, and an empty handshake closes the websocket client with
    # "did not receive a valid HTTP response". Only a complete response to a
    # request counts, so the fixture never hands out a server mid-startup.
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as probe:
            probe.sendall(
                b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            )
            return probe.recv(16).startswith(b"HTTP/1.")
    except OSError:
        return False


def _wait_reachable(port: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _accepts_connections(port):
            return True
        time.sleep(0.2)
    return False


@dataclass
class SurrealServer:
    url: str
    user: str
    password: str
    process: subprocess.Popen | None = None

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()


def _startup_failure(log_path: Path) -> str:
    """Missing prerequisites skip; a container that starts and dies is a failure.

    The suite now starts the server before running, so a server that exits
    after accepting its port (an unsupported kernel feature, a bad command)
    can no longer be written off as "Docker is unavailable": every test then
    fails on its first connection with the server's own reason next to it.
    """
    try:
        output = log_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        output = ""
    message = f"The pinned {IMAGE} exited during startup"
    if output:
        message = f"{message}: {output[-2000:]}"
    log_path.unlink(missing_ok=True)
    if _required():
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="session")
def surreal_server() -> Iterator[SurrealServer]:
    configured = os.getenv("SURREAL_URL")
    if configured:
        yield SurrealServer(
            url=configured,
            user=os.getenv("SURREAL_USER") or "root",
            password=os.getenv("SURREAL_PASSWORD")
            or os.getenv("SURREAL_PASS")
            or "root",
        )
        return
    if shutil.which("docker") is None:
        _missing("SURREAL_URL is unset and Docker is unavailable for SurrealDB")
    try:
        version = subprocess.run(
            ["docker", "run", "--rm", IMAGE, "version"],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _missing(f"Cannot start {IMAGE}: {exc}")
    if version.returncode != 0:
        _missing(f"Cannot start {IMAGE}: {version.stderr.strip()}")
    if not version.stdout.strip().startswith("2."):
        _missing(f"The pinned image is not SurrealDB v2: {version.stdout.strip()}")
    port = _free_port()
    password = secrets.token_hex(8)
    name = f"ontology-db-{secrets.token_hex(4)}"
    log_path = Path(tempfile.gettempdir()) / f"{name}.log"
    log = log_path.open("w")
    process = subprocess.Popen(
        [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "-p",
            f"127.0.0.1:{port}:8000",
            IMAGE,
            "start",
            "--user",
            "root",
            "--pass",
            password,
            "memory",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    server = SurrealServer(
        url=f"ws://127.0.0.1:{port}/rpc",
        user="root",
        password=password,
        process=process,
    )
    try:
        if not _wait_reachable(port):
            process.kill()
            _missing(_startup_failure(log_path))
        yield server
    finally:
        server.stop()
        log.close()
        subprocess.run(
            ["docker", "rm", "-f", name],
            capture_output=True,
            check=False,
            timeout=60,
        )


@pytest.fixture()
def surreal(surreal_server: SurrealServer, monkeypatch: pytest.MonkeyPatch):
    """Point the app's repository at the server in a fresh namespace/database.

    The connection helper binds a namespace per connection, so a connection
    opened before this test keeps the previous namespace: the module-level
    client is dropped first and every test starts from an empty namespace.
    """
    namespace = f"ontology_{secrets.token_hex(6)}"
    monkeypatch.setenv("SURREAL_URL", surreal_server.url)
    monkeypatch.setenv("SURREAL_USER", surreal_server.user)
    monkeypatch.setenv("SURREAL_PASSWORD", surreal_server.password)
    monkeypatch.setenv("SURREAL_NAMESPACE", namespace)
    monkeypatch.setenv("SURREAL_DATABASE", "open_notebook")
    yield surreal_server


async def _migrate() -> None:
    from open_notebook.database.async_migrate import AsyncMigrationManager

    await AsyncMigrationManager().run_migration_up()
