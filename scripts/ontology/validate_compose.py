#!/usr/bin/env python3
"""Validate the resolved protected Compose model, not its YAML source."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PINNED_IMAGE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
APP_SERVICES = {"api", "worker", "frontend"}
REQUIRED_SERVICES = APP_SERVICES | {"surrealdb", "shell-init"}
EXPECTED_NETWORKS = {
    "api": {"app", "database", "endpoints"},
    "worker": {"database", "endpoints"},
    "frontend": {"app"},
    "surrealdb": {"database"},
    "model": {"endpoints"},
    "embedding": {"endpoints"},
    "parser": {"endpoints"},
    "unapproved": {"endpoints"},
}
DIRECT_SECRET_VARIABLES = {
    "OPEN_NOTEBOOK_ENCRYPTION_KEY",
    "OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN",
    "OPEN_NOTEBOOK_PASSWORD",
    "SURREAL_PASS",
    "SURREAL_PASSWORD",
}


def _service_networks(service: dict[str, Any]) -> set[str]:
    return set(service.get("networks") or {})


def _read_only_verifier_mount(service: dict[str, Any]) -> bool:
    return any(
        volume.get("target") == "/opt/open-ontologies/open-ontologies"
        and volume.get("read_only") is True
        for volume in service.get("volumes", [])
    )


def validate_config(
    config: dict[str, Any],
    *,
    allow_local_app_image: bool = False,
    hosted: bool = False,
) -> list[str]:
    """Check a resolved ontology Compose model.

    The protected model is checked by default: every network internal, every
    service on exactly its own networks. ``hosted`` checks the hosted-enabled
    override (#23) instead: the API and worker may also join an egress network
    for configured model endpoints, while every other service, the local
    parser and the local verifier keep the protected model.
    """
    errors: list[str] = []
    services = config.get("services") or {}
    networks = config.get("networks") or {}
    egress = {"egress"} if hosted else set()

    missing = sorted(REQUIRED_SERVICES - set(services))
    if missing:
        errors.append(f"missing services: {', '.join(missing)}")

    for name, network in sorted(networks.items()):
        if hosted and name == "egress":
            if network.get("internal") is True:
                errors.append("network egress is internal")
            continue
        if network.get("internal") is not True:
            errors.append(f"network {name} is not internal")

    for name, service in sorted(services.items()):
        image = service.get("image", "")
        local_app_allowed = allow_local_app_image and name in APP_SERVICES
        if not PINNED_IMAGE.fullmatch(image) and not local_app_allowed:
            errors.append(f"service {name} has an unpinned image: {image}")
        if service.get("privileged") is True:
            errors.append(f"service {name} is privileged")
        network_mode = service.get("network_mode")
        if network_mode not in {None, "none"}:
            errors.append(f"service {name} uses network_mode {network_mode}")
        if name != "shell-init" and network_mode == "none":
            errors.append(f"service {name} unexpectedly has no network")
        if name == "shell-init" and network_mode != "none":
            errors.append("shell-init must have no network")

        expected = EXPECTED_NETWORKS.get(name)
        if expected is not None and hosted and name in ("api", "worker"):
            expected = expected | egress
        if expected is not None and _service_networks(service) != expected:
            errors.append(
                f"service {name} networks are {sorted(_service_networks(service))}, "
                f"expected {sorted(expected)}"
            )

        ports = service.get("ports") or []
        expected_targets = {"api": {5055}, "frontend": {8502}}.get(name, set())
        actual_targets = {int(port.get("target", -1)) for port in ports}
        if actual_targets != expected_targets:
            errors.append(
                f"service {name} published targets are {sorted(actual_targets)}, "
                f"expected {sorted(expected_targets)}"
            )
        for port in ports:
            if port.get("host_ip") != "127.0.0.1":
                errors.append(f"service {name} has a non-loopback published port")

        environment = service.get("environment") or {}
        exposed = sorted(DIRECT_SECRET_VARIABLES & set(environment))
        if exposed:
            errors.append(
                f"service {name} has inline secret variables: {', '.join(exposed)}"
            )

        for volume in service.get("volumes") or []:
            locations = {volume.get("source"), volume.get("target")}
            if "/var/run/docker.sock" in locations:
                errors.append(f"service {name} mounts the Docker socket")

    app_images = {
        name: services.get(name, {}).get("image") for name in sorted(APP_SERVICES)
    }
    if len(set(app_images.values())) != 1:
        errors.append("api, worker, and frontend must use the same image")

    for name in ("api", "worker"):
        service = services.get(name, {})
        environment = service.get("environment") or {}
        expected_environment = {
            "CCORE_DOC_ENGINE": "simple",
            "CCORE_URL_ENGINE": "simple",
            "HF_HUB_OFFLINE": "1",
            "OPEN_NOTEBOOK_ENABLE_CRAWL4AI": "false",
            "OPEN_NOTEBOOK_ENABLE_DOCLING": "false",
            "OPEN_NOTEBOOK_ENABLE_MARKER": "false",
            "OPEN_NOTEBOOK_ONTOLOGY_ENABLED": "true",
            "OPEN_ONTOLOGIES_STORAGE_MODE": "memory",
            "TRANSFORMERS_OFFLINE": "1",
        }
        for key, expected_value in expected_environment.items():
            if environment.get(key) != expected_value:
                errors.append(f"service {name} has unsafe {key}")
        if not _read_only_verifier_mount(service):
            errors.append(f"service {name} lacks a read-only verifier mount")
        expected_hosted = "true" if hosted else None
        if environment.get("OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS") != expected_hosted:
            errors.append(
                f"service {name} has OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS "
                f"{environment.get('OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS')!r}"
            )

    api_secrets = {
        item.get("source") for item in services.get("api", {}).get("secrets", [])
    }
    if (
        not {"app_password", "encryption_key", "operator_token", "surreal_password"}
        <= api_secrets
    ):
        errors.append("api does not mount all required secrets")
    worker = services.get("worker", {})
    worker_secrets = {item.get("source") for item in worker.get("secrets", [])}
    if worker_secrets != {"encryption_key", "surreal_password"}:
        errors.append("worker secrets exceed encryption_key and surreal_password")
    worker_environment = worker.get("environment") or {}
    if "OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN_FILE" in worker_environment:
        errors.append("worker receives the operator token path")
    if services.get("frontend", {}).get("secrets"):
        errors.append("frontend receives unnecessary secrets")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "path", nargs="?", type=Path, help="resolved JSON; defaults to stdin"
    )
    parser.add_argument("--allow-local-app-image", action="store_true")
    parser.add_argument(
        "--hosted",
        action="store_true",
        help="check the hosted-enabled override (API and worker reach model endpoints)",
    )
    args = parser.parse_args()
    if args.path:
        config = json.loads(args.path.read_text(encoding="utf-8"))
    else:
        config = json.load(sys.stdin)
    errors = validate_config(
        config, allow_local_app_image=args.allow_local_app_image, hosted=args.hosted
    )
    if errors:
        print("\n".join(f"ERROR: {error}" for error in errors), file=sys.stderr)
        return 1
    print("protected Compose configuration is valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
