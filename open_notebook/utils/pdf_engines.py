"""
PDF extraction engines and their fallback chain.

Open Notebook delegates extraction to content-core, which offers only
``auto``/``simple``/``docling`` for documents. This module adds two PDF engines
that give better structured markdown (tables, formulas, multi-column layouts)
for the PDFs people actually upload:

- ``marker`` (marker-pdf) runs locally. It is the default.
- ``mineru`` calls the hosted MinerU API (mineru.net) over HTTP.

Why MinerU is remote rather than local: the two libraries cannot share a Python
environment. marker requires ``pdftext``, which pins ``pypdfium2`` to an exact
version, while every MinerU release from 4.1 onwards requires a newer one. A
local MinerU would mean a second container; the hosted API needs no install and
follows the same "remote service, configured by env var" shape as
``CRAWL4AI_API_URL`` in ``runtime_capabilities``.

Fallback is explicit and ordered: marker, then MinerU (only when configured),
then content-core's pdfplumber path. A failing engine is logged and the next one
is tried, so one broken engine cannot fail an ingestion.
"""

import asyncio
import io
import os
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Optional

import httpx
from content_core.common import ExtractionOutput
from loguru import logger

# The MinerU engine talks to the hosted API, so its token is a secret: it lives
# in ContentSettings (encrypted at rest), not in the environment.
mineru_api_base_url = "https://mineru.net"

# Marker downloads its models on first use. It resolves the cache through
# XDG_CACHE_HOME (not HF_HOME), so without this a container would re-download
# ~1 GB of weights on every recreate. The container sets it to /app/data,
# which is the mounted volume.
MARKER_CACHE_VAR = "XDG_CACHE_HOME"

# MinerU's hosted API caps uploads; fail fast with a clear message instead of
# streaming a file the service will reject.
MINERU_MAX_UPLOAD_BYTES = 200 * 1024 * 1024

# A PDF the hosted API is still parsing blocks a worker; give up rather than
# pin a background slot indefinitely.
MINERU_TIMEOUT_SECONDS = float(os.environ.get("MINERU_TIMEOUT_SECONDS", "600"))
MINERU_POLL_INTERVAL_SECONDS = 3.0


class PdfEngineError(Exception):
    """An engine could not produce text for this document.

    Carries the engine name so the caller can log which link in the fallback
    chain failed instead of a generic extraction error.
    """

    def __init__(self, engine: str, message: str):
        super().__init__(f"{engine}: {message}")
        self.engine = engine
        self.message = message


def marker_cache_dir() -> Path:
    """Where marker keeps downloaded models, honouring XDG_CACHE_HOME."""
    base = os.environ.get(MARKER_CACHE_VAR)
    if base:
        return Path(base) / "datalab"
    return Path.home() / ".cache" / "datalab"


def _ensure_marker_cache() -> None:
    """Point marker's cache at a writable, persistent location.

    Done at extraction time rather than import time so a missing or read-only
    path degrades to marker's default instead of breaking module import.
    """
    if not os.environ.get(MARKER_CACHE_VAR):
        return
    try:
        marker_cache_dir().mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning(
            f"Could not prepare marker cache at {marker_cache_dir()} ({e}); "
            f"marker will use its default cache location"
        )


# Models are process-wide and expensive to build; one slot per process.
_marker_models: dict[str, object] = {}


# --------------------------------------------------------------------------- #
# marker
# --------------------------------------------------------------------------- #


def extract_pdf_marker(file_path: str) -> ExtractionOutput:
    """Extract a PDF with marker-pdf, locally.

    Blocking CPU work: callers run this through a thread.
    """
    _ensure_marker_cache()

    try:
        from marker.converters.pdf import PdfConverter
        from marker.models import create_model_dict
        from marker.output import text_from_rendered
    except ImportError as e:
        raise PdfEngineError(
            "marker",
            f"not installed ({e}); enable it with OPEN_NOTEBOOK_ENABLE_MARKER",
        ) from e

    models = _marker_models.get("value")
    if models is None:
        logger.info("Loading marker models (first use downloads weights)")
        models = create_model_dict()
        _marker_models["value"] = models

    converter = PdfConverter(artifact_dict=models)
    rendered = converter(file_path)
    text, _ext, _images = text_from_rendered(rendered)

    if not text or not text.strip():
        raise PdfEngineError("marker", "produced no text (empty or unreadable PDF)")

    return ExtractionOutput(
        content=text,
        source_type="file",
        identified_type="application/pdf",
    )


# --------------------------------------------------------------------------- #
# MinerU (hosted API)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class MinerUConfig:
    """Everything needed to call the hosted MinerU API for one extraction."""

    token: str
    base_url: str = mineru_api_base_url


async def extract_pdf_mineru(file_path: str, config: MinerUConfig) -> ExtractionOutput:
    """Extract a PDF through the hosted MinerU API.

    Flow (https://mineru.net/apiManage/docs):

    1. ``POST /api/v4/file-urls/batch`` asks for a pre-signed upload URL. This is
       used instead of ``/api/v4/extract/task`` because that endpoint takes a
       publicly reachable file URL, which a local upload never has.
    2. ``PUT`` the bytes to that URL. The service picks the file up on its own.
    3. Poll ``GET /api/v4/extract/task/{batch_id}`` until the state is terminal.
    4. Download ``full_zip_url`` and read the markdown out of the archive.

    Only reached when marker failed or the caller selected MinerU explicitly.
    """
    size = os.path.getsize(file_path)
    if size > MINERU_MAX_UPLOAD_BYTES:
        raise PdfEngineError(
            "mineru",
            f"file is {size // (1024 * 1024)} MiB, above the API's "
            f"{MINERU_MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit",
        )

    headers = {"Authorization": f"Bearer {config.token}"}
    base = config.base_url.rstrip("/")

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        batch_id, upload_url = await _mineru_request_upload_url(
            client, base, headers, file_path
        )
        await _mineru_upload(client, upload_url, file_path)
        zip_url = await _mineru_wait_for_result(client, base, headers, batch_id)
        text = await _mineru_download_markdown(client, zip_url)

    if not text or not text.strip():
        raise PdfEngineError("mineru", "returned an empty markdown document")

    return ExtractionOutput(
        content=text,
        source_type="file",
        identified_type="application/pdf",
    )


async def _mineru_request_upload_url(
    client: httpx.AsyncClient, base: str, headers: dict[str, str], file_path: str
) -> tuple[str, str]:
    """Ask for a pre-signed upload URL. Returns (batch_id, upload_url)."""
    payload = {
        "files": [{"name": Path(file_path).name}],
        # vlm is the API's recommended model and handles scans and complex
        # layouts, which is exactly the case marker fails on.
        "model_version": "vlm",
    }
    try:
        response = await client.post(
            f"{base}/api/v4/file-urls/batch", headers=headers, json=payload
        )
        response.raise_for_status()
        body = response.json()
    except httpx.HTTPError as e:
        raise PdfEngineError("mineru", f"could not request an upload URL: {e}") from e
    except ValueError as e:
        raise PdfEngineError(
            "mineru", "upload URL request returned a non-JSON response"
        ) from e

    if body.get("code") != 0:
        raise PdfEngineError(
            "mineru", f"upload URL rejected: {body.get('msg') or 'unknown error'}"
        )

    data = body.get("data") or {}
    urls = data.get("file_urls") or []
    batch_id = data.get("batch_id")
    if not urls or not batch_id:
        raise PdfEngineError(
            "mineru", "upload URL response was missing a URL or batch id"
        )
    return str(batch_id), urls[0]


async def _mineru_upload(client: httpx.AsyncClient, url: str, file_path: str) -> None:
    """PUT the raw bytes to the pre-signed URL.

    Deliberately no Content-Type header: the API documentation warns that
    setting one makes the upload fail.
    """
    try:
        with open(file_path, "rb") as f:
            response = await client.put(url, content=f, timeout=httpx.Timeout(300.0))
        response.raise_for_status()
    except (httpx.HTTPError, OSError) as e:
        raise PdfEngineError("mineru", f"file upload failed: {e}") from e


async def _mineru_wait_for_result(
    client: httpx.AsyncClient, base: str, headers: dict[str, str], batch_id: str
) -> str:
    """Poll the task until it finishes; return the result archive URL."""
    deadline = asyncio.get_running_loop().time() + MINERU_TIMEOUT_SECONDS

    while True:
        if asyncio.get_running_loop().time() > deadline:
            raise PdfEngineError(
                "mineru",
                f"timed out after {int(MINERU_TIMEOUT_SECONDS)}s waiting for the parse",
            )
        try:
            response = await client.get(
                f"{base}/api/v4/extract/task/{batch_id}", headers=headers
            )
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPError as e:
            raise PdfEngineError("mineru", f"status request failed: {e}") from e
        except ValueError as e:
            raise PdfEngineError("mineru", "status request returned non-JSON") from e

        if body.get("code") != 0:
            raise PdfEngineError(
                "mineru", f"status rejected: {body.get('msg') or 'unknown error'}"
            )

        data = body.get("data") or {}
        state = data.get("state")
        if state == "done":
            zip_url = data.get("full_zip_url")
            if not zip_url:
                raise PdfEngineError("mineru", "finished without a result URL")
            return zip_url
        if state == "failed":
            raise PdfEngineError(
                "mineru", f"parse failed: {data.get('err_msg') or 'unspecified reason'}"
            )

        await asyncio.sleep(MINERU_POLL_INTERVAL_SECONDS)


async def _mineru_download_markdown(client: httpx.AsyncClient, zip_url: str) -> str:
    """Download the result archive and return its markdown member."""
    try:
        response = await client.get(zip_url, timeout=httpx.Timeout(120.0))
        response.raise_for_status()
        payload = response.content
    except httpx.HTTPError as e:
        raise PdfEngineError("mineru", f"result download failed: {e}") from e

    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            return _markdown_from_zip(archive)
    except zipfile.BadZipFile as e:
        raise PdfEngineError("mineru", "result was not a valid ZIP archive") from e


# The hosted API documents its markdown entry as ``full.md``; the local SDK
# writes ``markdown.md``. Accept either so a change on their side, or a
# self-hosted MinerU, does not silently produce an empty source.
_MARKDOWN_MEMBER_NAMES = ("full.md", "markdown.md", "README.md")


def _markdown_from_zip(archive: zipfile.ZipFile) -> str:
    """Return the document markdown from a MinerU result archive.

    Prefers the documented members, then falls back to any .md that is not
    buried in the images directory.
    """
    names = archive.namelist()
    for candidate in _MARKDOWN_MEMBER_NAMES:
        if candidate in names:
            return archive.read(candidate).decode("utf-8", errors="replace")

    for name in names:
        if name.lower().endswith(".md") and not name.startswith("images/"):
            return archive.read(name).decode("utf-8", errors="replace")

    raise PdfEngineError(
        "mineru", f"result archive contained no markdown (members: {names[:5]})"
    )


# --------------------------------------------------------------------------- #
# Engine selection and fallback
# --------------------------------------------------------------------------- #

# Engines that replace content-core's PDF path. Anything else is handled by
# content-core itself.
NATIVE_PDF_ENGINES = ("marker", "mineru")


def is_native_pdf_engine(engine: Optional[str]) -> bool:
    """Whether ``engine`` names a PDF engine implemented here."""
    if not engine:
        return False
    return engine.strip().lower() in NATIVE_PDF_ENGINES


def pdf_engine_chain(engine: Optional[str], *, allow_remote: bool = True) -> list[str]:
    """Ordered engines to try for a PDF, given the persisted setting.

    ``mineru`` starts at MinerU and does not retry marker, because the user
    chose it. Everything else starts at marker. MinerU is only appended when a
    caller will actually provide it (see ``extract_pdf``), so an unconfigured
    MinerU never appears in the chain. ``allow_remote=False`` removes the hosted
    MinerU link while retaining the local marker and content-core fallback.
    """
    selected = (engine or "").strip().lower()
    chain = ["mineru"] if selected == "mineru" else ["marker", "mineru"]
    if not allow_remote:
        return [name for name in chain if name != "mineru"]
    return chain


async def extract_pdf(
    file_path: str,
    *,
    engine: Optional[str],
    mineru: Optional[MinerUConfig],
    content_core_fallback: Callable[[], Awaitable[ExtractionOutput]],
    allow_remote: bool = True,
) -> ExtractionOutput:
    """Extract a PDF, walking the fallback chain from the selected engine.

    A link that fails is logged with its engine name and the next one runs, so
    an operator can see which engine actually produced the text. MinerU is
    skipped entirely when ``mineru`` is None (no token configured) — the chain
    then goes straight to content-core, which keeps ingestion working.

    ``content_core_fallback`` runs last and its exceptions propagate unchanged.
    """
    for name in pdf_engine_chain(engine, allow_remote=allow_remote):
        if name == "marker":
            try:
                result = await asyncio.to_thread(extract_pdf_marker, file_path)
                logger.info("Extracted PDF with marker")
                return result
            except PdfEngineError as e:
                logger.warning(
                    f"marker could not extract this PDF, trying the next engine ({e.message})"
                )
            except Exception as e:
                # A crash in a vendored engine (model load, ONNX runtime, ...)
                # must not fail the ingestion while a fallback remains.
                logger.opt(exception=True).warning(
                    f"marker raised an unexpected error, trying the next engine: {e}"
                )
        elif name == "mineru":
            if mineru is None:
                logger.debug(
                    "MinerU is not configured (no API token); skipping it in the "
                    "PDF fallback chain"
                )
                continue
            try:
                result = await extract_pdf_mineru(file_path, mineru)
                logger.info("Extracted PDF with MinerU (hosted API)")
                return result
            except PdfEngineError as e:
                logger.warning(f"MinerU could not extract this PDF ({e.message})")
            except Exception as e:
                logger.opt(exception=True).warning(
                    f"MinerU raised an unexpected error, falling back to content-core: {e}"
                )

    logger.info("Falling back to content-core for this PDF")
    return await content_core_fallback()


def reset_engine_state() -> None:
    """Drop cached marker models. Used by tests to keep runs independent."""
    _marker_models.clear()


def disk_free_mb(path: Path) -> Optional[int]:
    """Free space at ``path`` in MiB, or None when it cannot be measured.

    marker needs room for ~1 GB of weights on first use; the entrypoint uses
    this to warn early rather than fail mid-ingest.
    """
    try:
        return shutil.disk_usage(path).free // (1024 * 1024)
    except OSError:
        return None
