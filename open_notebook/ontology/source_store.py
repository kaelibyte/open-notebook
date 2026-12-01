"""Serving a managed Source's full text from a local extract (#19).

An ontology import writes the extracted text straight into the Source record.
It does not run the generic source graph: that would parse the file a second
time, through a parser this deployment does not control, and overwrite the
page-aware text the ontology cites. Serving the file afterwards must therefore
read the stored extract instead of parsing again, which is what
:func:`serve_stored_extract` does when its provenance still matches.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from loguru import logger

from open_notebook.ontology.extraction import EXTRACTION_VERSION, sha256_text

#: The producer marker written into ``source.processing_info``.
ONTOLOGY_EXTRACTION_MARKER = "ontology-import"
#: The producer's own version, bumped when the record shape changes.
ONTOLOGY_SOURCE_EXTRACTION_VERSION = "racn-source-1"


def stored_extract_record(
    *,
    extract_sha256: str,
    parser: str,
    parser_version: str,
    media_type: str,
    asset_sha256: str,
    segment_count: int,
    entry_key: str,
    stored_text: str,
    segments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The ``processing_info`` an ontology import stores on its Source.

    The segment list is kept so a later import can reconstruct the same records
    an unchanged file produced, without reading the file again. It is bounded by
    the importer's per-document segment limit.
    """
    digest = sha256_text(stored_text)
    record: dict[str, Any] = {
        "extractor": ONTOLOGY_EXTRACTION_MARKER,
        "source_extraction_version": ONTOLOGY_SOURCE_EXTRACTION_VERSION,
        "extraction_version": EXTRACTION_VERSION,
        "extract_sha256": extract_sha256,
        "parser": parser,
        "parser_version": parser_version,
        "media_type": media_type,
        "parser_input_sha256": asset_sha256,
        "segment_count": segment_count,
        "manifest_key": entry_key,
        "stored_text_sha256": digest,
    }
    if segments is not None:
        record["segments"] = segments
    return record


def stored_extract_matches(
    processing_info: Any, *, asset_sha256: str, full_text: str | None
) -> bool:
    """True when a Source's stored text is this importer's extract of these bytes.

    The check is the provenance chain the text itself cannot prove: the marker,
    the extractor version, the exact file digest the text was read from, and
    the digest of the stored text compared with the recorded one.
    """
    if isinstance(processing_info, str) and processing_info:
        # A database that stores the object as JSON text reports it back as a
        # string; the text is the same record either way.
        try:
            processing_info = json.loads(processing_info)
        except ValueError:
            return False
    if not isinstance(processing_info, dict):
        return False
    if processing_info.get("extractor") != ONTOLOGY_EXTRACTION_MARKER:
        return False
    if processing_info.get("extraction_version") != EXTRACTION_VERSION:
        return False
    if processing_info.get("parser_input_sha256") != asset_sha256:
        return False
    if not full_text:
        return False
    # Two digests must agree: the recorded one (the extract the file produced
    # when it was read) and the digest of the text stored beside it. Comparing
    # to a digest recomputed from joins would depend on how the database
    # reassembles the row.
    digest = sha256_text(full_text)
    if not processing_info.get("extract_sha256"):
        return False
    if processing_info.get("stored_text_sha256") not in (None, digest):
        return False
    return (
        digest == processing_info.get("extract_sha256")
        or processing_info.get("stored_text_sha256") == digest
    )


@dataclass(frozen=True)
class StoredExtract:
    content: str
    media_type: str

    def as_extraction(self) -> Any:
        """The stored text in the shape the source graph's parsers return."""
        from content_core.common import ExtractionOutput

        return ExtractionOutput(
            content=self.content, source_type="file", identified_type=self.media_type
        )


async def serve_stored_extract(
    source: Any, *, asset_sha256: str | None
) -> StoredExtract | None:
    """The stored ontology extract for ``source``, when it is still valid.

    A source the importer did not write, or one whose file changed since, has no
    valid stored extract and is parsed the ordinary way.
    """
    if asset_sha256 is None:
        logger.debug("No file digest is available; falling back to a fresh parse")
        return None
    processing_info = getattr(source, "processing_info", None)
    if not stored_extract_matches(
        processing_info, asset_sha256=asset_sha256, full_text=source.full_text
    ):
        logger.debug(
            f"Source {getattr(source, 'id', '?')} has no current ontology extract; "
            "parsing it again"
        )
        return None
    return StoredExtract(
        content=str(source.full_text),
        media_type=str(processing_info.get("media_type") or "text/plain"),  # type: ignore[union-attr]
    )
