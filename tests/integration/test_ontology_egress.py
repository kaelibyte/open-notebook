import json

import pytest

from tests.integration.conftest import CONTAINER_PROBE, OntologyStack, _run

pytestmark = pytest.mark.integration


def _ordinary_network_control(
    stack: OntologyStack, url: str, *, host_alias: bool = False
) -> None:
    command = ["docker", "run", "--rm", "--network", "bridge"]
    if host_alias:
        command.extend(["--add-host", "host.docker.internal:host-gateway"])
    command.extend(
        [
            stack.fixture_image(),
            "python",
            "-c",
            CONTAINER_PROBE.read_text(encoding="utf-8"),
            url,
            "",
            "30",
        ]
    )
    result = _run(command, env=stack.env, timeout=45)
    if result.returncode:
        raise AssertionError(f"Positive control failed: {result.stderr}")
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["approved"][0]["reachable"], (
        f"Ordinary Docker networking could not reach {url}; "
        "negative protected-network results would be vacuous"
    )


def test_public_internet_positive_control(ontology_stack: OntologyStack):
    _ordinary_network_control(ontology_stack, "https://example.com/")


def test_host_bridge_positive_control(
    ontology_stack: OntologyStack, host_http_server: int
):
    _ordinary_network_control(
        ontology_stack,
        f"http://host.docker.internal:{host_http_server}/",
        host_alias=True,
    )


def test_protected_bridges_are_internal_with_isolated_gateways(
    ontology_stack: OntologyStack,
):
    # Re-checked here because this is the property that keeps API and worker
    # away from host services; the stack verified it before the probes ran.
    ontology_stack.verify_protected_networks()


@pytest.mark.parametrize("service", ["api", "worker"])
def test_api_and_worker_namespaces_allow_only_internal_fixtures(
    ontology_stack: OntologyStack, host_http_server: int, service: str
):
    denied = [
        "http://example.com/",
        "https://example.com/",
        "http://1.1.1.1/",
        "https://1.1.1.1/",
        f"http://host.docker.internal:{host_http_server}/",
    ]
    report = ontology_stack.network_probe(service, denied)
    assert all(item["reachable"] for item in report["approved"]), report
    # The protected bridges have isolation on, so no denied destination may
    # answer, including the bridge addresses that would otherwise forward to
    # host services. There is no status-code exception.
    assert not [item for item in report["denied"] if item["reachable"]], report


@pytest.mark.parametrize("service", ["api", "worker"])
def test_unapproved_internal_endpoint_is_rejected_by_policy_hook(
    ontology_stack: OntologyStack, service: str
):
    """This is a same-image/netns policy hook, not proof inside the service process."""
    before = len(ontology_stack.fixture_hits("unapproved"))
    source = """
from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.local_only import guard_resolved_model
try:
    guard_resolved_model(
        'openai_compatible', 'language', {'base_url': 'http://unapproved:18080/v1'}
    )
except ConfigurationError:
    print('rejected')
else:
    raise AssertionError('unapproved endpoint was accepted')
"""
    result = ontology_stack.exec_python(service, source)
    assert "rejected" in result.stdout
    after = len(ontology_stack.fixture_hits("unapproved"))
    assert after == before, "The policy hook sent a request to the unapproved service"


def test_running_containers_have_no_host_or_wildcard_networking(
    ontology_stack: OntologyStack,
):
    identifiers = ontology_stack.compose("--profile", "test", "ps", "-q").stdout.split()
    assert identifiers
    result = _run(
        ["docker", "inspect", *identifiers], env=ontology_stack.env, timeout=30
    )
    containers = json.loads(result.stdout)
    for container in containers:
        name = container["Name"]
        host_config = container["HostConfig"]
        assert host_config["NetworkMode"] != "host", name
        assert not host_config["Privileged"], name
        allowed_ports = {"5055/", "8502/"}
        if "darwin-loopback-ingress" in name:
            allowed_ports = {"15055/", "18502/"}
        for port, bindings in (host_config.get("PortBindings") or {}).items():
            if any(port.startswith(prefix) for prefix in allowed_ports):
                assert bindings
                assert all(binding["HostIp"] == "127.0.0.1" for binding in bindings), (
                    name
                )
            else:
                raise AssertionError(f"Unexpected published port {port} on {name}")
