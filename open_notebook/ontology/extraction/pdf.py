"""Page-aware PDF extraction with selective OCR, run entirely locally.

Text and layout come from ``pdfplumber`` (pypdfium2's renderer for images). Each
page contributes body text, tables and page furniture; every segment carries
its physical page, the printed page label, the clause it belongs to, table row
and column labels, figure references and a bounding box. A page whose text
layer is missing is rendered and OCR'd, so a scan is read rather than reported
as empty text.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import pdfplumber
from loguru import logger

from open_notebook.ontology.extraction import (
    ExtractionFailed,
    ExtractionResult,
    Segment,
    clean_text,
    normalise_space,
    renumber,
)
from open_notebook.ontology.extraction import ocr as ocr_module
from open_notebook.ontology.extraction.clauses import ClauseStyle, match_clause
from open_notebook.ontology.extraction.layout import (
    FOOTNOTE_BAND_RATIO,
    Block,
    Line,
    Word,
    furniture_key,
    group_blocks,
    group_lines,
    heading_style,
    is_heading,
    repeating_lines,
    usual_block_size,
)
from open_notebook.ontology.extraction.locators import (
    caption_label,
    clamp_bbox,
    figure_references,
    footnote_markers,
    page_label_from_band,
)

PDF_MEDIA_TYPE = "application/pdf"

_WORD_X_TOLERANCE = 1.5
_WORD_Y_TOLERANCE = 3.0
#: A numbered footnote opens with a small number and a capital letter.
_FOOTNOTE_LEADING = re.compile(r"^[0-9]{1,3}\s+[^a-z\s]")
_TABLE_SETTINGS: dict[str, Any] = {
    "vertical_strategy": "lines",
    "horizontal_strategy": "lines",
    "snap_tolerance": 3,
    "join_tolerance": 3,
    "intersection_tolerance": 3,
}
#: A body block is part of a table when its box sits inside the table's box.
_INSIDE_TOLERANCE = 1.0


@dataclass
class _PageText:
    number: int
    width: float
    height: float
    words: list[Word]
    plain: str
    lines: list[Line] = field(default_factory=list)
    label: str | None = None
    used_ocr: bool = False
    #: Why this page has no usable text layer, when it has none.
    unreadable: str | None = None


@dataclass
class _TableBlock:
    top: float
    bottom: float
    left: float
    right: float
    rows: list[Segment] = field(default_factory=list)
    caption: str | None = None

    @property
    def box(self) -> list[float]:
        return [self.left, self.top, self.right, self.bottom]


def _as_word(raw: dict[str, Any]) -> Word:
    return Word(
        text=str(raw.get("text") or ""),
        x0=float(raw.get("x0") or 0.0),
        top=float(raw.get("top") or 0.0),
        x1=float(raw.get("x1") or 0.0),
        bottom=float(raw.get("bottom") or 0.0),
        size=float(raw.get("size") or 0.0),
        font=str(raw.get("fontname") or ""),
    )


def _page_words(page: Any) -> list[Word]:
    """Positioned words of a page.

    Rotated text is skipped: it is drawing annotation or a margin stamp, and it
    would otherwise be woven into the running text.
    """
    raw = page.extract_words(
        x_tolerance=_WORD_X_TOLERANCE,
        y_tolerance=_WORD_Y_TOLERANCE,
        extra_attrs=["fontname", "size"],
    )
    return [
        word
        for word in (_as_word(item) for item in raw if item.get("upright", True))
        if word.text.strip()
    ]


def _page_plain_text(page: Any) -> str:
    try:
        return page.extract_text() or ""
    except Exception as error:  # a broken content stream is a page problem only
        logger.warning(f"pdfplumber could not read page {page.page_number}: {error}")
        return ""


def _table_caption(page: Any, table_bbox: Sequence[float]) -> str | None:
    """The ``Table 3`` caption directly above (or below) a table."""
    try:
        words = page.extract_words(x_tolerance=_WORD_X_TOLERANCE, y_tolerance=3)
    except Exception:
        return None
    # Only a line that starts with the label counts: words higher up on the
    # page are body text, and joining them would invent a caption.
    above = _lines_from_words(
        [item for item in words if float(item["bottom"]) <= float(table_bbox[1])],
        reverse=True,
    )
    below = _lines_from_words(
        [item for item in words if float(item["top"]) >= float(table_bbox[3])]
    )
    for band in (above, below):
        label = caption_label(band)
        if label and label.lower().startswith(("table", "tab", "表")):
            return label
    return None


def _lines_from_words(
    words: Sequence[Any], *, reverse: bool = False, limit: int = 2
) -> str:
    """The text of the closest ``limit`` lines made of ``words``."""
    rows: dict[int, list[tuple[float, str]]] = {}
    for item in words:
        row = round(float(item["top"]) / 3.0)
        rows.setdefault(row, []).append((float(item["x0"]), str(item["text"])))
    ordered = sorted(rows.items(), reverse=reverse)[:limit]
    return " ".join(
        " ".join(text for _x, text in sorted(cells)) for _row, cells in ordered
    )


#: Text a table cell may hold before it is treated as prose that a rule box
#: merely surrounds (a boxed note, not a grid).
MAX_TABLE_CELL_CHARS = 120


def _table_rows(
    page: Any,
    *,
    page_number: int,
    label: str | None,
    intro_clause: str | None,
) -> list[_TableBlock]:
    """One segment per table row, with the table, row and column labels."""
    try:
        found = page.find_tables(_TABLE_SETTINGS)
    except Exception as error:  # a malformed page must not lose its text
        logger.warning(f"Table detection failed on page {page_number}: {error}")
        return []
    if not found:
        return []
    blocks: list[_TableBlock] = []
    for table_index, table in enumerate(found, start=1):
        try:
            rows = table.extract()
        except Exception as error:
            logger.warning(f"Table extraction failed on page {page_number}: {error}")
            continue
        if not rows or not _looks_like_table(rows):
            continue
        bbox = [float(value) for value in table.bbox]
        caption = _table_caption(page, bbox)
        table_label = caption or f"table {table_index}"
        header: list[str] | None = None
        row_number = 0
        for raw_row in rows:
            cells = [clean_text(cell or "") for cell in raw_row]
            if not any(cells):
                continue
            if header is None:
                header = [
                    cell or f"column {index + 1}" for index, cell in enumerate(cells)
                ]
                continue
            row_number += 1
            columns = [
                header[index] if index < len(header) else f"column {index + 1}"
                for index in range(len(cells))
            ]
            text = "; ".join(
                f"{column}: {cell}" for column, cell in zip(columns, cells) if cell
            )
            if not text:
                continue
            locator: dict[str, Any] = {
                "page": page_number,
                "table": table_label,
                "row": row_number,
                "row_label": cells[0] if cells else "",
                "columns": columns,
                "bbox": clamp_bbox(bbox, float(page.width), float(page.height)),
            }
            if label:
                locator["printed_label"] = label
            if intro_clause:
                locator["clause"] = intro_clause
            merged = _merged_cells(rows, header, row_number)
            block = next((item for item in blocks if item.box == bbox), None)
            if block is None:
                block = _TableBlock(
                    top=bbox[1], bottom=bbox[3], left=bbox[0], right=bbox[2]
                )
                block.caption = caption
                blocks.append(block)
            block.rows.append(
                Segment(
                    ordinal=0,
                    kind="table_row",
                    text=text,
                    locator=locator,
                    notes=("merged_header_cell",) if merged else (),
                )
            )
    return blocks


def _looks_like_table(rows: Sequence[Sequence[str | None]]) -> bool:
    """False for a rule box drawn around prose.

    A table has at least two rows of short cells. A boxed paragraph has one
    long cell per row, and treating it as a table would lose its text: a
    paragraph body is skipped inside a table's box by design.
    """
    short_rows = sum(
        1
        for row in rows
        if any(
            normalise_space(cell or "")
            and len(normalise_space(cell or "")) <= MAX_TABLE_CELL_CHARS
            for cell in row
        )
    )
    return short_rows >= 2


def _merged_cells(
    rows: list[list[str | None]], header: list[str], row_number: int
) -> bool:
    """True when a data row repeats a header cell, which a merge produces."""
    if row_number >= len(rows):
        return False
    row = rows[row_number]
    for index, cell in enumerate(row):
        if index < len(header) and normalise_space(cell or "") == header[index]:
            return True
    return False


def _inside(block: Block, table: _TableBlock) -> bool:
    bbox = block.bbox
    return (
        bbox[0] >= table.left - _INSIDE_TOLERANCE
        and bbox[1] >= table.top - _INSIDE_TOLERANCE
        and bbox[2] <= table.right + _INSIDE_TOLERANCE
        and bbox[3] <= table.bottom + _INSIDE_TOLERANCE
    )


def _block_segment(
    block: Block,
    *,
    page_label: str | None,
    body_size: float,
    usual_size: float,
    style: ClauseStyle,
    current_clause: str | None,
) -> tuple[Segment, str | None]:
    """A body block as a segment, and the clause it establishes (if any)."""
    text = clean_text(block.text)
    if not text:
        return Segment(ordinal=0, kind="paragraph", text="", locator={}), None
    locator: dict[str, Any] = {"page": block.page, "bbox": block.bbox}
    if page_label:
        locator["printed_label"] = page_label
    references = figure_references(text)
    if references:
        locator["figures"] = references
    markers = footnote_markers(text)
    if markers:
        locator["footnote_markers"] = markers

    kind = "paragraph"
    clause_number: str | None = None
    heading = is_heading(block, body_size, style, usual_size)
    if heading:
        kind = "heading"
        matched = match_clause(text, style)
        if matched is not None:
            clause_number = matched.label
    else:
        matched = match_clause(text, style)
        footnote_like = bool(_FOOTNOTE_LEADING.match(text)) and (
            block.top >= block.lines[0].page_height * FOOTNOTE_BAND_RATIO
        )
        if footnote_like and (
            matched is None
            or not style.continues(matched.label, current_clause)
            or "." not in matched.label
        ):
            # A note printed in the foot of the page opens with its marker;
            # a clause that happens to start the page's foot is judged first.
            kind = "footnote"
        elif (
            matched is not None
            and matched.rest
            and style.continues(matched.label, current_clause)
        ):
            clause_number = matched.label
        if footnote_like and kind == "footnote":
            locator["footnote_marker"] = matched.label if matched else text.split()[0]
        caption = caption_label(text)
        if caption:
            lowered = caption.lower()
            if lowered.startswith(("figure", "fig", "图")):
                kind = "caption"
                locator["figure"] = caption
            elif lowered.startswith(("table", "tab", "表")):
                kind = "caption"
                locator["table"] = caption
    clause = clause_number or current_clause
    if clause:
        locator["clause"] = clause
    return Segment(ordinal=0, kind=kind, text=text, locator=locator), clause_number


def _page_segments(
    *,
    blocks: Sequence[Block],
    table: list[_TableBlock],
    page_label: str | None,
    body_size: float,
    usual_size: float,
    style: ClauseStyle,
) -> list[Segment]:
    segments: list[Segment] = []
    current_clause: str | None = None
    pending = list(table)
    for block in blocks:
        while pending and block.top > pending[0].bottom:
            # The table sits above this block: it reads before it.
            segments.extend(pending.pop(0).rows)
        inside = [item for item in pending if _inside(block, item)]
        if inside:
            # Text inside a table's box is already its cells: row extraction
            # reads it, and repeating it would duplicate every cell's words.
            for item in inside:
                segments.extend(item.rows)
                pending.remove(item)
            clause = match_clause(block.text, style)
            if clause is not None and clause.rest:
                current_clause = clause.label
            continue
        segment, clause_number = _block_segment(
            block,
            page_label=page_label,
            body_size=body_size,
            usual_size=usual_size,
            style=style,
            current_clause=current_clause,
        )
        if clause_number:
            current_clause = clause_number
        if segment.text:
            segments.append(segment)
    for item in pending:
        segments.extend(item.rows)
    return segments


async def _ocr_page(
    page: Any, *, engine: str, languages: str | None, dpi: int, scratch: Path
) -> ocr_module.OcrWords:
    image = await asyncio.to_thread(_render_page, page, dpi)
    image_path = scratch / f"page-{page.page_number:05d}.png"
    await asyncio.to_thread(image.save, str(image_path), format="PNG")
    try:
        return await ocr_module.ocr_page(
            image_path, engine=engine, languages=languages, scratch=scratch
        )
    finally:
        image_path.unlink(missing_ok=True)


def _scale_ocr_words(words: Iterable[Word], scale: float) -> list[Word]:
    """OCR coordinates are image pixels; page coordinates are points."""
    return [
        Word(
            text=word.text,
            x0=word.x0 / scale,
            top=word.top / scale,
            x1=word.x1 / scale,
            bottom=word.bottom / scale,
            confidence=word.confidence,
        )
        for word in words
    ]


def _render_page(page: Any, dpi: int) -> Any:
    return page.to_image(resolution=dpi)


def _page_label(lines: Sequence[Line]) -> str | None:
    """The printed page label: a footer holding only a page number, else a header.

    A bare number in a footer is the page number of a plainly printed standard;
    a footer that also prints its revision ("172021-133 001 Page 1 of 9") keeps
    its words, so the single number inside it is not taken as the label.
    """
    bare = [
        line.text.strip()
        for line in lines
        if line.in_footer() and line.text.strip().isdigit()
    ]
    if bare:
        return bare[0]
    label, _other = page_label_from_band(
        " ".join(line.text.split()) for line in lines if line.in_header()
    )
    return label


def _document_style(pages: Sequence[Sequence[Line]]) -> ClauseStyle:
    """Learn the document's numbering from every page before classifying any.

    Recognition is a whole-document decision: "4.2.1.1" is a clause because the
    document numbers its clauses, and it must not be classified differently on
    the page that happens to come first.
    """
    per_page: list[ClauseStyle] = []
    for lines in pages:
        style = ClauseStyle()
        for line in lines:
            style.learn(line.text)
        per_page.append(style)
    style = ClauseStyle(numbered=any(item.numbered for item in per_page))
    for item in per_page:
        style.headings |= item.headings
    return style


async def extract_pdf(
    path: Path,
    *,
    ocr_engine: str = "auto",
    ocr_languages: str | None = None,
    ocr_min_chars: int = 32,
    ocr_dpi: int = 200,
    scratch: Path | None = None,
) -> ExtractionResult:
    """Extract a PDF, with page, clause, table and footnote locators."""
    try:
        document = await asyncio.to_thread(pdfplumber.open, str(path))
    except Exception as error:
        raise ExtractionFailed(
            "malformed_document", f"the PDF could not be opened ({error})"
        ) from error

    warnings: list[str] = []
    if scratch is not None:
        workdir = scratch
        workdir.mkdir(parents=True, exist_ok=True)
        owned_workdir = None
    else:
        # One private directory per extraction, removed with the extraction:
        # rendered pages are full-resolution copies of the document.
        owned_workdir = ocr_module.scratch_directory()
        workdir = owned_workdir
    engine = ocr_module.select_engine(ocr_engine, workdir)
    if ocr_engine in ("vision", "tesseract") and engine != ocr_engine:
        if owned_workdir is not None:
            shutil.rmtree(owned_workdir, ignore_errors=True)
        raise ExtractionFailed(
            "ocr_unsupported",
            f"the configured OCR engine {ocr_engine!r} is not available on this machine",
        )
    provenance: dict[str, Any] = {
        "pdfplumber": pdfplumber.__version__,
        "ocr_engine": engine or "none",
    }

    pages: list[_PageText] = []
    try:
        for page in document.pages:
            words = await asyncio.to_thread(_page_words, page)
            plain = await asyncio.to_thread(_page_plain_text, page)
            page_text = _PageText(
                number=page.page_number,
                width=float(page.width),
                height=float(page.height),
                words=words,
                plain=plain,
            )
            thin = len(normalise_space(plain)) < ocr_min_chars
            if thin and not engine:
                # A page with no usable text layer is not "matched and read":
                # it is a page this installation cannot read, and saying so
                # is the whole point of the OCR setting.
                page_text.unreadable = (
                    "no text layer and no local OCR engine is configured "
                    "(OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE)"
                )
                logger.warning(
                    f"Page {page.page_number} of the PDF has no text layer "
                    f"({len(normalise_space(plain))} characters) and OCR is disabled"
                )
            elif thin:
                assert engine is not None  # the branch above handled "no engine"
                try:
                    recognised = await _ocr_page(
                        page,
                        engine=engine,
                        languages=ocr_languages,
                        dpi=ocr_dpi,
                        scratch=workdir,
                    )
                    page_text.words = _scale_ocr_words(recognised.words, ocr_dpi / 72.0)
                    page_text.used_ocr = True
                    provenance.setdefault("ocr_version", recognised.version)
                except ExtractionFailed as error:
                    page_text.unreadable = (
                        f"no text layer and OCR failed ({error.detail})"
                    )
                    logger.warning(
                        f"OCR failed on page {page.page_number} ({error.reason}): "
                        f"{error.detail}"
                    )
                else:
                    if not page_text.words:
                        page_text.unreadable = "OCR read no text from the page"
                    logger.info(
                        f"OCR read page {page.page_number} with "
                        f"{provenance['ocr_engine']} ({len(page_text.words)} words)"
                    )
            pages.append(page_text)
        page_count = len(document.pages)
    except Exception as error:
        raise ExtractionFailed(
            "malformed_document", f"the PDF could not be read ({error})"
        ) from error
    finally:
        try:
            await asyncio.to_thread(document.close)
        except Exception:
            logger.debug("Closing the PDF reader failed")

    if not pages:
        raise ExtractionFailed("malformed_document", "the PDF has no pages")

    for page_text in pages:
        page_text.lines = group_lines(
            page_text.words, page_text.width, page_text.height
        )

    # Page furniture is every line that repeats on most pages: a running
    # footer, a repeated legal notice, and a header row whose last slot (an
    # issue date) changes per page, so the row is compared token by token.
    repeating = repeating_lines([page.lines for page in pages])
    stripped_pages: list[tuple[_PageText, list[Line]]] = []
    for page_text in pages:
        page_text.label = _page_label(page_text.lines)
        kept = [
            line for line in page_text.lines if furniture_key(line) not in repeating
        ]
        stripped_pages.append((page_text, kept))
    style = _document_style([lines for _page, lines in stripped_pages])
    all_blocks: list[Block] = []
    for page_text, stripped in stripped_pages:
        all_blocks.extend(
            group_blocks(stripped, page_text.number, page_text.label, style)
        )
    body_size = heading_style(all_blocks)
    usual_size = usual_block_size(all_blocks)

    segments: list[Segment] = []
    tables_by_page = await asyncio.to_thread(_tables_for_pages, path, pages, style)
    for page_text in pages:
        blocks = [block for block in all_blocks if block.page == page_text.number]
        segments.extend(
            _page_segments(
                blocks=blocks,
                table=tables_by_page.get(page_text.number) or [],
                page_label=page_text.label,
                body_size=body_size,
                usual_size=usual_size,
                style=style,
            )
        )

    if owned_workdir is not None:
        shutil.rmtree(owned_workdir, ignore_errors=True)
    unreadable = [page.number for page in pages if page.unreadable]
    if unreadable:
        # One unreadable page in a mixed document is exactly the page-loss
        # that must never be reported as success: the scan is named, and the
        # item stays un-read until an OCR engine can read it.
        reasons = sorted({page.unreadable for page in pages if page.unreadable})
        raise ExtractionFailed(
            "ocr_unsupported" if not engine else "page_unreadable",
            "page(s) "
            + ", ".join(str(number) for number in unreadable)
            + " could not be read: "
            + "; ".join(str(reason) for reason in reasons),
        )
    if not segments:
        raise ExtractionFailed(
            "empty_document",
            "no readable text was found"
            + (
                ""
                if engine
                else "; the document looks scanned and no local OCR engine is configured"
            ),
        )

    ordered = renumber(segments)
    return ExtractionResult(
        parser="pdfplumber-local-layout",
        parser_version=pdfplumber.__version__,
        media_type=PDF_MEDIA_TYPE,
        segments=ordered,
        metadata={
            "pages": page_count,
            "ocr_pages": sum(1 for page in pages if page.used_ocr),
            "unreadable_pages": [page.number for page in pages if page.unreadable],
            "page_labels": [page.label for page in pages if page.label],
            "clauses": sorted(
                {
                    str(segment.locator["clause"])
                    for segment in ordered
                    if segment.locator.get("clause")
                }
            ),
            "tables": sorted(
                {
                    str(segment.locator["table"])
                    for segment in ordered
                    if segment.locator.get("table")
                }
            ),
            "figures": sorted(
                {
                    str(segment.locator["figure"])
                    for segment in ordered
                    if segment.locator.get("figure")
                }
            ),
        },
        warnings=warnings,
        provenance=provenance,
    )


def _tables_for_pages(
    path: Path, pages: Sequence[_PageText], style: ClauseStyle
) -> dict[int, list[_TableBlock]]:
    """Detect tables with a second reader, one page at a time."""
    result: dict[int, list[_TableBlock]] = {}
    try:
        document = pdfplumber.open(str(path))
    except Exception as error:  # text extraction already succeeded
        logger.warning(f"Table detection unavailable for this PDF: {error}")
        return result
    try:
        for page in document.pages:
            page_text = pages[page.page_number - 1]
            table = _table_rows(
                page,
                page_number=page.page_number,
                label=page_text.label,
                intro_clause=None,
            )
            if table:
                result[page.page_number] = table
    finally:
        try:
            document.close()
        except Exception:
            pass
    return result
