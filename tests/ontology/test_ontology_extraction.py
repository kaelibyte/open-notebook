"""Local, page-aware extraction unit tests (issue #19).

These tests build their documents byte for byte (see ``documents.py``), so the
assertions are about what an extraction keeps, not about the library it uses:
the page and printed label a citation opens, the clause a paragraph belongs to,
a table cell's row and column labels after a merged cell, a footnote and a
figure reference. No network, no Office install and no OCR engine is required.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

import pytest

from open_notebook.ontology.extraction import (
    EXTRACTION_VERSION,
    ExtractionFailed,
    clean_text,
)
from open_notebook.ontology.extraction.clauses import ClauseStyle, match_clause
from open_notebook.ontology.extraction.office import extract_docx, extract_office
from open_notebook.ontology.extraction.pdf import extract_pdf
from open_notebook.ontology.extraction.registry import (
    ExtractionOptions,
    extract_file,
    sniff,
    supported_formats,
)
from tests.ontology.documents import (
    _text_ops,
    build_pdf,
    docx_bytes,
    office_docx,
    standard_pdf,
)


def _extract(path: Path, **kwargs):
    return asyncio.run(extract_pdf(path, **kwargs))


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="ontology-extract-"))


def test_standard_keeps_page_clause_table_and_footnote_locators(tmp_path):
    result = _extract(standard_pdf(tmp_path / "standard.pdf"))
    by_kind: dict[str, list[Any]] = {}
    for segment in result.segments:
        by_kind.setdefault(segment.kind, []).append(segment)

    clauses = [segment.locator.get("clause") for segment in result.segments]
    # The multi-level printed label is kept, and the first clause of the
    # document ("1 Scope") is recognised even without a trailing dot.
    assert "4.2.1.1" in clauses
    assert "4.3.2" in clauses
    assert by_kind["table_row"], "the ruled table must produce table rows"
    row = by_kind["table_row"][0]
    assert row.locator["table"] == "Table 2"
    assert row.locator["row_label"] == "DN8"
    assert row.locator["columns"] == ["Size", "Torque (Nm)"]
    assert "Size: DN8" in row.text and "Torque (Nm): 18" in row.text
    footnote = by_kind["footnote"][0]
    assert footnote.locator["page"] == 2
    assert footnote.locator["footnote_marker"] == "2"
    assert footnote.text == "2 Verified per ISO 1402 at 23 C."
    # A running header and footer never become content, on any page.
    assert not any("RACN Coolant Hose Specification" in s.text for s in result.segments)
    assert not any("Page 1 of 2" in s.text for s in result.segments)
    # Every body segment carries a page and a bounding box.
    for segment in result.segments:
        assert segment.locator.get("page") in (1, 2)
        assert len(segment.locator.get("bbox") or []) == 4
    assert result.metadata["pages"] == 2


def test_extraction_is_deterministic_for_unchanged_bytes(tmp_path):
    path = standard_pdf(tmp_path / "standard.pdf")
    first = _extract(path)
    second = _extract(path)
    assert first.digest() == second.digest()
    assert first.manifest()["extraction_version"] == EXTRACTION_VERSION


def test_bilingual_text_is_preserved_verbatim(tmp_path):
    page = _text_ops(
        [
            (72, 80, "1  Foreword", 14),
            (72, 140, "第 4 章 软管要求"),
            (72, 190, "4.2.1.1 软管应耐 120 °C 连续冷却液温度 1000 小时而不膨胀。"),
        ]
    )
    result = _extract(build_pdf([page], tmp_path / "bilingual.pdf"))
    text = result.text
    assert "软管应耐 120 °C 连续冷却液温度 1000 小时而不膨胀。" in text
    clause = next(s for s in result.segments if s.locator.get("clause") == "4.2.1.1")
    assert clause.text.endswith("小时而不膨胀。")


def test_decimal_measurements_are_not_clause_numbers(tmp_path):
    page = _text_ops(
        [
            (72, 80, "4.2  Dimensions", 14),
            (72, 110, "The hose has a nominal bore of 0.8 mm."),
            # Decimal runs and the clause that follows say what tells them apart.
            (72, 140, "The clearance shall be 110.5 mm."),
            (72, 170, "5  The assembly shall not leak above 2 bar.", 12),
            (72, 200, "The pressure drop is 0.3 bar at 25 °C."),
        ]
    )
    result = _extract(build_pdf([page], tmp_path / "decimals.pdf"))
    clauses = [s.locator.get("clause") for s in result.segments]
    assert "0.8" not in clauses and "110.5" not in clauses and "0.3" not in clauses
    # The measurements stay inside their clause, and clause 5 still starts.
    assert "4.2" in clauses and "5" in clauses


def test_ocr_is_used_only_for_pages_without_a_text_layer(tmp_path, monkeypatch):
    page_text = _text_ops(
        [(72, 80, "1  Scope", 14), (72, 110, "A text layer the reader can use here.")]
    )
    scanned_page = ["0 0 0 rg 40 100 532 400 re f"]
    path = build_pdf([page_text, scanned_page], tmp_path / "mixed.pdf")

    calls: list[int] = []

    async def fake_ocr_page(page, *, engine, languages, dpi, scratch):
        from open_notebook.ontology.extraction import ocr as ocr_module
        from open_notebook.ontology.extraction.layout import Word

        calls.append(page.page_number)
        return ocr_module.OcrWords(
            words=[
                Word(
                    text="7",
                    x0=72,
                    top=100,
                    x1=90,
                    bottom=120,
                ),
                Word(
                    text="Scanned requirement text.",
                    x0=72,
                    top=130,
                    x1=300,
                    bottom=150,
                ),
            ],
            engine="stub",
            version="1",
        )

    monkeypatch.setattr(
        "open_notebook.ontology.extraction.pdf._ocr_page", fake_ocr_page
    )
    monkeypatch.setattr(
        "open_notebook.ontology.extraction.ocr.select_engine",
        lambda configured, scratch: "vision",
    )
    result = _extract(path)
    assert calls == [2]
    assert any("Scanned requirement text." in s.text for s in result.segments)
    assert result.metadata["ocr_pages"] == 1


def test_a_requirement_repeated_on_two_pages_stays_in_both(tmp_path):
    """Body text that repeats across pages is content, not page furniture.

    Only the margin bands carry running headers and footers; a requirement
    quoted in two sections must stay addressable in both places.
    """
    requirement = "The hose shall withstand 120 C for 1000 h."
    page_one = _text_ops(
        [
            (72, 80, "4.2  Temperature", 14),
            (72, 110, requirement),
            (288, 760, "- 1 -", 9),
        ]
    )
    page_two = _text_ops(
        [
            (72, 80, "7.2  Repeat test", 14),
            (72, 110, requirement),
            (288, 760, "- 2 -", 9),
        ]
    )
    result = _extract(build_pdf([page_one, page_two], tmp_path / "repeat.pdf"))
    occurrences = [
        segment for segment in result.segments if requirement in segment.text
    ]
    assert [segment.locator["page"] for segment in occurrences] == [1, 2]
    assert [segment.locator["clause"] for segment in occurrences] == ["4.2", "7.2"]


def test_a_scanned_page_is_never_dropped_silently(tmp_path, monkeypatch):
    """A mixed document with an unreadable page is a failure, not a success.

    The page is named and the reason says what is missing, because an import
    that reports success while skipping a page publishes evidence it never
    read.
    """
    text_page = _text_ops(
        [(72, 80, "1  Scope", 14), (72, 110, "A text layer the reader can use here.")]
    )
    scanned = ["0 0 0 rg 40 100 532 400 re f"]
    path = build_pdf([text_page, scanned], tmp_path / "mixed.pdf")

    with pytest.raises(ExtractionFailed) as failure:
        _extract(path, ocr_engine="none")
    assert failure.value.reason == "ocr_unsupported"
    assert "page(s) 2" in failure.value.detail
    assert "OPEN_NOTEBOOK_ONTOLOGY_OCR_ENGINE" in failure.value.detail

    # The same document read by an engine that returns nothing is also a
    # failure: an empty OCR result is not a page that was read.
    monkeypatch.setattr(
        "open_notebook.ontology.extraction.ocr.select_engine",
        lambda configured, scratch: "stub",
    )
    import open_notebook.ontology.extraction.pdf as pdf_module
    from open_notebook.ontology.extraction import ocr as ocr_module

    async def empty_ocr(*args, **kwargs):
        return ocr_module.OcrWords(words=[], engine="stub", version="1")

    original = pdf_module._ocr_page
    pdf_module._ocr_page = empty_ocr  # type: ignore[assignment]
    try:
        with pytest.raises(ExtractionFailed) as second:
            _extract(path, ocr_engine="auto")
    finally:
        pdf_module._ocr_page = original  # type: ignore[assignment]
    assert second.value.reason == "page_unreadable"
    assert "page(s) 2" in second.value.detail


def test_an_explicitly_configured_missing_engine_is_unsupported(tmp_path):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        "open_notebook.ontology.extraction.ocr.select_engine",
        lambda configured, scratch: None,
    )
    page = _text_ops([(72, 80, "1  Scope", 14)])
    path = build_pdf([page], tmp_path / "x.pdf")
    with pytest.raises(ExtractionFailed) as failure:
        _extract(path, ocr_engine="tesseract")
    assert failure.value.reason == "ocr_unsupported"
    assert "not available" in failure.value.detail
    monkeypatch.undo()


def test_malformed_pdf_is_reported_not_raised_as_a_crash(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.4\nthis is not a pdf body")
    with pytest.raises(ExtractionFailed) as failure:
        _extract(path)
    assert failure.value.reason == "malformed_document"


def test_docx_keeps_clauses_table_labels_and_footnotes(tmp_path):
    result = asyncio.run(extract_docx(office_docx(tmp_path / "spec.docx")))
    segments = result.segments
    assert segments[0].kind == "heading"
    assert segments[0].locator["clause"] == "4.2"
    row = next(segment for segment in segments if segment.kind == "table_row")
    assert row.locator["row_label"] == "DN8"
    assert row.locator["column"] == "Size"
    # One row with two filled cells; the merged header cell is not repeated
    # as a value, and the empty cell is not a segment.
    assert sum(1 for s in segments if s.kind == "table_row") == 2
    assert {s.locator["column"] for s in segments if s.kind == "table_row"} == {
        "Size",
        "Torque (Nm)",
    }
    footnote = next(segment for segment in segments if segment.kind == "footnote")
    assert footnote.text == "Values measured per ISO 1402."
    references = next(segment for segment in segments if segment.locator.get("figures"))
    assert references.locator["figures"] == ["table 2"]


def test_a_merged_data_cell_keeps_the_grid_column_of_later_cells(tmp_path):
    path = tmp_path / "merged.docx"
    path.write_bytes(
        docx_bytes(
            [("Heading 1", "4.2 Dimensions")],
            table=[["Size", "Pressure", "Torque"], ["DN8", "3 bar", "12 Nm"]],
            merged_header=False,
            row_span=2,
        )
    )
    result = asyncio.run(extract_docx(path))
    rows = [s for s in result.segments if s.kind == "table_row"]
    # DN8 spans grid columns 1-2, so the value after it is a column-3 cell and
    # takes column 3's header, not the cell that happens to follow it.
    assert len(rows) == 2
    assert rows[0].locator["column_index"] == 1
    assert rows[0].locator["column_span"] == 2
    assert rows[0].locator["merged"] == {"columns": 2, "vertical": 0}
    data = next(row for row in rows if "12 Nm" in row.text)
    assert data.locator["column"] == "Torque"
    assert data.locator["column_index"] == 3


def test_docx_tables_keep_their_place_in_the_document(tmp_path):
    """A table between two paragraphs stays between them in the text."""
    import docx

    path = tmp_path / "ordered.docx"
    path.write_bytes(
        docx_bytes(
            [
                ("Heading 1", "4.2 Dimensions"),
                ("Normal", "Intro to the table."),
                ("Normal", "After the table."),
            ],
            table=[["Size", "Torque"], ["DN8", "12 Nm"]],
            merged_header=False,
        )
    )
    # Move the table up so it sits between the two paragraphs, as Word does.
    document = docx.Document(str(path))
    body = document.element.body
    table = next(
        child for child in body.iterchildren() if str(child.tag).endswith("}tbl")
    )
    body.remove(table)
    second = [child for child in body.iterchildren() if str(child.tag).endswith("}p")][
        1
    ]
    second.addnext(table)
    document.save(str(path))

    result = asyncio.run(extract_docx(path))
    texts = [segment.text for segment in result.segments]
    intro = texts.index("Intro to the table.")
    after = texts.index("After the table.")
    table_start = next(
        index
        for index, segment in enumerate(result.segments)
        if segment.kind == "table_row"
    )
    assert intro < table_start < after
    assert result.text.index("Size: DN8") < result.text.index("After the table.")


def test_legacy_office_conversion_uses_a_directory_that_is_removed(
    tmp_path, monkeypatch
):
    source = tmp_path / "legacy.doc"
    source.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    created: list[Path] = []

    def fake_convert(path, *, outdir, converter):
        created.append(outdir)
        # The converter writes a DOCX the reader can open.
        target = outdir / f"{path.stem}.docx"
        target.write_bytes(office_docx(tmp_path / "generated.docx").read_bytes())
        return target

    monkeypatch.setattr(
        "open_notebook.ontology.extraction.office.convert_to_docx", fake_convert
    )
    result = asyncio.run(
        extract_office(
            source,
            converter=type("C", (), {"binary": "/fake/soffice", "version": "x"})(),
        )
    )
    assert result.media_type == "application/msword"
    assert any(segment.kind == "heading" for segment in result.segments)
    # The plaintext copy the converter produced does not outlive the extract.
    assert created and not created[0].exists()


def test_legacy_office_without_a_converter_is_unsupported(tmp_path):
    path = tmp_path / "legacy.doc"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    with pytest.raises(ExtractionFailed) as failure:
        asyncio.run(extract_office(path, converter=None))
    assert failure.value.reason == "converter_unavailable"
    assert "OPEN_NOTEBOOK_ONTOLOGY_OFFICE_CONVERTER" in failure.value.detail


def test_unsupported_and_labelled_files_are_refused_with_a_reason(tmp_path):
    spreadsheet = tmp_path / "values.xlsx"
    spreadsheet.write_bytes(b"PK\x03\x04" + b"\x00" * 32)
    with pytest.raises(ExtractionFailed) as failure:
        asyncio.run(extract_file(spreadsheet))
    assert failure.value.reason == "unsupported_format"
    assert "convert it to PDF or DOCX" in failure.value.detail


def test_registry_recognises_content_not_names(tmp_path):
    disguised = tmp_path / "drawing.txt"
    disguised.write_bytes(b"%PDF-1.4\n...")
    assert sniff(disguised) == "pdf"
    text = tmp_path / "notes.md"
    text.write_text("# Notes\n\nA plain text import.", encoding="utf-8")
    result = asyncio.run(extract_file(text))
    assert result.media_type == "text/markdown"
    assert "A plain text import." in result.text


def test_supported_formats_reflects_the_installed_readers(tmp_path):
    formats = supported_formats(ExtractionOptions())
    assert formats["pdf"] is True
    assert ".pdf" in formats["suffixes"]
    assert formats["docx"] is True
    assert ".doc" not in formats["suffixes"]


def test_clause_style_judges_numbers_against_the_sequence():
    style = ClauseStyle(numbered=True)
    style.learn("4.2 Temperature resistance")
    matched = match_clause("4.2.1 Hose shall", style)
    assert matched is not None and matched.label == "4.2.1"
    # "0.8" reads as a shallower clause than "4.3.2", which a standard never
    # returns to under the same section; "4.4" does follow "4.3.2".
    assert style.continues("0.8", "4.3.2") is False
    assert style.continues("0.3", "4.3") is False
    assert style.continues("4.3.3", "4.3.2") is True
    assert style.continues("4.4", "4.3.2") is True


def test_unmapped_glyph_placeholders_never_reach_the_stored_text():
    assert clean_text("Platform. (cid:0)(cid:1)(cid:2) 要求") == "Platform. 要求"
