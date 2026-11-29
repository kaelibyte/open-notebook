"""
Capabilities Router

Reports the runtime availability of the opt-in heavy extraction engines
(marker, MinerU, Docling, Crawl4AI local) so the frontend can gate the
corresponding engine options and the OCR toggle. These runtimes are installed on
demand at container startup (see scripts/docker-entrypoint.sh and
docs/7-DEVELOPMENT/decisions/ADR-007-optin-runtimes.md), so this endpoint probes
what is *actually* importable/reachable rather than trusting the enable flags.

The probes themselves live in open_notebook.utils.runtime_capabilities because
the source-processing graph needs the same signal (it must not pass content-core
an engine whose runtime is absent).

Endpoints:
- GET /capabilities - Availability of marker, MinerU, Docling and Crawl4AI
"""

from fastapi import APIRouter
from loguru import logger

from api.models import CapabilitiesResponse
from open_notebook.domain.content_settings import ContentSettings
from open_notebook.utils.runtime_capabilities import (
    crawl4ai_local_ready,
    crawl4ai_remote_configured,
    docling_available,
    marker_available,
    mineru_remote_configured,
)

router = APIRouter(prefix="/capabilities", tags=["capabilities"])


async def _mineru_configured() -> bool:
    """Whether a MinerU API token is stored.

    A failure to read settings must not break the whole endpoint — the UI gates
    one engine option per flag, and reporting MinerU unavailable is the safe
    answer when its configuration cannot be determined.
    """
    try:
        settings = await ContentSettings.get_instance()
        return mineru_remote_configured(settings)
    except Exception as e:
        logger.warning(f"Could not read settings while probing MinerU: {e}")
        return False


@router.get("", response_model=CapabilitiesResponse)
async def get_capabilities():
    """Report which opt-in extraction runtimes are available in this container."""
    crawl4ai_remote = crawl4ai_remote_configured()
    crawl4ai_local = crawl4ai_local_ready()
    return CapabilitiesResponse(
        docling_available=docling_available(),
        crawl4ai_available=crawl4ai_local or crawl4ai_remote,
        crawl4ai_remote_configured=crawl4ai_remote,
        marker_available=marker_available(),
        mineru_configured=await _mineru_configured(),
    )
