import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.ontology.validate_compose import validate_config

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy/ontology/docker-compose.yml"
ENV_EXAMPLE = ROOT / "deploy/ontology/.env.example"


def render_compose(*extra_args: str, env: dict[str, str] | None = None) -> dict:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is required to render the protected Compose file")
    version = subprocess.run(
        ["docker", "compose", "version"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if version.returncode:
        pytest.skip(
            "Docker Compose v2 is required to render the protected Compose file"
        )
    command = [
        "docker",
        "compose",
        "--env-file",
        str(ENV_EXAMPLE),
        *extra_args,
        "-f",
        str(COMPOSE),
        "config",
        "--format",
        "json",
    ]
    process_env = os.environ.copy()
    if env:
        process_env.update(env)
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=process_env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def resolved() -> dict:
    return render_compose()


@pytest.fixture(scope="module")
def resolved_with_fixtures() -> dict:
    return render_compose("--profile", "test")


def test_standalone_resolved_config_is_protected(resolved):
    assert validate_config(resolved) == []
    assert set(resolved["networks"]) == {"app", "database", "endpoints"}
    assert all(network["internal"] for network in resolved["networks"].values())
    assert set(resolved["services"]) == {
        "api",
        "frontend",
        "shell-init",
        "surrealdb",
        "worker",
    }


def test_test_profile_keeps_synthetic_services_internal(resolved_with_fixtures):
    assert validate_config(resolved_with_fixtures) == []
    assert {"model", "embedding", "parser", "unapproved"} <= set(
        resolved_with_fixtures["services"]
    )
    for name in ("model", "embedding", "parser", "unapproved"):
        service = resolved_with_fixtures["services"][name]
        assert set(service["networks"]) == {"endpoints"}
        assert "ports" not in service


def test_root_compose_merge_is_rejected(resolved):
    merged = render_compose("-f", str(ROOT / "docker-compose.yml"))
    errors = validate_config(merged)
    assert any("open_notebook has an unpinned image" in error for error in errors)
    assert any(
        "open_notebook has a non-loopback published port" in error for error in errors
    )
    assert any("network default is not internal" in error for error in errors)
    assert validate_config(resolved) == []


def test_local_pr_image_requires_explicit_test_exception(resolved):
    local = render_compose(env={"ONTOLOGY_APP_IMAGE": "open-notebook:ontology-pr"})
    errors = validate_config(local)
    assert sum("has an unpinned image" in error for error in errors) == 3
    assert validate_config(local, allow_local_app_image=True) == []


def test_validator_rejects_wildcard_and_direct_secret_changes(resolved):
    changed = json.loads(json.dumps(resolved))
    changed["services"]["api"]["ports"][0].pop("host_ip")
    changed["services"]["worker"]["environment"][
        "OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN"
    ] = "must-not-appear"
    changed["services"]["api"]["volumes"].append(
        {
            "type": "bind",
            "source": "/var/run/docker.sock",
            "target": "/var/run/docker.sock",
        }
    )
    errors = validate_config(changed)
    assert "service api has a non-loopback published port" in errors
    assert any("worker has inline secret variables" in error for error in errors)
    assert "service api mounts the Docker socket" in errors
