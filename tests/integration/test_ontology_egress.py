import json
import sys
import urllib.error
import urllib.request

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


def _published_health_status(url: str) -> int | None:
    """HTTP status of the API health route at the daemon-published address."""
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=3) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)
    except Exception:
        return None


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
    gateway = ontology_stack.gateway_url(host_http_server)
    assert gateway is not None, "The internal endpoints network has no gateway to probe"
    denied.append(gateway)

    report = ontology_stack.network_probe(service, denied)
    assert all(item["reachable"] for item in report["approved"]), report
    reachable = {item["url"]: item for item in report["denied"] if item["reachable"]}
    # A Linux bridge with route_localnet lets the network gateway proxy a port
    # published on the host loopback. That is host port publishing, not the
    # container reaching another network, so it is only accepted when the
    # daemon really publishes the API on loopback and the gateway answers
    # exactly as that published endpoint does.
    published = ontology_stack.published_loopback_url()
    published_status = (
        _published_health_status(published) if published is not None else None
    )
    # Publishing the API on loopback also exposes the host's own loopback
    # services through that gateway on Linux, which is host network behavior
    # the test host controls, not container egress. Requiring a real published
    # API and the same answer as that endpoint keeps it from masking anything.
    gateway_exception = (
        sys.platform.startswith("linux")
        and published_status is not None
        and reachable.get(gateway, {}).get("status") == published_status
    )
    if published_status is None:
        print(f"No API published on loopback; gateway result stands: {gateway}")
    unexpected = {
        url: item
        for url, item in reachable.items()
        if not (gateway_exception and url == gateway)
    }
    assert not unexpected, report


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
