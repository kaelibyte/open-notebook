from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from open_notebook.ontology.config import OntologySettings, get_ontology_settings
from open_notebook.utils.encryption import get_secret_from_env


@dataclass(frozen=True)
class AskModelReadiness:
    """Which models an ontology Ask workflow can use in this deployment.

    ``usable`` names the model roles that resolve and satisfy the model
    policy: the three Ask roles (``strategy``, ``answer``, ``final_answer``)
    and ``embedding``. ``keyword_and_graph_ready`` says the workflow can still
    answer without an embedding model, which only optional vector discovery
    needs.
    """

    usable: tuple[str, ...] = ()
    missing: tuple[str, ...] = ("strategy", "answer", "final_answer", "embedding")
    policy: str = "unavailable"

    def as_response(self) -> dict:
        return {
            "usable": list(self.usable),
            "missing": list(self.missing),
            "keyword_and_graph_ready": all(
                role in self.usable for role in ("strategy", "answer", "final_answer")
            ),
            "embedding_ready": "embedding" in self.usable,
            "policy": self.policy,
        }


async def evaluate_ask_models(
    settings: OntologySettings | None = None,
    *,
    strategy_model: Any = None,
    answer_model: Any = None,
    final_answer_model: Any = None,
) -> AskModelReadiness:
    """Report whether the models an ontology Ask needs are usable here.

    A request's own models are judged when they are passed; otherwise the
    default Tools (or Chat) model stands in for all three Ask roles. The
    embedding model is the default embedding model. Keyword and graph
    retrieval never needs it.
    """
    from open_notebook.ai.models import DefaultModels, Model
    from open_notebook.ontology.local_only import guard_model_record

    settings = settings if settings is not None else get_ontology_settings()
    policy = "hosted" if settings.hosted_models else "strict_local"
    if not settings.enabled:
        return AskModelReadiness(usable=(), policy="disabled")

    usable: list[str] = []
    requested = {
        "strategy": strategy_model,
        "answer": answer_model,
        "final_answer": final_answer_model,
    }
    defaults = None
    try:
        defaults = await DefaultModels.get_instance()
    except Exception:
        logger.debug("Ontology Ask defaults could not be loaded")

    for role, model in requested.items():
        if model is None and defaults is not None:
            model_id = defaults.default_tools_model or defaults.default_chat_model
            model = await _load_model(Model, model_id)
        if model is None or getattr(model, "type", None) != "language":
            continue
        try:
            await guard_model_record(model, settings=settings)
            usable.append(role)
        except Exception:
            logger.debug(f"Ontology Ask {role} model is not usable here")

    embedding_model = None
    if defaults is not None and defaults.default_embedding_model:
        embedding_model = await _load_model(Model, defaults.default_embedding_model)
    if embedding_model is not None and getattr(embedding_model, "type", None) == (
        "embedding"
    ):
        try:
            await guard_model_record(embedding_model, settings=settings)
            usable.append("embedding")
        except Exception:
            logger.debug("Ontology embedding model is not usable here")

    missing = tuple(
        role
        for role in ("strategy", "answer", "final_answer", "embedding")
        if role not in usable
    )
    return AskModelReadiness(usable=tuple(usable), missing=missing, policy=policy)


async def _load_model(model_class: Any, model_id: Any) -> Any:
    if not model_id:
        return None
    try:
        return await model_class.get(model_id)
    except Exception:
        return None


@dataclass(frozen=True)
class OntologyReadiness:
    enabled: bool
    import_ready: bool
    ask_ready: bool
    publication_ready: bool
    checks: dict[str, bool] = field(default_factory=dict)
    issues: tuple[str, ...] = ()

    def as_response(self) -> dict:
        return {
            "enabled": self.enabled,
            "import_ready": self.import_ready,
            "ask_ready": self.ask_ready,
            "publication_ready": self.publication_ready,
            "checks": dict(self.checks),
            "issues": list(self.issues),
        }

    @property
    def import_issues(self) -> tuple[str, ...]:
        return self._failing(
            "app_password",
            "config_valid",
            "parser_selection_local",
            "parser_runtime",
        )

    @property
    def ask_issues(self) -> tuple[str, ...]:
        return self._failing(
            "app_password",
            "config_valid",
            "ask_models_local",
            "ask_embedding_local",
        )

    @property
    def publication_issues(self) -> tuple[str, ...]:
        return self._failing(
            "app_password",
            "config_valid",
            "operator_identity",
            "operator_credential",
            "verifier_configured",
            "verifier_digest",
            "verifier_preflight",
            "evidence_store",
        )

    def _failing(self, *check_ids: str) -> tuple[str, ...]:
        return tuple(
            check_id for check_id in check_ids if not self.checks.get(check_id, False)
        )


async def _local_file_import_checks() -> dict[str, bool]:
    from open_notebook.domain.content_settings import ContentSettings
    from open_notebook.ontology.parser_policy import evaluate_parser_readiness

    try:
        content_settings = await ContentSettings.get_instance()
        return evaluate_parser_readiness(content_settings)
    except Exception:
        logger.debug("Ontology parser readiness could not be evaluated")
        return {"parser_selection_local": False, "parser_runtime": False}


async def _ask_default_checks() -> dict[str, bool]:
    """The default Ask models, judged by the policy this deployment runs."""
    readiness = await evaluate_ask_models()
    return {
        "ask_models_local": all(
            role in readiness.usable for role in ("strategy", "answer", "final_answer")
        ),
        "ask_embedding_local": "embedding" in readiness.usable,
    }


async def _evidence_store_check() -> bool:
    """Can the review keep the evidence it binds an approval to?

    The review writes a content-addressed verification bundle before it
    records a decision, so a deployment whose decision tables are missing (a
    database migrated only partly) would record an approval whose evidence it
    cannot keep. Publication refuses rather than losing it.
    """
    from open_notebook.database.repository import repo_query

    try:
        rows = await repo_query("INFO FOR DB;")
    except Exception:
        logger.debug("Ontology evidence store could not be evaluated")
        return False
    tables = rows.get("tables") if isinstance(rows, dict) else None
    return isinstance(tables, dict) and {
        "ontology_snapshot_review",
        "ontology_snapshot_publication",
        "ontology_verification_bundle",
    }.issubset(tables)


def _publication_checks(settings: OntologySettings) -> dict[str, bool]:
    from open_notebook.ontology.verifier import get_verifier_status

    try:
        status = get_verifier_status(settings)
        return {
            "verifier_configured": status.configured,
            "verifier_digest": status.digest_ok,
            "verifier_preflight": status.preflight_ok,
        }
    except Exception:
        logger.debug("Ontology verifier status could not be evaluated")
        return {
            "verifier_configured": False,
            "verifier_digest": False,
            "verifier_preflight": False,
        }


async def evaluate_readiness(
    settings: OntologySettings | None = None,
) -> OntologyReadiness:
    settings = settings or get_ontology_settings()
    if not settings.enabled:
        return OntologyReadiness(
            enabled=False,
            import_ready=False,
            ask_ready=False,
            publication_ready=False,
        )

    checks = {
        "app_password": bool(get_secret_from_env("OPEN_NOTEBOOK_PASSWORD")),
        "operator_identity": bool(settings.operator_id),
        "operator_credential": bool(
            settings.operator_token and settings.operator_token.strip()
        ),
        "config_valid": settings.config_valid,
    }
    checks.update(await _local_file_import_checks())
    checks.update(await _ask_default_checks())
    checks.update(_publication_checks(settings))
    checks["evidence_store"] = await _evidence_store_check()

    import_checks = (
        "app_password",
        "config_valid",
        "parser_selection_local",
        "parser_runtime",
    )
    ask_checks = (
        "app_password",
        "config_valid",
        "ask_models_local",
        "ask_embedding_local",
    )
    publication_checks = (
        "app_password",
        "config_valid",
        "operator_identity",
        "operator_credential",
        "verifier_configured",
        "verifier_digest",
        "verifier_preflight",
        "evidence_store",
    )
    issues = tuple(check_id for check_id, passed in checks.items() if not passed)
    return OntologyReadiness(
        enabled=True,
        import_ready=all(checks[check_id] for check_id in import_checks),
        ask_ready=all(checks[check_id] for check_id in ask_checks),
        publication_ready=all(checks[check_id] for check_id in publication_checks),
        checks=checks,
        issues=issues,
    )


async def log_startup_readiness() -> None:
    """Log failing check IDs once at startup; never log configuration values."""
    readiness = await evaluate_readiness()
    if not readiness.enabled:
        return
    if not (
        readiness.import_ready and readiness.ask_ready and readiness.publication_ready
    ):
        logger.warning(
            "Ontology mode is enabled but not fully ready; failing checks: "
            + ", ".join(readiness.issues)
        )


async def preflight_verifier_on_startup() -> None:
    from open_notebook.ontology.verifier import preflight_verifier

    settings = get_ontology_settings()
    if not settings.enabled:
        return
    try:
        preflight_verifier(settings)
    except Exception:
        logger.warning("Ontology verifier preflight failed")
