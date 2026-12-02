"""Open one citation's exact evidence: its page, clause, table cell or figure.

A citation names one ``ontology_evidence`` record, and what a reader needs is
not the record but the place it was read from: page 7, clause 4.3.2, the cell
at row ``Rated 150 °C`` and column ``Temp`` of table 2. This module turns that
record into a *view*: the structured locator as the snapshot stored it, the
original file behind it as a served asset, and — where the format allows it —
the exact structural position of the citation.

The rules it keeps:

* **No locator is invented.** A field the extraction never read is absent, not
  guessed. A table cell is a cell only when the record names its table, row
  and column; when one part is missing the view says which part, instead of
  pointing at the whole table.
* **Exact navigation only where it is really exact.** A recorded page is
  checked against the document's own page count before a ``#page=`` link is
  offered, so a citation can never open past the end of the file. A PDF is
  shown by the browser at that page. An Office document has no viewer, so the
  view gives its structural position (page, clause, table, row, column) rather
  than rendering it, and an Office citation whose document is really a package
  (DOCX, XLSX) has no trustworthy page count, so it gets no page link.
* **A page link needs a local PDF.** It is offered when the cited asset is a
  PDF, or an Office asset with a PDF generated locally from it beside it in the
  import root. Nothing is converted on demand: an asset with no derivative says
  so.
* **The file is only served while the citation is live.** The evidence read
  applies the corpus, notebook scope, pinned snapshot and live binding checks;
  the file is then taken from the import root at the recorded key and served
  only while its digest still matches. A deleted Source or a replaced file is
  reported rather than opened.

The scope rules are :mod:`open_notebook.ontology.retrieval`'s own and are
applied afresh on every call.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from open_notebook.exceptions import InvalidInputError, NotFoundError
from open_notebook.ontology import manifest as manifest_module
from open_notebook.ontology import retrieval
from open_notebook.ontology.config import get_ontology_settings

#: The format of a rendered evidence view.
VIEW_FORMAT = "racn-evidence-view/1"

#: Media type to how the browser shows it. Everything else is a download or
#: plain text, decided by :func:`render_kind`.
_PDF_MEDIA = "application/pdf"
_OFFICE_FORMATS: dict[str, str] = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/msword": "doc",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
}
_OFFICE_SUFFIXES: dict[str, str] = {
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".doc": "doc",
    ".rtf": "rtf",
}
_TEXT_SUFFIXES = frozenset({".txt", ".md", ".csv"})
_TEXT_MEDIA_PREFIXES = ("text/",)
#: A derived PDF sits beside its original under the same stem.
_DERIVATIVE_SUFFIX = ".pdf"

_MAX_SNIPPET = 400


# --------------------------------------------------------------------------
# Where a citation points


@dataclass(frozen=True)
class Target:
    """What one citation points at, decided by the fields it really carries."""

    kind: str
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    clause: str | None = None
    table: str | None = None
    row: str | None = None
    row_label: str | None = None
    column: str | None = None
    figure: str | None = None
    complete: bool = True
    missing: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "page": self.page,
            "bbox": list(self.bbox) if self.bbox else None,
            "clause": self.clause,
            "table": self.table,
            "row": self.row,
            "row_label": self.row_label,
            "column": self.column,
            "figure": self.figure,
            "complete": self.complete,
            "missing": list(self.missing),
        }


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _page(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        page = int(value)
    except (TypeError, ValueError):
        return None
    return page if page >= 1 else None


def target(locator: Mapping[str, Any] | None) -> Target:
    """What a citation points at, from the fields it really carries.

    The table is checked before the clause on purpose: a clause number in a
    table header would otherwise hide the cell the citation is about.
    """
    values = dict(locator or {})
    page = _page(values.get("page"))
    bbox = retrieval._bbox(values)
    clause = _text(values.get("clause"))
    table = _text(values.get("table"))
    row_label = _text(values.get("row_label"))
    row = _text(values.get("row")) or row_label
    column = _text(values.get("column"))
    figure = _text(values.get("figure"))
    if table and row and column:
        return Target(
            kind="table_cell",
            page=page,
            bbox=bbox,
            clause=clause,
            table=table,
            row=row,
            row_label=row_label,
            column=column,
        )
    if table:
        missing = tuple(
            name
            for name, found in (
                ("row", bool(row)),
                ("column", bool(column)),
            )
            if not found
        )
        # A table named without its row and column is the table (or the clause
        # inside it), not a cell; when the row or the column is named but the
        # other is not, it is a part of a cell and the missing part is reported.
        return Target(
            kind="table_cell" if row or column else "table",
            page=page,
            bbox=bbox,
            clause=clause,
            table=table,
            row=row,
            row_label=row_label,
            column=column,
            complete=not missing,
            missing=missing,
        )
    if clause:
        return Target(kind="clause", page=page, bbox=bbox, clause=clause)
    if figure:
        return Target(kind="figure", page=page, bbox=bbox, figure=figure)
    if page is not None:
        return Target(kind="page", page=page, bbox=bbox)
    return Target(kind="record", complete=False, missing=("page",))


# --------------------------------------------------------------------------
# What the browser can show


#: PDF dictionaries the page counter reads, matched with nesting. The closing
#: marker is tried first: ``[^<>]`` alone would consume the first ``<`` of a
#: nested ``<<``, and the walk would then run straight past the close of the
#: outer dictionary and swallow whatever records follow. A stream *body* never
#: opens one (it is removed before the walk).
_PDF_DICTIONARY = re.compile(rb"<<(?:>>|<<|[^<>])*>>", re.S)
_PDF_PAGE_TYPE = re.compile(rb"/Type\s*/Page(?![s\w])")
_PDF_PAGES_TYPE = re.compile(rb"/Type\s*/Pages(?![s\w])")
_PDF_COUNT = re.compile(rb"/Count\s+(\d+)")
#: ``stream`` opens a stream body and ``endstream`` closes it. The spec puts an
#: end-of-line marker after ``stream``, but files in the wild (and this
#: repository's own fixture builder) write ``stream\n…endstream`` with no
#: marker before ``endstream``, so both are accepted.
_STREAM_BODY = re.compile(rb"stream(?:\r\n|\n|\r)(.*?)endstream", re.S)


def page_count(path: Path) -> int | None:
    """A PDF's own page count, or ``None`` when it cannot be read.

    Read from the document's page tree, not from its bytes: every dictionary in
    the file is inspected, a dictionary whose ``/Type`` is ``/Pages`` is a tree
    node carrying its own ``/Count``, and a ``/Type /Page`` is one page. Text
    inside a stream body is not a dictionary, so a content stream that prints
    ``/Type /Page`` cannot add a page, and a page's own entry does not nest, so
    it cannot be counted twice.

    The tree root's ``/Count`` is the answer when the file states it: a page
    tree node must carry one, and it counts every page beneath it however the
    pages themselves are stored (or compressed). ``None`` means the file states
    no page tree (or could not be read), which is answered by offering no page
    link rather than a count nobody can vouch for.
    """
    try:
        with path.open("rb") as handle:
            data = handle.read()
    except OSError:
        return None
    if not data.startswith(b"%PDF"):
        return None
    # The dictionaries around a stream object (`<< /Length 12 >> stream …
    # endstream`) are outside the body and stay. Uncompressed page text that
    # prints the same markers is protected by the dictionary walk, which only
    # reads a balanced `<< … >>` run.
    outside = _STREAM_BODY.sub(b" ", data)
    nodes: list[int] = []
    pages = 0
    for match in _PDF_DICTIONARY.finditer(outside):
        dictionary = match.group(0)
        # A page tree node and a page both carry a `/Type`, and its `/Count`
        # lives in a dictionary nested inside it: classify by the tree node
        # first, or the root would be counted as one page and its count lost.
        if _PDF_PAGES_TYPE.search(dictionary):
            count = _PDF_COUNT.search(dictionary)
            if count is not None:
                nodes.append(int(count.group(1)))
        elif _PDF_PAGE_TYPE.search(dictionary):
            pages += 1
    if nodes:
        return max(nodes)
    # Without a tree the file does not state its page count, and a partial
    # count would offer a page link for a document nobody can vouch for.
    return None


def render_kind(media_type: str | None, filename: str | None) -> str:
    """How the browser shows an asset: ``pdf``, an Office format, text or download."""
    value = (media_type or "").split(";", 1)[0].strip().lower()
    suffix = Path(filename or "").suffix.lower()
    if value == _PDF_MEDIA or (not value and suffix == ".pdf"):
        return "pdf"
    if value in _OFFICE_FORMATS:
        return _OFFICE_FORMATS[value]
    if value in ("", "application/octet-stream", "binary/octet-stream"):
        return _OFFICE_SUFFIXES.get(suffix, "download")
    if value.startswith(_TEXT_MEDIA_PREFIXES) or suffix in _TEXT_SUFFIXES:
        return "text"
    return "download"


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_asset_digest(path: Path) -> str:
    """The asset digest of a file: SHA-256 over its bytes.

    An imported asset records this digest when it is staged, and the view
    compares the file on disk against it before serving anything, so a replaced
    file is reported instead of opened next to an old citation.
    """
    return _digest(path)


def _derivative(original: Path, root: Path) -> Path | None:
    """A PDF generated locally from ``original``, sitting beside it in ``root``.

    The candidate is resolved before it is accepted, so a sibling name that is
    a symlink to somewhere else is refused instead of served: what the viewer
    opens is a file of the import collection, never a link out of it.
    """
    if original.suffix.lower() == _DERIVATIVE_SUFFIX:
        return None
    candidate = original.with_suffix(_DERIVATIVE_SUFFIX)
    if not candidate.is_file():
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_relative_to(root.resolve()):
        return None
    return resolved


# --------------------------------------------------------------------------
# The evidence under its scope


@dataclass(frozen=True)
class Located:
    """One evidence record, the file it was read from and the view of it."""

    evidence: dict[str, Any]
    target: Target
    path: Path | None
    derivative: Path | None
    unavailable: str | None
    media_type: str | None
    media_name: str | None


def _check_id(evidence_id: str) -> str:
    parsed = str(evidence_id or "").strip()
    if parsed.split(":", 1)[0] != "ontology_evidence" or len(parsed) > 200:
        raise InvalidInputError("evidence id must be an ontology_evidence key")
    return parsed


async def locate(scope: retrieval.RetrievalScope, evidence_id: str) -> Located:
    """Resolve one evidence record and the file behind it, under ``scope``.

    :func:`retrieval.resolve_evidence` applies the corpus, notebook, snapshot
    and live binding checks, so an id outside the scope is a ``404`` exactly as
    an id that names nothing. The file then comes from the read-only import
    root at the key the import recorded, never from a path in the request, and
    is kept only while its digest is the one the evidence was staged against.
    """
    parsed = _check_id(evidence_id)
    evidence = await retrieval.resolve_evidence(scope, parsed)
    asset = evidence.get("asset") or {}
    settings = get_ontology_settings()
    key = asset.get("manifest_key")
    media_type = asset.get("media_type")
    path: Path | None = None
    unavailable: str | None = None
    if not evidence.get("source_id"):
        raise NotFoundError("the evidence names no source")
    if settings.import_root is None:
        unavailable = "no import root is configured"
    elif not key:
        unavailable = "the import recorded no asset for this evidence"
    else:
        candidate = manifest_module.resolve_manifest_key(settings.import_root, str(key))
        if not candidate.is_file():
            unavailable = "the original file is no longer in the import root"
        else:
            path = candidate
            expected = str(asset.get("sha256") or "")
            if expected:
                digest = await asyncio.to_thread(_digest, candidate)
                if digest != expected:
                    path = None
                    unavailable = "the file changed since the evidence was read"
    derivative: Path | None = None
    if path is not None and settings.import_root is not None:
        derivative = await asyncio.to_thread(_derivative, path, settings.import_root)
    locator = dict(evidence.get("locator") or {})
    return Located(
        evidence=evidence,
        target=target(locator),
        path=path,
        derivative=derivative,
        unavailable=unavailable,
        media_type=media_type,
        media_name=str(key) if key else None,
    )


def structure(found: Target) -> dict[str, Any]:
    """The document's own structure a view navigates by."""
    return {
        "kind": found.kind,
        "clause": found.clause,
        "table": found.table,
        "row": found.row,
        "row_label": found.row_label,
        "column": found.column,
        "figure": found.figure,
        "complete": found.complete,
        "missing": list(found.missing),
    }


def _snippet(value: Any) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    return text if len(text) <= _MAX_SNIPPET else text[: _MAX_SNIPPET - 1] + "…"


def _page_link(found: Target, url: str, count: int | None) -> str | None:
    """A ``#page=`` link for a checked page, never for an unchecked one."""
    if found.page is None or count is None or found.page > count:
        return None
    return f"{url}#page={found.page}"


def render_of(
    located: Located,
    *,
    asset_url: str,
    derivative_url: str,
) -> dict[str, Any]:
    """How the browser shows one located evidence record.

    ``asset_url`` and ``derivative_url`` are the routes the API serves those
    files from; this module never spells a path, and every URL it returns is
    one of them, with a ``#page=`` fragment appended only for a page that was
    checked against the document.
    """
    found = located.target
    if located.path is None:
        return {
            "mode": "unavailable",
            "format": None,
            "unavailable_reason": located.unavailable,
            "url": None,
            "page": found.page,
            "page_count": None,
            "page_link": None,
            "structural": structure(found),
        }
    kind = render_kind(located.media_type, located.media_name)
    if kind == "pdf":
        count = page_count(located.path)
        return {
            "mode": "pdf",
            "format": None,
            "unavailable_reason": None,
            "url": asset_url,
            "page": found.page,
            "page_count": count,
            "page_link": _page_link(found, asset_url, count),
            "derivative": False,
            "structural": structure(found),
        }
    if kind in _OFFICE_FORMATS.values() or kind == "text":
        if located.derivative is not None:
            count = page_count(located.derivative)
            return {
                "mode": "pdf",
                "format": None,
                "unavailable_reason": None,
                "url": derivative_url,
                "page": found.page,
                "page_count": count,
                "page_link": _page_link(found, derivative_url, count),
                "derivative": True,
                "structural": structure(found),
            }
        office = kind in _OFFICE_FORMATS.values()
        return {
            "mode": "office" if office else "text",
            "format": kind if office else None,
            "unavailable_reason": (
                None if office else "no local PDF of this document has been generated"
            ),
            "url": asset_url,
            "page": None,
            "page_count": None,
            "page_link": None,
            "derivative": False,
            "structural": structure(found),
        }
    return {
        "mode": "download",
        "format": None,
        "unavailable_reason": None,
        "url": asset_url,
        "page": None,
        "page_count": None,
        "page_link": None,
        "derivative": False,
        "structural": structure(found),
    }


async def view(
    scope: retrieval.RetrievalScope,
    evidence_id: str,
    *,
    asset_url: str,
    derivative_url: str,
) -> dict[str, Any]:
    """One citation's exact view: its locator, its record and what to open."""
    located = await locate(scope, evidence_id)
    return view_of(located, asset_url=asset_url, derivative_url=derivative_url)


def view_of(
    located: Located,
    *,
    asset_url: str,
    derivative_url: str,
) -> dict[str, Any]:
    """The view of an already located citation."""
    evidence = located.evidence
    asset = evidence.get("asset") or {}
    source = evidence.get("source") or {}
    shown = render_of(located, asset_url=asset_url, derivative_url=derivative_url)
    live = shown["mode"] != "unavailable"
    return {
        "format": VIEW_FORMAT,
        "evidence_id": evidence.get("evidence_id"),
        "citation": evidence.get("citation"),
        "corpus_id": evidence.get("corpus"),
        "snapshot_id": evidence.get("snapshot_id"),
        "snapshot_key": evidence.get("snapshot_key"),
        "edition": evidence.get("edition"),
        "revision_id": evidence.get("revision_id"),
        "assertion_id": evidence.get("assertion_id"),
        "role": evidence.get("role"),
        "live": live,
        "statement": _snippet(evidence.get("statement")),
        "source": {
            "id": evidence.get("source_id"),
            "title": source.get("title"),
        },
        "asset": {
            "id": asset.get("id"),
            "sha256": asset.get("sha256"),
            "media_type": asset.get("media_type"),
            "available": live,
            "url": asset_url if live else None,
            "derivative_url": (derivative_url if shown.get("derivative") else None),
        },
        "locator": dict(evidence.get("locator") or {}),
        "target": located.target.as_dict(),
        "render": shown,
        # A recorded box is page coordinates on the page the record names,
        # not a share of its width and height: the page's own size is not
        # recorded, so the box says where the site is by the document's
        # measure and the viewer places nothing over a page image with it.
        "coordinate_system": "page_points" if located.target.bbox else None,
    }


async def derivative_for_evidence(
    scope: retrieval.RetrievalScope, evidence_id: str
) -> tuple[str, dict[str, Any]]:
    """The locally generated PDF of one evidence record, under the same scope.

    The evidence must be readable under the scope and its original binding
    live; the derivative then only has to exist. It carries no recorded digest
    because a derivative is a local convenience and never evidence itself.
    """
    located = await locate(scope, evidence_id)
    if located.derivative is None:
        raise NotFoundError("no locally generated PDF exists for this document")
    return str(located.derivative), {
        "evidence_id": located.evidence.get("evidence_id"),
        "media_type": _PDF_MEDIA,
        "filename": located.derivative.name,
        "sha256": await asyncio.to_thread(_digest, located.derivative),
    }


__all__ = (
    "VIEW_FORMAT",
    "Located",
    "Target",
    "derivative_for_evidence",
    "file_asset_digest",
    "locate",
    "page_count",
    "render_kind",
    "render_of",
    "structure",
    "target",
    "view",
    "view_of",
)
