"""Choose the local extractor for a file and run it.

The extractor is chosen by content, never by the file name alone: an Office
document is a ZIP package (or an OLE container), a PDF starts with its own
signature. A file whose content is not supported is refused here with the
reason that will be reported for the inventory item, so a mislabelled drawing
never reaches an extractor that would read it as text.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from open_notebook.ontology.extraction import ExtractionFailed, ExtractionResult
from open_notebook.ontology.extraction import ocr as ocr_module
from open_notebook.ontology.extraction.office import (
    DOC_MEDIA_TYPE,
    DOCX_MEDIA_TYPE,
    RTF_MEDIA_TYPE,
    OfficeConverter,
    convert_to_docx,
    detect_media_type,
    docx_available,
    extract_docx,
    extract_office,
)
from open_notebook.ontology.extraction.pdf import extract_pdf

#: What each extractor handles, as reported in a dry run's capabilities.
SUPPORTED_SUFFIXES: tuple[str, ...] = (".pdf", ".docx")
CONVERTER_SUFFIXES: tuple[str, ...] = (".doc", ".rtf")
TEXT_SUFFIXES: tuple[str, ...] = (".txt", ".md", ".csv")

TEXT_MEDIA_TYPES: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
}
#: Above this size a text file is reported rather than read into a Source.
MAX_TEXT_BYTES = 20 * 1024 * 1024


@dataclass(frozen=True)
class ExtractionOptions:
    ocr_engine: str = "auto"
    ocr_languages: str | None = None
    ocr_min_chars: int = 32
    ocr_dpi: int = 200
    converter: OfficeConverter | None = None


def sniff(path: Path) -> str:
    """The kind of file ``path`` actually holds."""
    try:
        with path.open("rb") as handle:
            head = handle.read(8)
    except OSError as error:
        raise ExtractionFailed(
            "unreadable", f"the file could not be read ({error})"
        ) from error
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"
    if head.lstrip().startswith(b"{\\rtf"):
        return "rtf"
    return "text"


def supported_formats(options: ExtractionOptions) -> dict[str, Any]:
    """Which formats this installation can extract, for a dry run report."""
    ocr_engine = ocr_module.select_engine(options.ocr_engine, None)
    return {
        "pdf": True,
        "pdf_ocr": ocr_engine,
        "docx": docx_available(),
        "legacy_office": options.converter is not None,
        "text": True,
        "suffixes": sorted(
            {
                ".pdf",
                *([".docx"] if docx_available() else []),
                *([".doc", ".rtf"] if options.converter is not None else []),
                *TEXT_SUFFIXES,
            }
        ),
    }


async def extract_file(
    path: Path,
    *,
    options: ExtractionOptions | None = None,
) -> ExtractionResult:
    """Extract ``path`` with the local extractor its content calls for."""
    options = options or ExtractionOptions()
    kind = sniff(path)
    suffix = path.suffix.lower()
    if kind == "pdf":
        return await extract_pdf(
            path,
            ocr_engine=options.ocr_engine,
            ocr_languages=options.ocr_languages,
            ocr_min_chars=options.ocr_min_chars,
            ocr_dpi=options.ocr_dpi,
        )
    if kind == "zip":
        if suffix not in ("", ".docx"):
            raise ExtractionFailed(
                "unsupported_format",
                f"{suffix or 'the file'} is a ZIP package, not a supported document; "
                "convert it to PDF or DOCX and add it to the manifest",
            )
        return await extract_docx(path)
    if kind == "ole":
        if suffix.lower() == ".doc":
            return await extract_office(path, converter=options.converter)
        raise ExtractionFailed(
            "unsupported_format",
            f"{suffix or 'the file'} is a legacy binary Office file this import does not read",
        )
    if kind == "rtf":
        return await extract_office(path, converter=options.converter)
    if suffix in TEXT_SUFFIXES:
        return await _extract_text(path, suffix)
    raise ExtractionFailed(
        "unsupported_format",
        f"{suffix or 'the file'} is not a PDF, Office or plain-text document; "
        "convert it to PDF or DOCX and add it to the manifest",
    )


async def _extract_text(path: Path, suffix: str) -> ExtractionResult:
    import asyncio

    size = path.stat().st_size
    if size > MAX_TEXT_BYTES:
        raise ExtractionFailed(
            "unsupported_format",
            f"the text file is {size // (1024 * 1024)} MiB, above the "
            f"{MAX_TEXT_BYTES // (1024 * 1024)} MiB import limit",
        )

    def _read() -> str:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise ExtractionFailed(
                "malformed_document", "the text file is not valid UTF-8"
            ) from error

    try:
        text = await asyncio.to_thread(_read)
    except OSError as error:
        raise ExtractionFailed(
            "unreadable", f"the file could not be read ({error})"
        ) from error
    from open_notebook.ontology.extraction import Segment, clean_text, renumber

    segments = []
    for line in text.splitlines():
        cleaned = clean_text(line)
        if cleaned:
            segments.append(
                Segment(ordinal=0, kind="paragraph", text=cleaned, locator={})
            )
    if not segments:
        raise ExtractionFailed("empty_document", "the text file holds no text")
    return ExtractionResult(
        parser="plain-text-container",
        parser_version="1",
        media_type=TEXT_MEDIA_TYPES[suffix],
        segments=renumber(segments),
        provenance={"encoding": "utf-8"},
    )


def media_type_for(path: Path) -> str:
    kind = detect_media_type(path)
    if kind != "application/octet-stream":
        return kind
    return TEXT_MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")


def converter_from_settings(settings: Any) -> OfficeConverter | None:
    """The operator-approved converter, if one was configured and resolved."""
    binary = getattr(settings, "office_converter", None)
    if not binary:
        logger.debug("No ontology Office converter is configured")
        return None
    return OfficeConverter(
        binary=binary,
        arguments=tuple(getattr(settings, "office_converter_args", ()) or ()),
        timeout_seconds=int(
            getattr(settings, "office_converter_timeout_seconds", 120) or 120
        ),
    )


def options_from_settings(settings: Any) -> ExtractionOptions:
    return ExtractionOptions(
        ocr_engine=str(getattr(settings, "ocr_engine", "auto") or "auto"),
        ocr_languages=getattr(settings, "ocr_languages", None),
        ocr_min_chars=int(getattr(settings, "ocr_min_chars_per_page", 32) or 32),
        ocr_dpi=int(getattr(settings, "ocr_dpi", 200) or 200),
        converter=converter_from_settings(settings),
    )


__all__ = (
    "CONVERTER_SUFFIXES",
    "DOCX_MEDIA_TYPE",
    "DOC_MEDIA_TYPE",
    "ExtractionOptions",
    "RTF_MEDIA_TYPE",
    "SUPPORTED_SUFFIXES",
    "TEXT_SUFFIXES",
    "convert_to_docx",
    "converter_from_settings",
    "extract_file",
    "media_type_for",
    "options_from_settings",
    "sniff",
    "supported_formats",
)
