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
    merge = properties.find(f"{_W}vMerge")
    columns = _span_columns(cell)
    if columns == 1 and merge is None:
        return None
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


def _declared_cells(row: Any) -> list[tuple[int, int, Any]]:
    """A row's cells as the document declares them: start column, span, cell.

    ``row.cells`` expands a horizontal span over every grid slot it covers and
    does not say where a cell starts, so a two-slot cell followed by a value
    reads as one slot too far to the right. The ``w:tc`` elements carry the
    truth: each cell starts where the previous one ended plus its own span.
    """
    result: list[tuple[int, int, Any]] = []
    column = 0
    for element in row._tr.tc_lst:
        span = _element_span(element)
        cell = _cell_for_element(row, element)
        if cell is not None:
            result.append((column, span, cell))
        column += span
    return result


def _cell_for_element(row: Any, element: Any) -> Any:
    """The library's cell object for a ``w:tc`` element."""
    from docx.table import _Cell

    for cell in row.cells:
        if cell._tc is element:
            cell._grid_span = _element_span(element)  # type: ignore[attr-defined]
            return cell
    try:
        cell = _Cell(element, row._parent)
    except Exception:
        return None
    cell._grid_span = _element_span(element)  # type: ignore[attr-defined]
    return cell


def _element_span(element: Any) -> int:
    properties = getattr(element, "tcPr", None)
    if properties is None:
        return 1
    span = properties.find(f"{_W}gridSpan")
    if span is None:
        return 1
    value = span.get(f"{_W}val")
    return int(value) if value else 1


def _span_columns(cell: Any) -> int:
    declared = getattr(cell, "_grid_span", None)
    if declared is not None:
        return int(declared)
    return _element_span(getattr(cell, "_tc", None))


def _header_columns(row: Any) -> list[str]:
    """The header label of every grid column, repeating a spanning label."""
    labels: list[str] = []
    for _column, span, cell in _declared_cells(row):
        labels.extend([_cell_text(cell)] * max(span, 1))
    return labels


def _table_segments(document: Any) -> list[Segment]:
    """One segment per table cell, with its row, column and merge labels."""
    segments: list[Segment] = []
    for table_index, table in enumerate(document.tables, start=1):
        segments.extend(
            _table_segment_rows(
                table,
                caption=_nearest_caption(document, table),
                fallback_label=f"table {table_index}",
            )
        )
    return segments


def _table_segment_rows(
    table: Any, *, caption: str | None, fallback_label: str
) -> list[Segment]:
    """The row segments of one table."""
    segments: list[Segment] = []
    rows = list(table.rows)
    if rows:
        table_label = caption or fallback_label
        header = _header_columns(rows[0])
        # Rows in the document may declare fewer cells than the grid holds;
        # the header row is the widest and sets the column labels.
        for row_number, row in enumerate(rows[1:], start=1):
            cells = [(column, cell) for column, _span, cell in _declared_cells(row)]
            row_label = _cell_text(cells[0][1]) if cells else ""
            for row_column, cell in cells:
                if _is_merge_continuation(cell):
                    continue
                text = clean_text(_cell_text(cell))
                if not text:
                    continue
                column_label = (
                    header[row_column]
                    if row_column < len(header) and header[row_column]
                    else f"column {row_column + 1}"
                )
                locator: dict[str, Any] = {
                    "table": table_label,
                    "row": row_number,
                    "row_label": clean_text(row_label),
                    "column": column_label,
                    "column_span": _span_columns(cell),
                    "column_index": row_column + 1,
                }
                notes: tuple[str, ...] = ()
                if _merge_span(cell) is not None:
                    locator["merged"] = _merge_span(cell)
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


def _body_items(document: Any) -> list[tuple[str, Any]]:
    """The document body in reading order: paragraphs and tables interleaved.

    ``document.paragraphs`` and ``document.tables`` are separate lists, so
    emitting one then the other moves every table to the end and away from
    the clause and caption that introduce it. The body's own children keep
    their original order; a table nested in a cell is not a body child.
    """
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    items: list[tuple[str, Any]] = []
    for child in document.element.body.iterchildren():
        tag = str(child.tag)
        if tag.endswith("}p"):
            items.append(("paragraph", Paragraph(child, document)))
        elif tag.endswith("}tbl") and not _is_nested_table(child):
            items.append(("table", Table(child, document)))
    return items


def _is_nested_table(element: Any) -> bool:
    parent = element.getparent()
    while parent is not None:
        if str(parent.tag).endswith("}tc"):
            return True
        parent = parent.getparent()
    return False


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
    table_index = 0
    for kind_name, item in _body_items(document):
        if kind_name == "table":
            # The table is emitted where the document puts it, with its rows
            # labelled by the caption next to it and the clause in force.
            table_index += 1
            caption = _nearest_caption(document, item)
            table_rows = _table_segment_rows(
                item, caption=caption, fallback_label=f"table {table_index}"
            )
            for row in table_rows:
                if current_clause and row.locator.get("clause") is None:
                    row.locator["clause"] = current_clause
            segments.extend(table_rows)
            continue
        paragraph = item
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
