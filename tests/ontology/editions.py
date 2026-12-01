"""Synthetic fixtures for the edition and claim normalization tests (#20).

Every fixture is built here, byte for byte, from the synthetic documents the
extraction tests already use. Nothing is copied from a customer collection,
so CI needs neither the collection nor a network. The seed maps and the held
edition claims are shaped like the ones a real import would carry.
"""

from __future__ import annotations

from typing import Any

from open_notebook.ontology.extraction import ExtractionResult, Segment, renumber
from open_notebook.ontology.models import sha256_text

#: Two editions of one family with different limits: the "held newer copy".
ISO_1402_2019_PAGES = [
    [
        (72, 40, "ISO 1402:2019 Rubber and plastics hoses", 9),
        (480, 40, "Page 1 of 2", 9),
        (72, 80, "2  Normative references", 13),
        (72, 110, "The following documents are referred to in the text."),
        (72, 140, "ISO 7628-1:2010 Rubber hoses for automotive use."),
        (72, 180, "4.1  Burst pressure"),
        (72, 210, "4.1.1  The hose shall not leak above 2 bar."),
        (288, 760, "- 1 -", 9),
    ],
    [
        (72, 40, "ISO 1402:2019 Rubber and plastics hoses", 9),
        (480, 40, "Page 2 of 2", 9),
        (72, 370, "Table 2 Torque values"),
        (80, 400, "Size"),
        (180, 400, "Torque (Nm)"),
        (80, 450, "DN8"),
        (180, 450, "18"),
        (80, 460, "DN16"),
        (180, 460, "22"),
        (72, 640, "5.2  The hose shall resist 120 C for 1000 h.^1"),
        (72, 700, "1  Only for DN16."),
        (288, 760, "- 2 -", 9),
    ],
]

#: The same family, dated 2013, with a different limit. Its bytes and its
#: designation differ from 2019, so it is a different edition.
ISO_1402_2013_PAGES = [
    [
        (72, 40, "ISO 1402:2013 Rubber and plastics hoses", 9),
        (72, 120, "4.1.1  The hose shall not leak above 1.5 bar."),
    ],
]

#: A file name and a title block that disagree about the issue.
CONFLICT_NAME = "ISO 1402 - Rubber hoses, 2009.pdf"

#: What the operator stated about a document whose name omits the issue.
STATED_METADATA: dict[str, Any] = {
    "date": "2013",
    "state": "release",
    "language": "en",
}

#: Held edition claims, as a corpus that imported both editions reports them.
HELD_EDITIONS: list[dict[str, Any]] = [
    {
        "edition_designation": "ISO 1402:2019",
        "state": "unknown",
        "edition_key": "ontology_edition:held2019",
        "file_sha256": "a" * 64,
    },
    {
        "edition_designation": "ISO 1402:2013",
        "state": "unknown",
        "edition_key": "ontology_edition:held2013",
        "file_sha256": "b" * 64,
    },
]

#: A legacy seed in the shape the collection carried before the native
#: ontology: documents, claims and references under their old ids.
LEGACY_SEED: dict[str, Any] = {
    "version": "racn-legacy-seed-1",
    "documents": [
        {"id": "doc-cvs58", "designation": "CVS 58"},
        {"id": "doc-rts004", "designation": "RTS-004:2019"},
        {"id": "doc-untitled"},
    ],
    "claims": [
        {
            "id": "claim-1",
            "document": "doc-rts004",
            "text": "4.2.1 The hose shall resist 120 C for 1000 h.",
            "locator": {"page": 4, "clause": "4.2.1"},
        },
        {
            "id": "claim-2",
            "text": "The supplier declares a burst pressure of 2 MPa.",
            "kind": "supplier_property_claim",
        },
        {"id": "claim-3"},
    ],
    "references": [
        {
            "id": "ref-1",
            "from": "claim-1",
            "to": "RTS-004:2019",
            "relation": "normative",
        },
        {"id": "ref-2", "from": "claim-1", "to": "ISO 7628:2010"},
        {"id": "ref-3", "from": "claim-2"},
    ],
}


def extracted(pages: list[list[tuple]]) -> ExtractionResult:
    """A stand-in extract for a synthetic document, without building a PDF.

    The segments carry the same locator fields a PDF extraction produces (a
    page, a clause number or a table row), which is what normalization reads.
    """
    segments: list[Segment] = []
    for page_index, page in enumerate(pages, start=1):
        page = list(page)
        for position in range(len(page)):
            x, top, text, *_size = page[position]
            if x > 400 and "Page" in text:
                # A header/footer band line ("Page 1 of 2") is furniture.
                continue
            if x == 288:
                # A footer outside the body text: furniture too.
                continue
            if position == 0 and ":" in text:
                # The page's running header is furniture, as in the extractor.
                continue
            locator: dict[str, Any] = {"page": page_index}
            clause = text.split()[0].rstrip(".")
            if clause[:1].isdigit() and "." in clause:
                locator["clause"] = clause
            segments.append(
                Segment(
                    ordinal=0,
                    kind="paragraph",
                    text=text,
                    locator=locator
                    | {"bbox": [x, float(top), 272.0, float(top) + 12.0]},
                )
            )
    return ExtractionResult(
        parser="synthetic",
        parser_version="1",
        media_type="application/pdf",
        segments=renumber(segments),
        metadata={"pages": len(pages)},
    )


def title_block(designation_line: str, *, page: int = 1) -> ExtractionResult:
    """A document that prints only its designation line, as a title block does."""
    return ExtractionResult(
        parser="synthetic",
        parser_version="1",
        media_type="application/pdf",
        segments=[
            Segment(
                ordinal=1,
                kind="heading",
                text=designation_line,
                locator={
                    "page": page,
                    "bbox": [72.0, 40.0, 272.0, 52.0],
                },
            )
        ],
        metadata={"pages": 1},
    )


def table_row_segments(
    *, table: str, columns: list[str], rows: list[list[str]], page: int
) -> list[Segment]:
    """Table rows as the PDF extractor writes them: ``Column: value; …``."""
    segments: list[Segment] = []
    for index, row in enumerate(rows, start=1):
        text = "; ".join(
            f"{column}: {value}" for column, value in zip(columns, row) if value
        )
        segments.append(
            Segment(
                ordinal=0,
                kind="table_row",
                text=text,
                locator={
                    "page": page,
                    "table": table,
                    "row": index,
                    "row_label": row[0] if row else "",
                    "columns": list(columns),
                },
            )
        )
    return segments


def digest(text: str) -> str:
    return sha256_text(text)


def _claim_document(lines: list[tuple]) -> ExtractionResult:
    return ExtractionResult(
        parser="synthetic",
        parser_version="1",
        media_type="application/pdf",
        segments=renumber(
            [
                Segment(
                    ordinal=0,
                    kind=kind,
                    text=text,
                    locator={"page": page, "bbox": [72.0, 40.0, 272.0, 52.0]},
                )
                for page, kind, text in lines
            ]
        ),
        metadata={"pages": 1},
    )


#: One requirement printed on two pages of one document.
SAME_CLAIM_TWICE = _claim_document(
    [
        (1, "heading", "ISO 1402:2019 Rubber hoses"),
        (1, "paragraph", "4.5.1 The hose shall resist 120 C for 1000 h."),
        (2, "paragraph", "4.5.1 The hose shall resist 120 C for 1000 h."),
    ]
)

#: A standards list under a "Normative references" heading whose entries
#: carry no wording of their own.
REFERENCED_UNDER_A_HEADING = _claim_document(
    [
        (1, "heading", "ISO 1402:2019 Rubber hoses"),
        (1, "heading", "2 Normative references"),
        (1, "paragraph", "ISO 7628-1:2010 Rubber hoses for automotive use."),
    ]
)
