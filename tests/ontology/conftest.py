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


def _wait_reachable(port: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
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
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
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
            _missing("The SurrealDB container did not accept connections")
        yield server
    finally:
        server.stop()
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
