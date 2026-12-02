"""The exact evidence view and the stale-review check (issue #24).

Two units are under test here, both without a database:

* :func:`open_notebook.ontology.viewer.target` reads what a citation points at
  from the fields it really carries, and never invents one: a table cell is a
  cell only when the record names table, row and column.
* :func:`open_notebook.ontology.viewer.render_of` decides how the browser shows
  it, and offers a ``#page=`` link only for a page the document really has.
  An Office document has no page count to check, so its citation gets no page
  link unless a locally generated PDF exists and can be checked.

The scope, binding and digest rules are :mod:`retrieval`'s and are covered by
``test_ontology_retrieval.py`` against a real SurrealDB; what is added here is
that the view reuses them rather than reading a file itself.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from open_notebook.ontology import viewer
from tests.ontology.documents import build_pdf

ASSET = "/api/ontology/evidence/ontology_evidence:abc/asset?corpus=c&notebook_ids=n"
DERIVATIVE = (
    "/api/ontology/evidence/ontology_evidence:abc/derivative?corpus=c&notebook_ids=n"
)


def _located(
    path: Path | None,
    *,
    locator: dict[str, Any],
    derivative: Path | None = None,
    media_type: str | None = "application/pdf",
    media_name: str = "drawing.pdf",
    unavailable: str | None = None,
) -> viewer.Located:
    return viewer.Located(
        evidence={
            "evidence_id": "ontology_evidence:abc",
            "corpus": "ontology_corpus:c",
            "snapshot_id": "ontology_snapshot:s",
            "snapshot_key": "ontology_snapshot:s",
            "citation": "[ontology_evidence:abc]",
            "statement": "Hose shall withstand 150 °C.",
            "edition": "ISO 1402:2019",
            "source_id": "source:a",
            "asset_id": "ontology_source_asset:a",
            "asset": {"id": "ontology_source_asset:a", "sha256": "f" * 64},
            "source": {"id": "source:a", "title": "Coolant hose drawing"},
            "locator": locator,
            "role": "supports",
            "live": True,
        },
        target=viewer.target(locator),
        path=path,
        derivative=derivative,
        unavailable=unavailable,
        media_type=media_type,
        media_name=media_name,
    )


def _pdf(tmp_path: Path, pages: int) -> Path:
    path = tmp_path / "drawing.pdf"
    build_pdf([["page"] for _ in range(pages)], path)
    return path


# --------------------------------------------------------------------------
# What a citation points at


def test_a_table_cell_needs_its_table_its_row_and_its_column():
    cell = viewer.target(
        {
            "page": 7,
            "clause": "4.3",
            "table": "2",
            "row_label": "Rated 150 °C",
            "column": "Temp.",
        }
    )

    assert cell.kind == "table_cell"
    assert cell.complete is True
    assert cell.missing == ()
    assert (cell.table, cell.row, cell.column) == ("2", "Rated 150 °C", "Temp.")
    assert cell.page == 7


def test_a_table_row_without_a_column_says_which_part_is_missing():
    row = viewer.target({"page": 7, "table": "2", "row": "3"})

    assert row.kind == "table_cell"
    assert row.complete is False
    assert row.missing == ("column",)


def test_a_clause_inside_a_table_is_named_as_one():
    named = viewer.target({"page": 7, "clause": "4.3", "table": "2"})

    assert named.kind == "table"
    assert named.complete is False
    assert named.missing == ("row", "column")


def test_a_clause_names_the_clause_and_a_page_names_only_the_page():
    clause = viewer.target({"page": 7, "clause": "4.3.2"})
    assert (clause.kind, clause.clause, clause.page) == ("clause", "4.3.2", 7)

    page = viewer.target({"page": 3, "printed_label": "vii"})
    assert page.kind == "page"
    assert page.page == 3


def test_a_record_with_no_locator_names_nothing():
    empty = viewer.target({})

    assert empty.kind == "record"
    assert empty.complete is False
    assert empty.missing == ("page",)
    assert empty.page is None


def test_a_figure_is_a_figure_and_a_zero_page_is_not_a_page():
    figure = viewer.target({"page": 9, "figure": "2"})
    assert (figure.kind, figure.figure) == ("figure", "2")

    assert viewer.target({"page": 0}).kind == "record"


# --------------------------------------------------------------------------
# How the browser opens it


def test_a_pdf_opens_at_its_checked_page(tmp_path: Path):
    located = _located(_pdf(tmp_path, pages=20), locator={"page": 7, "clause": "4.3"})

    shown = viewer.render_of(located, asset_url=ASSET, derivative_url=DERIVATIVE)

    assert shown["mode"] == "pdf"
    assert shown["page_count"] == 20
    assert shown["page"] == 7
    assert shown["page_link"] == f"{ASSET}#page=7"
    assert shown["url"] == ASSET


def test_a_page_past_the_end_of_the_pdf_is_not_linked(tmp_path: Path):
    located = _located(_pdf(tmp_path, pages=3), locator={"page": 7})

    shown = viewer.render_of(located, asset_url=ASSET, derivative_url=DERIVATIVE)

    assert shown["mode"] == "pdf"
    assert shown["page_count"] == 3
    assert shown["page_link"] is None


def test_a_page_count_is_the_documents_own_not_the_tree_root(tmp_path: Path):
    path = _pdf(tmp_path, pages=5)

    assert viewer.page_count(path) == 5


def test_page_text_that_prints_the_page_markers_adds_no_page(tmp_path: Path):
    """A content stream is not part of the page tree, however it is spelled."""
    path = tmp_path / "trap.pdf"
    build_pdf([["/Type /Page << /Count 99 >> /Type /Pages"]], path)

    assert viewer.page_count(path) == 1


def test_page_text_between_stream_markers_is_not_a_dictionary(tmp_path: Path):
    path = tmp_path / "markers-in-content.pdf"
    path.write_bytes(
        b"%PDF-1.4\n1 0 obj << /Type /Pages /Kids [2 0 R] /Count 1 >> endobj\n"
        b"2 0 obj << /Type /Page /Parent 1 0 R /Contents 3 0 R >> endobj\n"
        b"3 0 obj << /Length 40 >>\nstream\nBT (/Type /Page) ET << /Count 99 >>\n"
        b"endstream\nendobj\n%%EOF"
    )

    assert viewer.page_count(path) == 1


def test_pages_stored_only_in_object_streams_are_counted_from_the_tree(
    tmp_path: Path,
):
    """A page object the file compresses is still counted by its tree's count."""
    path = tmp_path / "compressed.pdf"
    path.write_bytes(
        b"%PDF-1.5\n1 0 obj << /Type /Pages /Kids [3 0 R] /Count 12 >> endobj\n"
        b"3 0 obj << /Length 20 >>\nstream\n(x)\nendstream\nendobj\n%%EOF"
    )

    assert viewer.page_count(path) == 12


def test_a_file_without_a_page_tree_has_no_page_count(tmp_path: Path):
    """No `/Pages` node and no page object means no page can be linked.

    Every PDF states its page count in its page tree. A file that does not is
    one the counter cannot vouch for, and no page link is offered for it rather
    than a guess.
    """
    path = tmp_path / "not-a-real-pdf.pdf"
    path.write_bytes(b"%PDF-1.4\nnot a page tree\n%%EOF")

    assert viewer.page_count(path) is None


def test_an_office_document_shows_its_structure_and_claims_no_page(tmp_path: Path):
    docx = tmp_path / "annex.docx"
    docx.write_bytes(b"PK\x03\x04 not really a package")
    located = _located(
        docx,
        locator={"page": 4, "clause": "5.1", "table": "3", "row": "2", "column": "B"},
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        media_name="annex.docx",
    )

    shown = viewer.render_of(located, asset_url=ASSET, derivative_url=DERIVATIVE)

    assert shown["mode"] == "office"
    assert shown["format"] == "docx"
    assert shown["page"] is None
    assert shown["page_link"] is None
    # The structural position is the exact place in the document.
    structural = shown["structural"]
    assert (
        structural["clause"],
        structural["table"],
        structural["row"],
        structural["column"],
    ) == (
        "5.1",
        "3",
        "2",
        "B",
    )


def test_an_office_document_opens_its_local_pdf_at_the_cited_page(tmp_path: Path):
    docx = tmp_path / "annex.docx"
    docx.write_bytes(b"PK\x03\x04 not really a package")
    derivative = tmp_path / "annex.pdf"
    build_pdf([["page"] for _ in range(12)], derivative)
    located = _located(
        docx,
        locator={"page": 4, "clause": "5.1"},
        derivative=derivative,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        media_name="annex.docx",
    )

    shown = viewer.render_of(located, asset_url=ASSET, derivative_url=DERIVATIVE)

    assert shown["mode"] == "pdf"
    assert shown["derivative"] is True
    assert shown["url"] == DERIVATIVE
    assert shown["page_count"] == 12
    assert shown["page_link"] == f"{DERIVATIVE}#page=4"


def test_a_missing_original_is_reported_and_opened_nowhere():
    located = _located(
        None,
        locator={"page": 7},
        unavailable="the original file is no longer in the import root",
    )

    shown = viewer.render_of(located, asset_url=ASSET, derivative_url=DERIVATIVE)

    assert shown["mode"] == "unavailable"
    assert (
        shown["unavailable_reason"]
        == "the original file is no longer in the import root"
    )
    assert shown["url"] is None
    assert shown["page_link"] is None


def test_the_view_names_only_the_routes_it_was_given(tmp_path: Path):
    located = _located(_pdf(tmp_path, pages=20), locator={"page": 7})

    shown = viewer.view_of(located, asset_url=ASSET, derivative_url=DERIVATIVE)

    assert shown["format"] == viewer.VIEW_FORMAT
    assert shown["citation"] == "[ontology_evidence:abc]"
    assert shown["asset"]["url"] == ASSET
    assert shown["render"]["url"] == ASSET
    assert ASSET in {shown["asset"]["url"], shown["render"]["url"]}
    # The page link is the asset route plus a checked fragment: no other path.
    assert shown["render"]["page_link"] == f"{ASSET}#page=7"


def test_page_count_refuses_what_is_not_a_pdf(tmp_path: Path):
    text = tmp_path / "notes.txt"
    text.write_text("not a pdf", encoding="utf-8")

    assert viewer.page_count(text) is None


def test_a_derivative_symlinked_out_of_the_import_root_is_refused(tmp_path: Path):
    """A sibling name is not enough: the file must really be in the collection."""
    import os

    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "elsewhere.pdf"
    build_pdf([["page"]], secret)
    root = tmp_path / "import-root"
    source = root / "supplier" / "annex.docx"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"PK\x03\x04 not really a package")
    os.symlink(secret, root / "supplier" / "annex.pdf")

    from open_notebook.ontology import viewer as viewer_module

    assert viewer_module._derivative(source, root) is None


def test_a_derivative_beside_its_original_in_the_import_root_is_used(tmp_path: Path):
    from open_notebook.ontology import viewer as viewer_module

    root = tmp_path / "import-root"
    source = root / "supplier" / "annex.docx"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"PK\x03\x04 not really a package")
    build_pdf([["page"]], root / "supplier" / "annex.pdf")

    resolved = viewer_module._derivative(source, root)

    assert resolved is not None
    assert resolved.is_relative_to(root.resolve())
