"""Local Office extraction for DOCX, legacy DOC and RTF.

DOCX is read structurally with ``python-docx``: headings, numbered paragraphs,
tables, footnotes, captions and figure references, each with the printed clause
label and the table cell's row and column labels. A table cell that merges
across rows or columns (``gridSpan``, ``vMerge``) is recorded once, on the cell
that owns the span, and marked as merged, so a merged label is not repeated as
if it were a value.

Legacy DOC and RTF cannot be parsed reliably without a converter, and the
converter is a local executable the operator approves: LibreOffice's ``soffice``
converts to DOCX in a private scratch directory and the converted file is read
with the same parser. When no converter is configured the item is reported as
unsupported with the exact action that fixes it, never as a silent empty
extract.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from loguru import logger

from open_notebook.ontology.extraction import (
    ExtractionFailed,
    ExtractionResult,
    Segment,
    clean_text,
    normalise_space,
    renumber,
)
from open_notebook.ontology.extraction.clauses import ClauseStyle, match_clause
from open_notebook.ontology.extraction.locators import (
    caption_label,
    figure_references,
    footnote_markers,
)

DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
DOC_MEDIA_TYPE = "application/msword"
RTF_MEDIA_TYPE = "application/rtf"

CONVERTER_TIMEOUT_SECONDS = 120

#: The LibreOffice command line: ``soffice --headless --convert-to docx
#: --outdir <dir> <file>``. A deployment may supply its own leading arguments;
#: the outdir and the file are appended to whatever it configures.
SOFFICE_ARGUMENTS = ("--headless", "--norestore", "--convert-to", "docx", "--outdir")

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
#: Trivial footnote bodies the schema itself declares (separator, continuation).
_SKIPPED_FOOTNOTES = {"separatorfootnote", "continuationseparatorfootnote"}


@dataclass(frozen=True)
class OfficeConverter:
    """A local Office converter: an executable and its leading arguments."""

    binary: str
    arguments: tuple[str, ...] = ()
    timeout_seconds: int = CONVERTER_TIMEOUT_SECONDS

    def command(self, source: Path, outdir: Path) -> list[str]:
        return [
            self.binary,
            *(self.arguments or SOFFICE_ARGUMENTS),
            str(outdir),
            str(source),
        ]

    @property
    def version(self) -> str:
        try:
            result = subprocess.run(
                [self.binary, "--version"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        return (
            (result.stdout or result.stderr).strip().splitlines()[0]
            if (result.stdout or result.stderr)
            else "unknown"
        )


def detect_media_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return DOCX_MEDIA_TYPE
    if suffix == ".doc":
        return DOC_MEDIA_TYPE
    if suffix == ".rtf":
        return RTF_MEDIA_TYPE
    return "application/octet-stream"


def docx_available() -> bool:
    try:
        import docx  # noqa: F401
    except ImportError:
        return False
    return True


def default_converter() -> OfficeConverter | None:
    """A local LibreOffice, when one is installed."""
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    return OfficeConverter(binary=binary) if binary else None


def convert_to_docx(
    source: Path,
    *,
    outdir: Path,
    converter: OfficeConverter | None,
) -> Path:
    """Convert a legacy Office file to DOCX with the approved local converter."""
    if converter is None:
        raise ExtractionFailed(
            "converter_unavailable",
            "legacy Office files need a local converter; set "
            "OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER to a LibreOffice `soffice` "
            "binary (or convert the file to DOCX) and re-run the import",
        )
    try:
        result = subprocess.run(
            converter.command(source, outdir),
            capture_output=True,
            text=True,
            timeout=converter.timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ExtractionFailed(
            "converter_failed",
            f"the converter did not finish within {converter.timeout_seconds}s",
        ) from error
    except OSError as error:
        raise ExtractionFailed(
            "converter_failed", f"the converter could not be started ({error})"
        ) from error
    converted = outdir / f"{source.stem}.docx"
    if not converted.is_file():
        detail = (result.stderr or result.stdout or "").strip()[-400:]
        raise ExtractionFailed(
            "converter_failed",
            f"the converter produced no DOCX for {source.name}"
            + (f" ({detail})" if detail else ""),
        )
    return converted


def _style_name(paragraph: Any) -> str:
    style = getattr(paragraph, "style", None)
    return str(getattr(style, "name", "") or "")


def _printed_label(paragraph: Any, style: ClauseStyle) -> str | None:
    """The clause number a paragraph prints at its start."""
    matched = match_clause(paragraph.text.strip(), style)
    return matched.label if matched is not None and matched.rest else None


def _list_level(paragraph: Any) -> int | None:
    properties = paragraph._p.pPr
    if properties is None or properties.numPr is None:
        return None
    level = properties.numPr.ilvl
    return int(level.val) if level is not None and level.val is not None else 0


def _cell_text(cell: Any) -> str:
    parts = [paragraph.text for paragraph in cell.paragraphs]
    for table in cell.tables:
        for row in table.rows:
            parts.extend(_cell_text(inner) for inner in row.cells)
    return normalise_space(" ".join(part for part in parts if part))


def _merge_span(cell: Any) -> dict[str, int] | None:
    """How many grid columns (and whether vertically merged) a cell spans."""
    element = getattr(cell, "_tc", None)
    properties = getattr(element, "tcPr", None)
    if properties is None:
        return None
    span = properties.find(f"{_W}gridSpan")
    merge = properties.find(f"{_W}vMerge")
    if span is None and merge is None:
        return None
    columns = 1
    if span is not None:
        value = span.get(f"{_W}val")
        columns = int(value) if value else 1
    return {"columns": columns, "vertical": 1 if merge is not None else 0}


def _is_merge_continuation(cell: Any) -> bool:
    element = getattr(cell, "_tc", None)
    properties = getattr(element, "tcPr", None)
    if properties is None:
        return False
    merge = properties.find(f"{_W}vMerge")
    if merge is None:
        return False
    return merge.get(f"{_W}val") not in (None, "restart")


def _grid_cells(row: Any) -> list[tuple[int, Any]]:
    """A row's cells with their grid column, each horizontal span once.

    ``row.cells`` repeats the origin cell for every grid slot a span covers,
    and the grid is only as wide as the widest row: a column narrower rows
    never fill simply does not exist there. The kept cell keeps the position
    that expansion gives it, which is what a header in the same grid has.
    """
    cells: list[tuple[int, Any]] = []
    column = 0
    for cell in row.cells:
        span = _merge_span(cell)
        span_columns = span["columns"] if span is not None else 1
        if not cells or cells[-1][1] is not cell:
            cells.append((column, cell))
        column += span_columns
    return cells


def _header_columns(row: Any) -> list[str]:
    """The header label of every grid column, repeating a spanning label."""
    labels: list[str] = []
    for cell in row.cells:
        text = _cell_text(cell)
        span = _merge_span(cell)
        covered = span["columns"] if span is not None else 1
        if labels and labels[-1] == text:
            # py-docx repeated the same merged cell for the next slot.
            covered -= 1
        labels.extend([text] * max(covered, 1))
    return labels


def _table_segments(document: Any) -> list[Segment]:
    """One segment per table cell, with its row, column and merge labels."""
    segments: list[Segment] = []
    for table_index, table in enumerate(document.tables, start=1):
        rows = list(table.rows)
        if not rows:
            continue
        caption = _nearest_caption(document, table)
        table_label = caption or f"table {table_index}"
        header = _header_columns(rows[0])
        for row_number, row in enumerate(rows[1:], start=1):
            cells = _grid_cells(row)
            row_label = _cell_text(cells[0][1]) if cells else ""
            for column_index, cell in cells:
                if _is_merge_continuation(cell):
                    continue
                text = clean_text(_cell_text(cell))
                if not text:
                    continue
                column_label = (
                    header[column_index]
                    if column_index < len(header) and header[column_index]
                    else f"column {column_index + 1}"
                )
                locator: dict[str, Any] = {
                    "table": table_label,
                    "row": row_number,
                    "row_label": clean_text(row_label),
                    "column": column_label,
                    "column_index": column_index + 1,
                }
                span = _merge_span(cell)
                notes: tuple[str, ...] = ()
                if span is not None:
                    locator["merged"] = span
                    notes = ("merged_cell",)
                segments.append(
                    Segment(
                        ordinal=0,
                        kind="table_row",
                        text=f"{column_label}: {text}",
                        locator=locator,
                        notes=notes,
                    )
                )
    return segments


def _nearest_caption(document: Any, table: Any) -> str | None:
    """The ``Table N`` caption paragraph directly before or after a table."""
    try:
        children = list(document.element.body.iterchildren())
        index = children.index(table._tbl)
    except (ValueError, AttributeError):
        return None
    for candidate in (children[index - 1 : index], children[index + 1 : index + 2]):
        for element in candidate:
            text = normalise_space(
                "".join(
                    node.text or ""
                    for node in element.iter()
                    if node.tag.endswith("}t")
                )
            )
            label = caption_label(text)
            if label and label.lower().startswith(("table", "tab", "表")):
                return label
    return None


def _footnotes(document: Any) -> list[Segment]:
    """Footnotes the writer stored in the package's ``footnotes.xml`` part."""
    from xml.etree import ElementTree

    rels = getattr(getattr(document, "part", None), "rels", None)
    if not rels:
        return []
    blob: bytes | None = None
    for relationship in rels.values():
        if not str(getattr(relationship, "reltype", "")).endswith("/footnotes"):
            continue
        part = getattr(relationship, "target_part", None)
        raw = bytes(getattr(part, "blob", b"") or b"")
        if raw:
            blob = raw
        break
    if blob is None:
        return []
    try:
        root = ElementTree.fromstring(blob)
    except ElementTree.ParseError:
        logger.debug("A DOCX footnotes part could not be parsed")
        return []
    footnotes: list[Segment] = []
    for note in root.iter(f"{_W}footnote"):
        note_type = note.get(f"{_W}type")
        if note_type in _SKIPPED_FOOTNOTES or note_type == "separator":
            continue
        text = clean_text(" ".join(node.text or "" for node in note.iter(f"{_W}t")))
        if not text:
            continue
        footnotes.append(
            Segment(
                ordinal=0,
                kind="footnote",
                text=text,
                locator={"footnote": note.get(f"{_W}id") or ""},
            )
        )
    return footnotes


async def extract_docx(path: Path, *, scratch: Path | None = None) -> ExtractionResult:
    """Extract a DOCX with its headings, clauses, tables and footnotes."""
    del scratch
    if not docx_available():
        raise ExtractionFailed(
            "parser_unavailable",
            "the DOCX reader (python-docx) is not installed in this environment",
        )
    import docx

    def _read() -> Any:
        return docx.Document(str(path))

    try:
        document = await asyncio.to_thread(_read)
    except Exception as error:
        raise ExtractionFailed(
            "malformed_document", f"the DOCX could not be opened ({error})"
        ) from error

    paragraphs = list(document.paragraphs)
    style = ClauseStyle()
    for paragraph in paragraphs:
        style.learn(paragraph.text)
    numbered_styles = any(
        _style_name(paragraph).lower().startswith(("heading", "list number"))
        for paragraph in paragraphs
    )
    style.numbered = style.numbered or numbered_styles

    segments: list[Segment] = []
    current_clause: str | None = None
    for paragraph in paragraphs:
        text = clean_text(paragraph.text)
        if not text:
            continue
        name = _style_name(paragraph)
        locator: dict[str, Any] = {}
        level = _list_level(paragraph)
        if level is not None:
            locator["list_level"] = level
        references = figure_references(text)
        if references:
            locator["figures"] = references
        markers = footnote_markers(text)
        if markers:
            locator["footnote_markers"] = markers
        label = _printed_label(paragraph, ClauseStyle(numbered=True))
        if name.lower().startswith("heading"):
            kind = "heading"
            heading_level = re.search(r"(\d+)", name)
            if heading_level:
                locator["heading_level"] = int(heading_level.group(1))
        else:
            kind = "paragraph"
            caption = caption_label(text)
            caption_kind = None
            if caption:
                lowered = caption.lower()
                caption_kind = (
                    "figure" if lowered.startswith(("figure", "fig", "图")) else "table"
                )
                kind = "caption"
                locator[caption_kind] = caption
            if label is not None and not style.continues(label, current_clause):
                label = None
            if (
                label is None
                and caption_kind is None
                and level is not None
                and current_clause
            ):
                # A numbered list inside a clause stays inside that clause.
                label = current_clause
        if label:
            current_clause = label
        if current_clause:
            locator["clause"] = current_clause
        segments.append(Segment(ordinal=0, kind=kind, text=text, locator=locator))

    segments.extend(_table_segments(document))
    segments.extend(_footnotes(document))
    if not segments:
        raise ExtractionFailed("empty_document", "the document has no readable text")

    version = str(getattr(docx, "__version__", "unknown"))
    return ExtractionResult(
        parser="python-docx-local-structure",
        parser_version=version,
        media_type=DOCX_MEDIA_TYPE,
        segments=renumber(segments),
        metadata={
            "paragraphs": len([item for item in paragraphs if item.text.strip()]),
            "tables": len(document.tables),
            "clauses": sorted(
                {
                    str(segment.locator["clause"])
                    for segment in segments
                    if segment.locator.get("clause")
                }
            ),
        },
        provenance={"python-docx": version},
    )


async def extract_office(
    path: Path,
    *,
    converter: OfficeConverter | None = None,
    scratch: Path | None = None,
) -> ExtractionResult:
    """Extract a DOCX, or convert a DOC/RTF first with the approved converter."""
    media_type = detect_media_type(path)
    if media_type == DOCX_MEDIA_TYPE:
        return await extract_docx(path, scratch=scratch)
    if media_type not in (DOC_MEDIA_TYPE, RTF_MEDIA_TYPE):
        raise ExtractionFailed(
            "unsupported_format",
            f"{path.suffix or path.name} is not an Office document",
        )
    if scratch is not None:
        # The caller owns the directory and is responsible for removing it.
        workdir = scratch
        workdir.mkdir(parents=True, exist_ok=True)
        result = await _convert_and_read(path, workdir, converter)
    else:
        # A private, item-scoped directory: the converted document is a
        # plaintext copy of the source, so it never outlives the item.
        with tempfile.TemporaryDirectory(prefix="ontology-office-") as owned:
            result = await _convert_and_read(path, Path(owned), converter)
    result.parser = "local-converter+python-docx"
    result.media_type = media_type
    result.provenance["converter"] = converter.version if converter else "unknown"
    return result


async def _convert_and_read(
    path: Path, workdir: Path, converter: OfficeConverter | None
) -> ExtractionResult:
    converted = await asyncio.to_thread(
        convert_to_docx, path, outdir=workdir, converter=converter
    )
    return await extract_docx(converted, scratch=workdir)


def office_capabilities(converter: OfficeConverter | None) -> dict[str, Any]:
    """What Office formats this installation can extract, for reporting."""
    return {
        "docx": docx_available(),
        "legacy_converter": converter.version if converter else None,
        "formats": sorted(
            {
                *([".docx"] if docx_available() else []),
                *([".doc", ".rtf"] if converter is not None else []),
            }
        ),
    }


__all__: Sequence[str] = (
    "DOCX_MEDIA_TYPE",
    "DOC_MEDIA_TYPE",
    "RTF_MEDIA_TYPE",
    "OfficeConverter",
    "convert_to_docx",
    "default_converter",
    "detect_media_type",
    "docx_available",
    "extract_docx",
    "extract_office",
    "office_capabilities",
)
