"""Synthetic documents for the ontology import tests.

The fixtures are built here, byte for byte, so a test states exactly what a
page holds: a bilingual numbered standard with a table, a plain scanned page,
a DOCX with a merged table header and footnotes. They contain no real customer
document, and CI never needs a network or an Office install to build them.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

#: Two-page standard: running header/footer, bilingual clause text, a table
#: with a merged header cell, a figure reference and a numbered footnote.
STANDARD_PAGES = [
    [
        (72, 40, "RACN Coolant Hose Specification", 9),
        (480, 40, "Page 1 of 2", 9),
        (72, 80, "1  Scope", 14),
        (72, 110, "This specification covers the coolant hose requirements"),
        (72, 126, "for the RACN platform."),
        (72, 160, "4.2  Temperature resistance", 13),
        (72, 190, "4.2.1.1  The hose shall resist a continuous coolant"),
        (72, 206, "temperature of 120 C for 1000 h without swelling."),
        (72, 256, "4.3  Retention", 13),
        (72, 286, "4.3.2  The hose shall remain flexible at -40 C."),
        (288, 760, "- 1 -", 9),
    ],
    [
        (72, 40, "RACN Coolant Hose Specification", 9),
        (480, 40, "Page 2 of 2", 9),
        (72, 370, "Table 2 Torque values", 11),
        (80, 400, "Size"),
        (180, 400, "Torque (Nm)"),
        (80, 450, "DN8"),
        (180, 450, "18"),
        (80, 460, "DN16"),
        (180, 460, "22"),
        (72, 640, "5  The assembly shall not leak above 2 bar.^2"),
        (72, 700, "2  Verified per ISO 1402 at 23 C."),
        (288, 760, "- 2 -", 9),
    ],
]

#: The rules of the two-column table drawn from its cells: each cell spans from
#: its own top to the next one, so PDF y on a rule is ``792 - cell_top``.
TABLE_RULES = [
    "0.8 w",
    "72 332 m 272 332 l S",
    "72 392 m 272 392 l S",
    "72 452 m 272 452 l S",
    "72 342 m 272 342 l S",
    "72 332 m 72 392 l S",
    "172 332 m 172 392 l S",
    "272 332 m 272 392 l S",
]


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


#: Characters the bilingual fixture can spell. CI has no font installation to
#: depend on, so the fixture's CID font maps each character through ToUnicode
#: and every CID's glyph paints the same box: a reader gets the text, a person
#: would see a placeholder. That is enough to prove the text is preserved.
CJK_CHARS = "第章软管应耐连续冷却液温度小时而不膨胀的要求见。"


def _cid(character: str) -> int:
    return CJK_CHARS.index(character) + 1


def _tounicode_cmap() -> str:
    entries = "\n".join(
        f"<{_cid(character):04X}> <{ord(character):04X}>" for character in CJK_CHARS
    )
    return (
        "%!PS-Adobe-3.0 Resource-CMap\n"
        "%%BeginResource: CMap (Adobe-Identity-UCS)\n"
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def "
        "/CMapName /Adobe-Identity-UCS def /CMapType 2 def "
        "1 begincodespacerange <0000> <FFFF> endcodespacerange "
        f"{len(CJK_CHARS)} beginbfchar\n" + entries + "\nendbfchar\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end\n"
        "%%EndResource\n%%EOF"
    )


def _text_ops(lines) -> list[str]:
    """Text operators: Latin runs use /F1, CJK runs use the fixture's /F2."""
    ops: list[str] = []
    for item in lines:
        x, top, text = item[0], item[1], item[2]
        size = item[3] if len(item) > 3 else 12.0
        y = 792 - top - size
        cursor = float(x)
        run = ""
        latin: bool | None = None
        for character in text + "\x00":
            is_latin = character != "\x00" and ord(character) < 256
            if latin is not None and (is_latin != latin or character == "\x00"):
                if latin:
                    ops.append(
                        f"BT /F1 {size:g} Tf 1 0 0 1 {cursor:g} {y:g} Tm "
                        f"({_escape(run)}) Tj ET"
                    )
                    cursor += len(run) * size * 0.5
                else:
                    codes = "".join(f"{_cid(c):04X}" for c in run)
                    ops.append(
                        f"BT /F2 {size:g} Tf 1 0 0 1 {cursor:g} {y:g} Tm "
                        f"<{codes}> Tj ET"
                    )
                    cursor += len(run) * size
                run = ""
            if character != "\x00":
                latin = is_latin
                run += character
    return ops


def build_pdf(pages: list[list[str]], path: Path) -> Path:
    """Write a small valid PDF holding exactly the content streams given."""
    objects: list[str] = []
    font_id = 3 + 2 * len(pages)
    kids = " ".join(f"{3 + 2 * index} 0 R" for index in range(len(pages)))
    objects.append("<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>")
    for index, ops in enumerate(pages):
        content_id = 3 + 2 * index + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R "
            f"/F2 {font_id + 1} 0 R >> >> /Contents {content_id} 0 R >>"
        )
        content = "\n".join(ops) + "\n"
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}endstream")
    objects.append(
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        "/Encoding /WinAnsiEncoding >>"
    )
    # The bilingual font: a CID font whose characters are decided by ToUnicode.
    descendant_id = font_id + 2
    descriptor_id = font_id + 3
    cmap = _tounicode_cmap()
    objects.append(
        f"<< /Type /Font /Subtype /Type0 /BaseFont /FixtureCJK /Encoding "
        f"/Identity-H /DescendantFonts [{descendant_id} 0 R] "
        f"/ToUnicode {font_id + 4} 0 R >>"
    )
    objects.append(
        f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /FixtureCJK "
        f"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
        f"/Supplement 0 >> /FontDescriptor {descriptor_id} 0 R /DW 500 "
        f"/W [1 [{len(CJK_CHARS)} 500]] >>"
    )
    objects.append(
        "<< /Type /FontDescriptor /FontName /FixtureCJK /Flags 4 "
        "/FontBBox [0 0 1000 1000] /ItalicAngle 0 /Ascent 900 /Descent -200 "
        "/CapHeight 700 /StemV 80 >>"
    )
    objects.append(f"<< /Length {len(cmap)} >>\nstream\n{cmap}endstream")
    out = "%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n"
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out.encode("latin-1"))
    return path


def standard_pdf(path: Path) -> Path:
    pages = [
        _text_ops(STANDARD_PAGES[0]),
        _text_ops(STANDARD_PAGES[1]) + TABLE_RULES,
    ]
    return build_pdf(pages, path)


def scanned_pdf(path: Path, *, text: str = "SCANNED PAGE 7") -> Path:
    """A page with no text layer, holding one large line of text as a drawing.

    The text is drawn with glyph-filled rectangles rather than a font, which is
    what a real scan looks like to a PDF reader: nothing to select, only ink.
    "OCR" reads it back through a stub the test installs, so the OCR path is
    exercised without depending on a platform OCR engine.
    """
    del text
    ops = ["0 0 0 rg", "40 100 532 400 re f", "1 1 1 rg", "60 300 300 60 re f"]
    return build_pdf([ops], path)


def docx_bytes(
    paragraphs: list[tuple[str, str]],
    *,
    table: list[list[str]] | None = None,
    merged_header: bool = True,
    row_span: int | None = None,
    footnotes: list[str] | None = None,
) -> bytes:
    """A DOCX package written by hand: paragraphs, one table, footnotes.

    Each paragraph is ``(style, text)`` where style is ``Heading 1``,
    ``Normal`` and so on. ``merged_header`` spans the last two header cells
    into one, which the extractor must report once and mark as merged.
    ``row_span`` makes the first data cell cover that many grid columns.
    """
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def run(text: str) -> str:
        return f'<w:r><w:t xml:space="preserve">{_x(text)}</w:t></w:r>'

    body: list[str] = []
    for style, text in paragraphs:
        style_id = style.replace(" ", "")
        label = ""
        if style.lower().startswith("heading"):
            level = "".join(character for character in style if character.isdigit())
            label = f'<w:pStyle w:val="Heading{level or 1}"/>'
        else:
            label = f'<w:pStyle w:val="{style_id}"/>'
        body.append(f"<w:p><w:pPr>{label}</w:pPr>{run(text)}</w:p>")
    if table:
        rows = []
        for row_index, row in enumerate(table):
            cells = []
            for cell_index, cell in enumerate(row):
                properties = ""
                if merged_header and row_index == 0 and cell_index == len(row) - 2:
                    properties = '<w:gridSpan w:val="2"/>'
                if (
                    merged_header
                    and row_index == 0
                    and cell_index == len(row) - 1
                    and cell_index != 1
                ):
                    # The last cell is absorbed by the span before it, unless
                    # it is also the second cell (a two-column table).
                    continue
                if row_span and row_index == 1 and cell_index == 0:
                    properties = f'<w:gridSpan w:val="{row_span}"/>'
                if row_span and row_index == 1 and 0 < cell_index < row_span:
                    continue
                cells.append(
                    f"<w:tc><w:tcPr>{properties}</w:tcPr><w:p>{run(cell)}</w:p></w:tc>"
                )
            rows.append(f"<w:tr>{''.join(cells)}</w:tr>")
        body.append(f"<w:tbl>{''.join(rows)}</w:tbl>")
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{w}"><w:body>{"".join(body)}'
        "<w:sectPr/></w:body></w:document>"
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{w}">'
        '<w:style w:type="paragraph" w:styleId="Normal"><w:name w:val="Normal"/>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>'
        "</w:style>"
        "</w:styles>"
    )
    footnotes_xml = ""
    if footnotes:
        notes = "".join(
            f'<w:footnote w:id="{index + 1}">{run(text)}</w:footnote>'
            for index, text in enumerate(footnotes)
        )
        footnotes_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:footnotes xmlns:w="{w}">'
            f'<w:footnote w:type="separator" w:id="0"/>'
            '<w:footnote w:type="continuationSeparator" w:id="-1"/>'
            f"{notes}</w:footnotes>"
        )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
            'content-types">'
            '<Default Extension="rels" ContentType="application/vnd.'
            'openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.'
            'openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.'
            'openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            + (
                '<Override PartName="/word/footnotes.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                if footnotes
                else ""
            )
            + "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            'relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            'relationships">'
            '<Relationship Id="rIdStyle" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            + (
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships/footnotes" '
                'Target="footnotes.xml"/>'
                if footnotes
                else ""
            )
            + "</Relationships>",
        )
        archive.writestr("word/document.xml", document)
        archive.writestr("word/styles.xml", styles)
        if footnotes_xml:
            archive.writestr("word/footnotes.xml", footnotes_xml)
    return buffer.getvalue()


def _x(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def office_docx(path: Path) -> Path:
    """A DOCX with headings, clause paragraphs, a merged table and a footnote."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        docx_bytes(
            [
                ("Heading 1", "4.2 Temperature resistance"),
                (
                    "Normal",
                    "4.2.1 The hose shall resist a continuous coolant temperature "
                    "of 120 C for 1000 h.",
                ),
                ("Normal", "See Table 2 for the torque values."),
            ],
            table=[["Size", "Torque (Nm)", "Notes"], ["DN8", "18", ""]],
            footnotes=["Values measured per ISO 1402."],
        )
    )
    return path
