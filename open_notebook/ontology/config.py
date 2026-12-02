import os
import re
import shutil
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from open_notebook.utils.encryption import get_secret_from_env

EndpointRole = Literal["model", "embedding", "parser"]

#: Accepted values of ``OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE``. ``auto`` prefers
#: whatever local engine this machine actually has: Apple's Vision framework on
#: macOS, then a local Tesseract binary.
OCR_ENGINES: frozenset[str] = frozenset({"auto", "none", "vision", "tesseract"})

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"", "0", "false", "no", "off"}
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    port: int
    path_prefix: str = "/"

    @classmethod
    def parse(cls, value: str) -> "Endpoint":
        try:
            parsed = urlsplit(value.strip())
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Invalid endpoint") from exc

        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Endpoint must be an absolute HTTP(S) URL without credentials, query, or fragment"
            )

        host = parsed.hostname.lower()
        if "*" in host or any(character.isspace() for character in host):
            raise ValueError("Wildcard endpoint hosts are not allowed")
        scheme = parsed.scheme.lower()
        path_prefix = parsed.path.rstrip("/") or "/"
        return cls(
            scheme=scheme,
            host=host,
            port=port if port is not None else (443 if scheme == "https" else 80),
            path_prefix=path_prefix,
        )

    def matches(self, value: str) -> bool:
        try:
            parsed = urlsplit(value.strip())
            target_port = parsed.port
        except ValueError:
            return False
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.scheme.lower() != self.scheme
            or parsed.hostname.lower() != self.host
        ):
            return False
        port = (
            target_port
            if target_port is not None
            else (443 if self.scheme == "https" else 80)
        )
        if port != self.port:
            return False
        path = parsed.path or "/"
        return (
            self.path_prefix == "/"
            or path == self.path_prefix
            or path.startswith(f"{self.path_prefix}/")
        )


@dataclass(frozen=True)
class OntologySettings:
    enabled: bool = False
    operator_id: str | None = None
    operator_token: str | None = field(default=None, repr=False)
    model_endpoints: tuple[Endpoint, ...] = ()
    embedding_endpoints: tuple[Endpoint, ...] = ()
    parser_endpoints: tuple[Endpoint, ...] = ()
    verifier_path: str | None = None
    verifier_sha256: str | None = None
    verifier_version: str | None = None
    verifier_scratch_root: Path = Path("./data/ontology/verifier-runs")
    #: Absolute, already-resolved directory every manifest key is confined to.
    import_root: Path | None = None
    #: Office conversion command; ``None`` means no local converter is approved.
    office_converter: str | None = None
    office_converter_args: tuple[str, ...] = ()
    office_converter_timeout_seconds: int = 120
    #: OCR engine for PDF pages without a usable text layer.
    ocr_engine: str = "auto"
    ocr_languages: str | None = None
    ocr_min_chars_per_page: int = 32
    ocr_dpi: int = 200
    #: Whether ontology workflows may use configured hosted model providers.
    #: Off (the default) keeps the strict endpoint allowlist for language and
    #: embedding calls; both values allow the configured local providers.
    hosted_models: bool = False
    config_errors: tuple[str, ...] = ()

    @property
    def config_valid(self) -> bool:
        return not self.config_errors

    @property
    def operator_configured(self) -> bool:
        return bool(
            self.operator_id and self.operator_token and self.operator_token.strip()
        )

    def allows_endpoint(self, role: EndpointRole, value: str | None) -> bool:
        if not value:
            return False
        endpoints = {
            "model": self.model_endpoints,
            "embedding": self.embedding_endpoints,
            "parser": self.parser_endpoints,
        }[role]
        return any(endpoint.matches(value) for endpoint in endpoints)

    def allows_provider_endpoint(
        self, provider: str, role: EndpointRole, value: str | None
    ) -> bool:
        """Allow the explicit origins a built-in local-capable provider needs.

        Ollama and oMLX accept no per-modality base URL: when their client is
        configured entirely from the environment, Esperanto appends its own
        provider path (``/api/chat``, ``/api/embed``, ``/v1/chat/completions``)
        to the configured origin, which a deployment allowlist cannot spell.
        The allowlisted host must be the same origin, and only for these two
        providers; every OpenAI-compatible endpoint still needs an exact match.
        """
        if self.allows_endpoint(role, value):
            return True
        if provider not in ("ollama", "omlx") or not value:
            return False
        try:
            parsed = urlsplit(value.strip())
        except ValueError:
            return False
        origin = f"{parsed.scheme.lower()}://{parsed.netloc}"
        return self.allows_endpoint(role, origin)


def _parse_enabled(errors: list[str]) -> bool:
    raw = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED")
    if raw is None:
        return False
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    errors.append("enabled_flag")
    return False


def _parse_hosted_models(errors: list[str]) -> bool:
    """Whether the hosted-model policy is on for ontology language/embedding work.

    Unset keeps the protected, strict-local policy. Parser and verifier policy
    never reads this value: document parsing and Open Ontologies verification
    stay local in every deployment.
    """
    raw = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_HOSTED_MODELS")
    if raw is None:
        return False
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    errors.append("hosted_models")
    return False


def _parse_endpoints(
    variable: str, check_id: str, errors: list[str]
) -> tuple[Endpoint, ...]:
    raw = os.getenv(variable, "")
    endpoints: list[Endpoint] = []
    invalid = False
    for item in raw.split(","):
        if not item.strip():
            continue
        try:
            endpoints.append(Endpoint.parse(item))
        except ValueError:
            invalid = True
    if invalid:
        errors.append(check_id)
        return ()
    return tuple(endpoints)


def _parse_import_root(errors: list[str]) -> Path | None:
    """Resolve the import root once, at configuration time.

    Manifest keys are resolved against this exact path, never against a path
    supplied in a request, and containment is decided on the resolved form so a
    symlink inside the root cannot reach outside it.
    """
    raw = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_IMPORT_ROOT", "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        errors.append("import_root")
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        errors.append("import_root")
        return None
    if not resolved.is_dir():
        errors.append("import_root")
        return None
    return resolved


def _parse_ocr_engine(errors: list[str]) -> str:
    value = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE", "auto").strip().lower()
    if value not in OCR_ENGINES:
        errors.append("ocr_engine")
        return "auto"
    return value


def _parse_positive_int(variable: str, check_id: str, errors: list[str]) -> int | None:
    raw = os.getenv(variable, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        errors.append(check_id)
        return None
    if value <= 0:
        errors.append(check_id)
        return None
    return value


def _parse_office(errors: list[str]) -> tuple[str | None, tuple[str, ...], int]:
    raw = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER", "").strip()
    if not raw:
        return None, (), 0
    resolved = shutil.which(raw) if os.sep not in raw else raw
    if not resolved or not os.access(resolved, os.X_OK) or not os.path.isabs(resolved):
        errors.append("office_converter")
        return None, (), 0
    args = tuple(
        item
        for item in os.getenv("OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER_ARGS", "").split(
            " "
        )
        if item
    )
    timeout = _parse_positive_int(
        "OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER_TIMEOUT_SECONDS",
        "office_converter_timeout",
        errors,
    )
    return resolved, args, timeout or 120


@lru_cache(maxsize=1)
def get_ontology_settings() -> OntologySettings:
    errors: list[str] = []
    enabled = _parse_enabled(errors)
    model_endpoints = _parse_endpoints(
        "OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", "model_endpoints", errors
    )
    embedding_endpoints = _parse_endpoints(
        "OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS", "embedding_endpoints", errors
    )
    parser_endpoints = _parse_endpoints(
        "OPEN_NOTEBOOK_ONTOLOGY_PARSER_ENDPOINTS", "parser_endpoints", errors
    )

    raw_digest = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SHA256")
    digest = raw_digest.strip().lower() if raw_digest else None
    if digest and not _SHA256_RE.fullmatch(digest):
        errors.append("verifier_sha256")
        digest = None

    raw_version = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_VERSION")
    version = raw_version.strip() if raw_version and raw_version.strip() else None
    if raw_version is not None and version is None:
        errors.append("verifier_version")

    ocr_min_chars = _parse_positive_int(
        "OPEN_NOTEBOOK_ONTOLOGY_OCR_MIN_CHARS", "ocr_min_chars", errors
    )
    ocr_dpi = _parse_positive_int("OPEN_NOTEBOOK_ONTOLOGY_OCR_DPI", "ocr_dpi", errors)
    office_converter, office_args, office_timeout = _parse_office(errors)

    hosted_models = _parse_hosted_models(errors)

    operator_id = os.getenv("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_ID", "").strip() or None
    scratch_root = Path(
        os.getenv(
            "OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_SCRATCH_ROOT",
            "./data/ontology/verifier-runs",
        )
    ).expanduser()

    return OntologySettings(
        enabled=enabled,
        operator_id=operator_id,
        operator_token=get_secret_from_env("OPEN_NOTEBOOK_ONTOLOGY_OPERATOR_TOKEN"),
        model_endpoints=model_endpoints,
        embedding_endpoints=embedding_endpoints,
        parser_endpoints=parser_endpoints,
        hosted_models=hosted_models,
        verifier_path=os.getenv("OPEN_NOTEBOOK_ONTOLOGY_VERIFIER_PATH", "").strip()
        or None,
        verifier_sha256=digest,
        verifier_version=version,
        verifier_scratch_root=scratch_root,
        import_root=_parse_import_root(errors),
        office_converter=office_converter,
        office_converter_args=office_args,
        office_converter_timeout_seconds=office_timeout,
        ocr_engine=_parse_ocr_engine(errors),
        ocr_languages=os.getenv("OPEN_NOTEBOOK_ONTOLOGY_OCR_LANGUAGES", "").strip()
        or None,
        ocr_min_chars_per_page=ocr_min_chars or 32,
        ocr_dpi=ocr_dpi or 200,
        config_errors=tuple(errors),
    )


def reset_ontology_settings() -> None:
    get_ontology_settings.cache_clear()
