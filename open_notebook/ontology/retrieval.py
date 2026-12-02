"""Scoped passage and ontology retrieval for Search and Ask (issue #23).

The module answers one question from a published ontology snapshot under an
explicit corpus and notebook scope:

* :func:`retrieve_evidence` resolves the corpus, a nonempty notebook scope and
  one published, pinned snapshot, then reads the snapshot's records **through
  that scope**. Scope is applied before any ranking, and every graph hop (a
  reference from one claim, the edition a reference names, the evidence of a
  neighbour) re-checks the scope instead of trusting the stored link.
* :func:`resolve_evidence` opens one registered evidence record by id, with the
  same scope check, and hands out its asset only when the live binding still
  holds.
* :func:`issue_citations` is the only way an evidence ID reaches an answer:
  the model's prose is re-read and every citation key it wrote must be in the
  registry this request built. A hallucinated key or one whose source was
  deleted is dropped and reported, never passed through.

Two outputs are kept apart: :class:`EvidenceRegistry` is the structured,
deterministic record (evidence ID, source, asset digest, edition, page,
clause, table/row/column or figure, bounding box), and the applicability rows
are computed from the snapshot rather than asked of the model. Model prose only
ever cites those IDs.

Ordering is deliberate: an exact designation or clause named in the query
("ISO 1402:2009", "clause 4.3.2") outranks every keyword or vector hit, and a
requirement the corpus records as invoking a requested edition follows it.
Keyword hits on passage text follow, then the bare assertion hits, then the
bounded graph expansion, and optionally vector discovery as the weakest
source. Each tier has its own key so a higher-scoring fuzzy or vector hit can
never overtake an exact target.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Collection, Iterable, Mapping, Sequence

from open_notebook.exceptions import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
)
from open_notebook.ontology import repository
from open_notebook.ontology.models import canonical_json, make_key, sha256_text

#: The retrieval modes Search and Ask accept.
RETRIEVAL_MODES: tuple[str, ...] = ("keyword", "vector", "ontology")

#: How many more candidates than the requested limit are ranked, so the
#: bounded graph expansion and the exit targets still fit inside the limit.
_RANK_OVERFETCH = 4

#: How many graph hops past a matched claim are followed.
MAX_GRAPH_HOPS = 2
#: How many references one claim follows on one hop.
MAX_REFERENCES_PER_HOP = 4
#: How many requirements one edition / clause target may pull in.
MAX_EDITION_REQUIREMENTS = 16
#: How many evidence records one matched claim contributes.
MAX_EVIDENCE_PER_CLAIM = 4
#: How many query terms go to the keyword and vector searches.
MAX_QUERY_TERMS = 8
#: Upper bound on the prompt text one piece of evidence contributes.
MAX_EVIDENCE_CHARS = 600
#: Upper bound on the prompt text the whole evidence set contributes.
MAX_PROMPT_CHARS = 24000

#: Weights inside one tier; a tier dominates every weaker tier.
_KEYWORD_WEIGHT = 1.0
_ASSERTION_WEIGHT = 0.5
_GRAPH_WEIGHT = 0.35
_VECTOR_WEIGHT = 0.3

_TIER_BONUS = {
    "exact": 3.0,
    "edition": 2.0,
    "exact_clause": 2.0,
    "keyword": 1.0,
    "graph": 0.5,
    "vector": 0.0,
}

_WORD = re.compile(r"[^\W_]+(?:[.\-:][^\W_]+)*", re.UNICODE)
#: Words a standard designation may start with. The family part of a
#: designation is only these, so ordinary prose in front of a number
#: (``does ISO`` in "What does ISO 1402:2019 require?") is not swallowed.
_STANDARD_WORDS = (
    "ISO|IEC|EN|DIN|BS|ANSI|ASTM|ASME|UL|CSA|JIS|GB|SAE|MIL|NF|UNI|NEN|"
    r"VDE|SIS|SFS|NBN|SN|MSZ|STN|GOST|KS|IS|SAA|CAN|ABNT|EN\s+ISO"
)
_DESIGNATION = re.compile(
    # Consecutive standard prefixes are one family ("DIN EN 853",
    # "BS EN ISO 1402"); an ordinary word in front of a number is not.
    r"(?<![\w.-])(?P<family>\b(?:(?:" + _STANDARD_WORDS + r")\s+)*"
    r"(?:" + _STANDARD_WORDS + r")\b)"
    r"\s*(?P<number>\d{2,6}(?:[.\-/]\d{1,4})*)"
    r"(?:\s*[:\-]\s*(?P<year>(?:19|20)\d{2}))?(?![\w.-])",
    re.IGNORECASE,
)
_CLAUSE = re.compile(
    # A named clause may be top level ("clause 5") or nested ("4.3.2").
    r"\b(?:clause|cl\.|section|§|par\.?|paragraph)\s*"
    r"(?P<clause>\d+(?:\.\d+){0,5})\b",
    re.IGNORECASE,
)
#: A record key or a canonical ``urn:racn:`` IRI, read as one token.
_RECORD_REF = re.compile(
    r"\burn:racn:[A-Za-z0-9_.:-]+(?:/[A-Za-z0-9_.:-]+)?"
    r"|\b(?:ontology_edition|ontology_spec_family):[A-Za-z0-9_-]+"
)

#: A dotted number followed by an engineering unit is a measurement, never a
#: clause number.
_UNITS = (
    r"bar\.g|mbar|kpa|mpa|bar|psi|pa|nm|kn|n|kg|mg|g|mm|cm|km|m|in|inch|inches|"
    r"hrs?|hours?|h|mins?|minutes?|s|secs?|seconds?|days?|years?|"
    r"\u00b0c|degc|c|\u00b0f|degf|f|k|kv|mv|v|ma|a|kw|mw|w|khz|mhz|hz|"
    r"%|ml|l|liters?|litres?|rpm|ph|ohm|db|dn|ppm|ppb|parts"
)
#: A record key or a canonical ``urn:racn:`` IRI, read as one token.
_RECORD_REF = re.compile(
    r"\burn:racn:[A-Za-z0-9_.:-]+(?:/[A-Za-z0-9_.:-]+)?"
    r"|\b(?:ontology_edition|ontology_spec_family):[A-Za-z0-9_-]+"
)

#: A dotted number followed by an engineering unit is a measurement, never a
#: clause number.
_MEASUREMENT_UNIT = re.compile(
    r"^\s+(?:" + _UNITS + r")(?![a-z0-9])", re.IGNORECASE | re.ASCII
)
#: A bare dotted number and what follows it, up to the end of the sentence.
_IMPLICIT_CLAUSE = re.compile(r"(?<![\w.])(?P<clause>\d+(?:\.\d+){1,5})\b(.*)")

_CITATION = re.compile(r"\[((?:evidence:)?ontology_evidence:[0-9A-Za-z_-]+)\]")

#: Words that name a requirement rather than its subject.
_STOPWORDS = frozenset(
    """
    a an and are as at be by for from has have how in into is it its of on or
    that the their this to was were what when where which who why will with
    shall should must may can does do not no any all about per
    clause section figure table page per see
    """.split()
)


# --------------------------------------------------------------------------
# Errors


def _with(row: EvidenceRow, **changes: Any) -> EvidenceRow:
    """A copy of ``row`` with some fields changed (it is a frozen record)."""
    return replace(row, **changes)


class EvidenceUnavailable(NotFoundError):
    """An evidence record cannot be emitted again: its live binding is gone."""

    def __init__(self, reason: str, evidence_id: str) -> None:
        super().__init__(f"evidence {evidence_id} is no longer available: {reason}")
        self.reason = reason
        self.evidence_id = evidence_id


# --------------------------------------------------------------------------
# The request


@dataclass(frozen=True)
class RetrievalScope:
    """One ontology retrieval request's corpus, notebooks and options."""

    corpus: str
    notebook_ids: Sequence[str]
    mode: str = "ontology"
    snapshot_id: str | None = None
    limit: int = 10
    vector: bool = False
    terms: Sequence[str] = ()
    embedding_model: Any = None

    def __post_init__(self) -> None:
        if self.mode not in RETRIEVAL_MODES:
            raise InvalidInputError(f"Unknown retrieval mode: {self.mode!r}")
        if not self.corpus or not str(self.corpus).strip():
            raise InvalidInputError("ontology retrieval requires a corpus (corpus_id)")
        if not self.notebook_ids:
            raise InvalidInputError(
                "ontology retrieval requires the selected notebooks (notebook_ids)"
            )
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise InvalidInputError("limit must be an integer")
        if self.limit < 1:
            raise InvalidInputError("limit must be at least 1")


@dataclass(frozen=True)
class Condition:
    """What a query names by identifier rather than by words."""

    editions: tuple[str, ...] = ()
    clauses: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.editions and not self.clauses

    def as_dict(self) -> dict[str, Any]:
        return {"editions": list(self.editions), "clauses": list(self.clauses)}


def parse_condition(query: str) -> Condition:
    """The edition designations and clause numbers a query states.

    An edition is a designation-shaped token (``ISO 1402``, ``ISO 1402:2009``,
    ``DIN EN 853``) or an edition / family record key or ``urn:racn:`` IRI. A
    clause is ``clause 4.3.2``-shaped. Both are kept as written, so resolution
    against what the corpus holds is what decides them.
    """
    text = " ".join(str(query or "").split())
    editions: list[str] = []
    for match in _DESIGNATION.finditer(text):
        year = f":{match.group('year')}" if match.group("year") else ""
        designation = (
            " ".join(match.group("family").upper().split())
            + " "
            + match.group("number")
            + year
        )
        if designation not in editions:
            editions.append(designation)
    # Record keys and canonical IRIs are read whole, before any word
    # splitting: "ontology_edition:abc" and "urn:racn:ontology_edition/abc"
    # name one record, not a word, a colon and a path.
    for match in _RECORD_REF.finditer(text):
        token = match.group(0)
        if token not in editions:
            editions.append(token)
    clauses: list[str] = []
    for match in _CLAUSE.finditer(text):
        clause = match.group("clause")
        if clause not in clauses:
            clauses.append(clause)
    if not clauses:
        # A bare dotted number is a clause reference when no unit follows it:
        # "what does 4.3.2 require" is a clause, "4.2 bar" is a measurement.
        for match in _IMPLICIT_CLAUSE.finditer(text):
            token = match.group("clause")
            rest = re.split(r"[.?!;]", match.group(2), maxsplit=1)[0]
            if _MEASUREMENT_UNIT.match(rest):
                continue
            if token not in clauses:
                clauses.append(token)
    return Condition(editions=tuple(editions), clauses=tuple(clauses))


def query_terms(query: str) -> list[str]:
    """The words a keyword or vector search uses, without stopwords."""
    terms: list[str] = []
    for token in _WORD.findall(str(query or "")):
        for part in re.split(r"[.\-:]", token):
            lowered = part.lower()
            if len(lowered) < 2 or lowered in _STOPWORDS or lowered in terms:
                continue
            terms.append(lowered)
    return terms[:MAX_QUERY_TERMS]


# --------------------------------------------------------------------------
# The registry


@dataclass(frozen=True)
class EvidenceRow:
    """One evidence record, with the fields a citation needs.

    ``binding_sha256`` is the asset digest the evidence was staged against.
    The same digest is re-read from the live binding before a citation is
    emitted, so a replaced file or an invalidated binding is reported rather
    than cited.
    """

    evidence_id: str
    corpus: str
    revision: str
    assertion: str | None
    statement: str | None
    source: str
    asset: str | None
    binding_sha256: str | None
    edition: str | None
    page: int | None
    printed_label: str | None
    clause: str | None
    table: str | None
    row: Any
    row_label: str | None
    column: str | None
    figure: str | None
    bbox: tuple[float, float, float, float] | None
    tier: str
    score: float
    matched_terms: tuple[str, ...] = ()
    hops: int = 0
    role: str = "supports"
    quote_sha256: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "corpus": self.corpus,
            "revision_id": self.revision,
            "assertion_id": self.assertion,
            "statement": self.statement,
            "source_id": self.source,
            "asset_id": self.asset,
            "binding_sha256": self.binding_sha256,
            "edition": self.edition,
            "page": self.page,
            "printed_label": self.printed_label,
            "clause": self.clause,
            "table": self.table,
            "row": self.row,
            "row_label": self.row_label,
            "column": self.column,
            "figure": self.figure,
            "bbox": list(self.bbox) if self.bbox else None,
            "role": self.role,
            "quote_sha256": self.quote_sha256,
        }

    def locator(self) -> dict[str, Any]:
        """The structured locator, without fields the extraction never read."""
        values: dict[str, Any] = {
            "page": self.page,
            "printed_label": self.printed_label,
            "clause": self.clause,
            "table": self.table,
            "row": self.row,
            "row_label": self.row_label,
            "column": self.column,
            "figure": self.figure,
            "bbox": list(self.bbox) if self.bbox else None,
        }
        return {name: value for name, value in values.items() if value is not None}


@dataclass(frozen=True)
class CitationResult:
    """An answer's prose with only registered, live evidence IDs in it."""

    text: str
    evidence_ids: tuple[str, ...]
    rejected: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "evidence_ids": list(self.evidence_ids),
            "rejected": [dict(item) for item in self.rejected],
        }


@dataclass
class EvidenceRegistry:
    """This request's evidence: the deterministic record and its citations."""

    scope: RetrievalScope
    corpus_id: str
    snapshot_id: str
    snapshot_key: str
    notebook_ids: tuple[str, ...]
    binding_generation: int
    rows: list[EvidenceRow] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    applicability: list[dict[str, Any]] = field(default_factory=list)
    _by_id: dict[str, EvidenceRow] = field(default_factory=dict, repr=False)
    _citing: set[str] = field(default_factory=set, repr=False)

    def register(self, rows: Iterable[EvidenceRow]) -> None:
        """Register rows this request read, whether or not they are returned."""
        for row in rows:
            self._by_id[row.evidence_id] = row

    def returned(self, rows: Iterable[EvidenceRow]) -> None:
        """The reference order, which is also the report's order."""
        self.rows = list(rows)
        for row in self.rows:
            self._by_id[row.evidence_id] = row
            self._citing.add(row.evidence_id)

    def merge(self, other: "EvidenceRegistry", limit: int | None = None) -> None:
        """Add another query's evidence, keeping the reference and citation order.

        Only evidence of the same corpus, the same pinned snapshot and the same
        notebook scope is merged; anything else is a different answer. With
        ``limit`` the merged set is ranked and cut to it, so several queries
        cannot grow one request's evidence past its own bound.
        """
        if (other.corpus_id, other.snapshot_id) != (self.corpus_id, self.snapshot_id):
            raise InvalidInputError(
                "evidence of another snapshot cannot join this registry"
            )
        if set(other.notebook_ids) != set(self.notebook_ids):
            raise InvalidInputError(
                "evidence of another notebook scope cannot join this registry"
            )
        for row in other.rows:
            current = self._by_id.get(row.evidence_id)
            if current is None:
                self.rows.append(row)
                self._by_id[row.evidence_id] = row
                self._citing.add(row.evidence_id)
            elif _stronger(row, current):
                # The later query may find the same evidence at a better tier
                # (a claim that was only a hop is now an exact target).
                position = self.rows.index(current)
                self.rows[position] = row
                self._by_id[row.evidence_id] = row
        for evidence_id, row in other._by_id.items():
            self._by_id.setdefault(evidence_id, row)
        for item in other.applicability:
            if item not in self.applicability:
                self.applicability.append(item)
        if limit is not None and len(self.rows) > limit:
            ranked = _Ranker(len(self.rows))
            for row in self.rows:
                ranked.add(row)
            kept = ranked.rows(limit)
            kept_ids = {row.evidence_id for row in kept}
            self.rows = kept
            self._citing &= kept_ids
            self.applicability = [
                item
                for item in self.applicability
                if item["assertion_id"] in {row.assertion for row in kept}
            ]

    def recorded_ids(self) -> list[str]:
        """The IDs a recorded run names: the returned rows and the hops it read."""
        ahead = sorted(item for item in self._by_id if item not in self._citing)
        return [row.evidence_id for row in self.rows] + ahead

    @property
    def evidence_ids(self) -> list[str]:
        return [row.evidence_id for row in self.rows]

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return [row.as_dict() for row in self.rows]

    def get(self, evidence_id: str) -> EvidenceRow | None:
        return self._by_id.get(str(evidence_id).strip())

    def __contains__(self, evidence_id: object) -> bool:
        return isinstance(evidence_id, str) and evidence_id.strip() in self._by_id

    @property
    def registry_ids(self) -> list[str]:
        return sorted(self._by_id)

    def citation_ids(self) -> list[str]:
        """IDs the answer may cite, in reference order then by expansion."""
        return self.recorded_ids()

    def as_prompt_rows(self) -> list[dict[str, Any]]:
        """The evidence as the Ask prompt shows it, with the same IDs."""
        budget = MAX_PROMPT_CHARS
        shown: list[dict[str, Any]] = []
        ordered = [self._by_id[item] for item in self.registry_ids]
        ordered = [row for row in self.rows] + [
            row for row in ordered if row.evidence_id not in self._citing
        ]
        for row in ordered:
            text = (row.statement or "").strip()
            if len(text) > MAX_EVIDENCE_CHARS:
                text = text[: MAX_EVIDENCE_CHARS - 1] + "…"
            cost = len(text) + 200
            if shown and budget - cost < 0:
                break
            budget -= cost
            shown.append(
                {
                    "evidence_id": row.evidence_id,
                    "statement": text,
                    "evidence_role": "cited"
                    if row.evidence_id in self._citing
                    else "hop",
                    "expanded_age": row.hops,
                    "locator": row.locator(),
                    "edition": row.edition,
                    "matched_terms": list(row.matched_terms),
                }
            )
        return shown

    def as_response(self) -> dict[str, Any]:
        return {
            "retrieval_mode": self.scope.mode,
            "corpus": self.corpus_id,
            "snapshot_id": self.snapshot_id,
            "snapshot_key": self.snapshot_key,
            "scope": {
                "notebooks": list(self.notebook_ids),
                "binding_generation": self.binding_generation,
            },
            "query_condition": self.diagnostics.get("condition"),
            "evidence": self.evidence,
            "evidence_ids": self.evidence_ids,
            "registry_ids": sorted(self._by_id),
            "applicability": [dict(item) for item in self.applicability],
            "diagnostics": self.diagnostics,
        }

    def target(self) -> dict[str, Any] | None:
        """The exit target an exact or edition query names, if it resolved."""
        return self.diagnostics.get("target")


# --------------------------------------------------------------------------
# Reading one pinned snapshot under a scope


@dataclass
class SnapshotView:
    """One published snapshot's records, already filtered by live scope.

    ``items`` is ``None`` for the metadata-only view a citation check builds:
    the snapshot, its bindings and its assets are read afresh (what they say
    now is what decides whether a citation may still be emitted), while the
    records a full read loads are not.
    """

    corpus_id: str
    scope: repository.ScopeResolution
    snapshot: dict[str, Any]
    snapshot_id: str
    snapshot_key: str
    notebook_ids: tuple[str, ...]
    bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)
    items: dict[str, list[dict[str, Any]]] | None = field(default_factory=dict)
    _by_table: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=dict, repr=False
    )

    def _index(self, name: str) -> None:
        items = self.items
        if items is None:
            raise InvalidInputError("this view holds no snapshot records")
        if name not in self._by_table:
            self._by_table[name] = {
                str(row.get("key") or row.get("id")): row
                for row in items.get(name, [])
                if row.get("key") or row.get("id")
            }

    def table(self, name: str) -> list[dict[str, Any]]:
        if self.items is None:
            raise InvalidInputError("this view holds no snapshot records")
        self._index(name)
        return list(self._by_table[name].values())

    def record(self, name: str, identifier: str | None) -> dict[str, Any] | None:
        if not identifier:
            return None
        if self.items is None:
            raise InvalidInputError("this view holds no snapshot records")
        if name not in self._by_table:
            # Index once, then look the identifier up directly: building the
            # whole table per lookup is quadratic for a large snapshot.
            self._index(name)
        return self._by_table[name].get(str(identifier))

    def binding_for(self, source: str) -> dict[str, Any] | None:
        """The live binding of ``source`` this view resolved, if any."""
        for binding in self.bindings.values():
            if binding.get("source") == source:
                return binding
        return None


async def _corpus_and_snapshot(
    corpus_field: str, snapshot_id: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The corpus and the published snapshot the request pins.

    A request that names a snapshot pins it and it must be the corpus' active
    one: answering from a snapshot that is not in force would cite what no
    longer governs. A request that names none pins the active snapshot.
    """
    corpus = await repository.get_corpus(repository.parse_corpus_id(corpus_field))
    active = corpus.get("active_snapshot_id") or corpus.get("active_snapshot")
    if snapshot_id:
        pinned = repository.parse_snapshot_id(str(snapshot_id))
        snapshot = await repository.get_snapshot(pinned)
        if str(snapshot.get("corpus")) != str(corpus.get("corpus_key")):
            raise NotFoundError(
                f"ontology snapshot {snapshot_id} not found in corpus {corpus_field}"
            )
        if not active or str(active) != pinned:
            raise InvalidInputError(
                "the requested snapshot is not the corpus' active snapshot; "
                "retrieval reads what is in force"
            )
    else:
        if not active:
            raise InvalidInputError(
                "the corpus has no published snapshot, so there is nothing to "
                "retrieve from"
            )
        snapshot = await repository.get_snapshot(str(active))
    if str(snapshot.get("status") or "") != "published":
        raise InvalidInputError(
            "the corpus' active snapshot is not published and cannot be read"
        )
    return corpus, snapshot


async def _view(
    scope_req: RetrievalScope,
    snapshot_id: str | None = None,
    *,
    records: bool = True,
) -> SnapshotView:
    """Resolve the request's scope and open its pinned snapshot.

    With ``records`` the snapshot's records are loaded inside the live scope
    (a retrieval read); without it only the snapshot, its live bindings and
    its assets are resolved, which is what a citation check needs.

    The corpus and the pinned snapshot are checked first, so a request that
    cannot be answered because its snapshot or corpus is missing says so
    before it reports that its notebooks reach nothing.
    """
    scope = await repository.resolve_scope(
        scope_req.corpus, scope_req.notebook_ids, include_bindings=True
    )
    archive = await repository.get_corpus(scope.corpus_id)
    if archive.get("lifetime_archived"):
        raise InvalidInputError("the ontology corpus is archived")
    _, snapshot = await _corpus_and_snapshot(scope.corpus_id, snapshot_id)
    snapshot_id_text = str(snapshot.get("id") or snapshot.get("key"))
    snapshot_key = str(snapshot.get("key") or snapshot.get("id"))
    if not scope.sources:
        raise InvalidInputError(
            "none of the selected notebooks reaches a live ontology binding"
        )
    bindings = {str(item["id"]): item for item in scope.bindings}
    assets: dict[str, dict[str, Any]] = {}
    if scope.assets:
        rows = await repository._read_table(
            "ontology_source_asset",
            {
                "assets": [repository._bind_id(item) for item in scope.assets],
                "corpus": repository._bind_id(scope.corpus_id),
            },
            where="id INSIDE $assets AND corpus = $corpus",
        )
        for row in rows:
            identifier = repository._as_id(row.get("id"))
            if identifier:
                assets[identifier] = row
    items: dict[str, list[dict[str, Any]]] | None = None
    if records:
        items = await repository.read_snapshot_items(
            snapshot_key, list(scope.notebooks)
        )
    return SnapshotView(
        corpus_id=scope.corpus_id,
        scope=scope,
        snapshot=snapshot,
        snapshot_id=snapshot_id_text,
        snapshot_key=snapshot_key,
        notebook_ids=tuple(scope.notebooks),
        bindings=bindings,
        assets=assets,
        items=items,
    )


# --------------------------------------------------------------------------
# Rows


def _mapping(value: Any) -> dict[str, Any]:
    """An object field, whether the driver returned it as a dict or as JSON text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _locator(view: SnapshotView | None, evidence: Mapping[str, Any]) -> dict[str, Any]:
    """The evidence row's locator, with its segment's location filled in."""
    values = _mapping(evidence.get("locator"))
    if view is None:
        return values
    segment = view.record(
        "ontology_segment", repository._as_id(evidence.get("segment"))
    )
    if segment is not None:
        for name, value in _mapping(segment.get("locator")).items():
            values.setdefault(name, value)
    passage = view.record(
        "ontology_passage", repository._as_id(evidence.get("passage"))
    )
    if passage is not None:
        for name, value in _mapping(passage.get("locator")).items():
            values.setdefault(name, value)
    return values


def _page(locator: Mapping[str, Any]) -> int | None:
    value = locator.get("page")
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bbox(locator: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    value = locator.get("bbox")
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        numbers = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    return numbers  # type: ignore[return-value]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _statement(view: SnapshotView | None, evidence: Mapping[str, Any]) -> str | None:
    if view is None:  # pragma: no cover - every caller has a view
        return None
    revision = view.record(
        "ontology_assertion_revision",
        repository._as_id(evidence.get("revision")) or evidence.get("revision_key"),
    )
    if revision is not None:
        statement = _text(revision.get("statement"))
        if statement:
            return statement
    segment = view.record(
        "ontology_segment", repository._as_id(evidence.get("segment"))
    )
    if segment is not None:
        return _text(segment.get("text"))
    passage = view.record(
        "ontology_passage", repository._as_id(evidence.get("passage"))
    )
    if passage is not None:
        return _text(passage.get("text"))
    return None


def _assertion_of(view: SnapshotView | None, evidence: Mapping[str, Any]) -> str | None:
    if view is None:  # pragma: no cover - every caller has a view
        return None
    revision = view.record(
        "ontology_assertion_revision",
        repository._as_id(evidence.get("revision")) or evidence.get("revision_key"),
    )
    if revision is None:
        return None
    assertion = repository._as_id(revision.get("assertion")) or revision.get(
        "assertion_key"
    )
    return str(assertion) if assertion else None


def _edition_of(view: SnapshotView | None, assertion_id: str | None) -> str | None:
    if view is None or not assertion_id:
        return None
    assertion = view.record("ontology_assertion", assertion_id)
    if assertion is None:
        return None
    return _text(_mapping(assertion.get("metadata")).get("edition"))


def _binding_digest(view: SnapshotView | None, source: str) -> str | None:
    binding = view.binding_for(source) if view is not None else None
    return binding.get("asset_sha256") if binding else None


def _row_from(
    view: SnapshotView | None,
    evidence: Mapping[str, Any],
    *,
    tier: str = "keyword",
    score: float = 0.0,
    terms: Sequence[str] = (),
    hops: int = 0,
) -> EvidenceRow | None:
    """One registered evidence row, or ``None`` when it leaves the scope."""
    evidence_id = str(evidence.get("key") or evidence.get("id") or "")
    if not evidence_id or evidence_id.split(":", 1)[0] != "ontology_evidence":
        return None
    # Scope is checked here, on every hop, not only when the row was first
    # seen: an evidence row may reach its source through a segment and its
    # asset through a binding, and both are re-read for this request.
    source = repository._as_id(evidence.get("source"))
    if not source and view is not None:
        segment = view.record(
            "ontology_segment", repository._as_id(evidence.get("segment"))
        )
        source = repository._as_id(segment.get("source")) if segment else ""
    asset = repository._as_id(evidence.get("asset"))
    binding_id = repository._as_id(evidence.get("binding"))
    if view is not None:
        if not source or source not in set(view.scope.sources):
            return None
        # The evidence may name its binding or its asset directly; either must
        # be one of the assets this request's live bindings reach.
        if asset and asset not in set(view.scope.assets):
            return None
        if binding_id and binding_id not in view.bindings:
            return None
    elif not source:
        return None
    locator = _locator(view, evidence)
    assertion = _assertion_of(view, evidence)
    return EvidenceRow(
        evidence_id=evidence_id,
        corpus=view.corpus_id if view is not None else "",
        revision=str(
            repository._as_id(evidence.get("revision"))
            or evidence.get("revision_key")
            or ""
        ),
        assertion=assertion,
        statement=_statement(view, evidence),
        source=source,
        asset=asset or None,
        binding_sha256=_binding_digest(view, source),
        edition=_edition_of(view, assertion),
        page=_page(locator),
        printed_label=_text(locator.get("printed_label")),
        clause=_text(locator.get("clause")),
        table=_text(locator.get("table")),
        row=locator.get("row"),
        row_label=_text(locator.get("row_label")),
        column=_text(locator.get("column")),
        figure=_text(locator.get("figure")),
        bbox=_bbox(locator),
        tier=tier,
        score=score,
        matched_terms=tuple(terms),
        hops=hops,
        role=str(evidence.get("role") or "supports"),
        quote_sha256=evidence.get("quote_sha256"),
    )


# --------------------------------------------------------------------------
# Live binding and citation checking


async def revoke(
    scope: RetrievalScope,
    snapshot_id: str | None,
    row: EvidenceRow,
    view: SnapshotView | None = None,
    *,
    listed: set[str] | None = None,
) -> tuple[EvidenceRow | None, str | None]:
    """Re-read ``row``'s live binding; keep the row or name why it is gone.

    ``(row, None)`` means the citation may be emitted: the snapshot still
    lists the evidence inside the live scope, the Source binding is active,
    and the asset digest is the one the evidence was staged against.
    ``(None, reason)`` means it may not, and the reason names why without
    printing a path.

    ``view`` is the live view a citation check shares across its citations,
    and ``listed`` the evidence IDs that snapshot listed for it: the snapshot
    is read once per verification pass, not once per citation, because every
    read walks the snapshot and its records with its own connection.
    """
    if view is None or listed is None:
        view = await _view(scope, snapshot_id, records=False)
        listed = await _listed_evidence(view)
    source = row.source
    if not source or source not in set(view.scope.sources):
        return None, "the evidence's source is no longer in the live scope"
    binding = view.binding_for(source)
    if binding is None:
        return None, "the source binding is no longer active in this scope"
    if row.binding_sha256 and binding.get("asset_sha256") != row.binding_sha256:
        return None, "the source binding changed after the evidence was staged"
    if row.evidence_id not in listed:
        return None, "the evidence is no longer part of the pinned snapshot"
    return row, None


async def _listed_evidence(view: SnapshotView) -> set[str]:
    """The evidence IDs one snapshot lists for this view's scope."""
    listing = await repository.read_snapshot_items(
        view.snapshot_key, list(view.notebook_ids)
    )
    return {
        str(candidate.get("key") or candidate.get("id"))
        for candidate in listing.get("ontology_evidence", [])
    }


async def issue_citations(registry: EvidenceRegistry, text: str) -> CitationResult:
    """Keep only the citation keys in ``registry`` whose bindings are live.

    The model writes ``[evidence:<id>]``. A key that is not in this request's
    registry is a hallucination and is dropped with its brackets; a key that
    is registered but whose source was deleted, unlinked or replaced is
    dropped the same way. Both are reported, so an answer never claims an
    evidence it did not read or that no longer exists.
    """
    if not text:
        return CitationResult(text="", evidence_ids=(), rejected=())
    view: SnapshotView | None = None
    listed: set[str] = set()
    missing_scope: str | None = None
    checked: dict[str, tuple[bool, str | None]] = {}
    emitted: list[str] = []
    rejected: list[dict[str, Any]] = []
    output: list[str] = []
    position = 0
    # The pipeline emits its own record-level markers such as [source:…]; they
    # name documents rather than evidence and are kept as they are.
    for match in _CITATION.finditer(text):
        output.append(text[position : match.start()])
        position = match.end()
        # ``[evidence:ontology_evidence:…]`` is the long form of the same key.
        key = match.group(1).strip().removeprefix("evidence:")
        if key not in checked:
            row = registry.get(key)
            if row is None:
                checked[key] = (False, "not_registered")
            else:
                if view is None and missing_scope is None:
                    try:
                        view = await _view(
                            registry.scope, registry.snapshot_id, records=False
                        )
                        listed = await _listed_evidence(view)
                    except InvalidInputError as error:
                        # The notebooks no longer reach the corpus at all, so
                        # every citation it gave is stale.
                        missing_scope = str(error)
                if missing_scope is not None:
                    checked[key] = (False, "the scope no longer reaches the corpus")
                else:
                    _, reason = await revoke(
                        registry.scope,
                        registry.snapshot_id,
                        row,
                        view=view,
                        listed=listed,
                    )
                    checked[key] = (reason is None, reason)
        ok, reason = checked[key]
        if ok:
            if key not in emitted:
                emitted.append(key)
            output.append(f"[{key}]")
        else:
            rejected.append({"key": key, "reason": reason or "not_registered"})
    output.append(text[position:])
    return CitationResult(
        text="".join(output), evidence_ids=tuple(emitted), rejected=tuple(rejected)
    )


# --------------------------------------------------------------------------
# Ranking


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _word_index(text: str) -> set[str]:
    return {
        part.lower() for part in re.split(r"[^0-9A-Za-z\u00C0-\uFFFF]+", text) if part
    }


def _keyword_score(text: str, terms: Sequence[str]) -> tuple[float, tuple[str, ...]]:
    haystack = _norm(text)
    if not haystack or not terms:
        return 0.0, ()
    words = _word_index(haystack)
    matched: list[str] = []
    for term in terms:
        if term in words or (len(term) >= 3 and term in haystack):
            matched.append(term)
    if not matched:
        return 0.0, ()
    coverage = len(matched) / len(terms)
    # A passage that starts with the phrase the query states is a closer read
    # than one that merely contains its words.
    phrase = max((len(term.split()) for term in matched), default=1)
    return coverage + min(phrase, 5) / 100.0, tuple(matched)


def _designation_matches(
    designation: str, entries: Mapping[str, Mapping[str, Any]], table: str
) -> bool:
    """Whether ``designation`` names one of these held catalogue records.

    A designation is matched as written (``ISO 1402:2009``), without spaces or
    punctuation (a held record may print ``ISO 1402 (2009)``), by record key
    and by the ``urn:racn:`` IRI it is exported under.
    """
    from open_notebook.ontology.applicability import normalise_term

    wanted = normalise_term(designation)
    if len(_loose(wanted)) < 3:
        return False
    loose_wanted = _loose(wanted)
    for key, row in entries.items():
        names = {
            str(row.get(f"{table}_key") or ""),
            str(row.get("family_key") if table == "spec_family" else ""),
            str(_mapping(row.get("metadata")).get("designation") or ""),
            str(_mapping(row.get("metadata")).get("family") or ""),
            str(row.get("label") or ""),
        }
        for name in names:
            if not name:
                continue
            if normalise_term(name) == wanted or _loose(name) == loose_wanted:
                return True
        if normalise_term(key) == wanted or normalise_term(_edition_iri(key)) == wanted:
            return True
        if _loose(key.partition(":")[2]) == loose_wanted:
            return True
    return False


def _loose(value: Any) -> str:
    return re.sub(r"[^0-9a-z\u00C0-\uFFFF]+", "", str(value or "").lower())


def _edition_iri(key: str) -> str:
    identifier = str(key).partition(":")[2] or str(key)
    return f"urn:racn:ontology_edition/{identifier}"


def _clause_matches(clause: str, wanted: str) -> bool:
    clause = _norm(clause)
    wanted = _norm(wanted)
    return clause == wanted or clause.startswith(wanted + ".")


@dataclass
class _Candidate:
    row: EvidenceRow
    tier: str
    score: float
    key: int
    exact: bool = False

    def sort_key(self) -> tuple[float, float]:
        return (_TIER_BONUS.get(self.tier, 0.0), self.score)


class _Ranker:
    """Collects candidates per tier and picks the reference order."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.candidates: list[_Candidate] = []
        self._seen: dict[str, _Candidate] = {}
        self._order = 0

    def add(self, row: EvidenceRow, *, exact: bool = False) -> bool:
        """Add a candidate; an exact-tier row keeps its exit order.

        The exit targets are ordered by the request (the named clause before
        its sub-clauses, then reading order), so they keep that order. Every
        other tier keeps the row its best reason, and ties fall back to the
        order the candidates were met.
        """
        existing = self._seen.get(row.evidence_id)
        if existing is not None:
            rank = _TIER_BONUS.get(row.tier, 0.0)
            current = _TIER_BONUS.get(existing.tier, 0.0)
            if existing.exact or (current, existing.score) >= (rank, row.score):
                return False
            self.candidates.remove(existing)
        self._order += 1
        candidate = _Candidate(
            row=row, tier=row.tier, score=row.score, key=self._order, exact=exact
        )
        self.candidates.append(candidate)
        self._seen[row.evidence_id] = candidate
        return True

    def ordered(self) -> list[_Candidate]:
        return sorted(
            self.candidates,
            key=lambda item: (
                _TIER_BONUS.get(item.tier, 0.0),
                item.score,
                -item.key,
            ),
            reverse=True,
        )

    def rows(self, limit: int) -> list[EvidenceRow]:
        """The best ``limit`` rows; the larger budget stays internal to ranking."""
        return [item.row for item in self.ordered()[: max(limit, 0)]]


def _evidence_for_claim(
    view: SnapshotView, assertion_id: str, evidence_all: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The evidence records of one claim, in reading order."""
    wanted = {str(assertion_id)}
    revisions = {
        str(row.get("key") or row.get("id"))
        for row in view.table("ontology_assertion_revision")
        if str(row.get("assertion") or row.get("assertion_key")) in wanted
    }
    found = [
        row
        for row in evidence_all
        if str(repository._as_id(row.get("revision")) or row.get("revision_key"))
        in revisions
    ]
    found.sort(key=lambda row: _evidence_position(view, row))
    return found


def _all_rows(view: SnapshotView) -> list[EvidenceRow]:
    """Every evidence record of the snapshot that is inside the scope."""
    rows: list[EvidenceRow] = []
    for evidence in view.table("ontology_evidence"):
        row = _row_from(view, evidence)
        if row is not None:
            rows.append(row)
    return rows


def _evidence_position(view: SnapshotView, evidence: Mapping[str, Any]) -> tuple:
    locator = _locator(None, evidence)
    page = _page(locator) or 10**6
    clause = _norm(locator.get("clause"))
    return (page, clause, str(evidence.get("key") or evidence.get("id")))


# --------------------------------------------------------------------------
# Retrieval


def _require_scope(scope: RetrievalScope) -> None:
    if scope.vector:
        from open_notebook.ontology.config import get_ontology_settings

        settings = get_ontology_settings()
        if not settings.enabled:
            raise InvalidInputError("Ontology mode is not enabled")
        if not settings.config_valid:
            raise ConfigurationError(
                "Ontology configuration is invalid: "
                + ", ".join(settings.config_errors)
            )


async def retrieve_evidence(scope: RetrievalScope, query: str) -> EvidenceRegistry:
    """Rank the pinned snapshot's evidence for ``query`` under ``scope``.

    The query is first read for an exact designation or clause. When it names
    a designation the corpus holds, that edition (or the requirements that
    invoke it) exits first; when it names a clause, the passages printed at
    that clause exit first. Either way the exact tier dominates the keyword,
    graph and vector tiers, so a higher-scoring fuzzy hit never overtakes it.
    ``vector`` runs discovery only: it is used as an embedding search over the
    scoped passages and ranks last, and it requires a configured embedding
    model.
    """
    _require_scope(scope)
    if not isinstance(query, str) or not query.strip():
        raise InvalidInputError("retrieval query must not be empty")
    view = await _view(scope, scope.snapshot_id)
    condition = parse_condition(query)
    terms = query_terms(query) or [query.strip().lower()]
    evidence_all = view.table("ontology_evidence")
    ranker = _Ranker(scope.limit * _RANK_OVERFETCH)
    diagnostics: dict[str, Any] = {
        "query": query,
        "condition": condition.as_dict(),
        "terms": terms,
        "counts": {},
        "target": None,
        "warnings": [],
    }
    registry = EvidenceRegistry(
        scope=scope,
        corpus_id=view.corpus_id,
        snapshot_id=view.snapshot_id,
        snapshot_key=view.snapshot_key,
        notebook_ids=view.notebook_ids,
        binding_generation=view.scope.binding_generation,
        diagnostics=diagnostics,
    )

    # 1. The exact designation or clause target, which exits first.
    target_rows, target = await _exit_target(view, condition, query)
    diagnostics["target"] = target
    for row in target_rows:
        ranker.add(row, exact=True)

    # 2. Passage keyword hits.
    keyword_hits = 0
    for evidence in evidence_all:
        hit = _row_from(view, evidence)
        if hit is None:
            continue
        score, matched = _keyword_score(hit.statement or "", terms)
        if score <= 0:
            continue
        keyword_hits += 1
        ranker.add(_with(hit, score=score, matched_terms=matched))
    #    Then the requirements whose own statement the query names.
    for assertion in view.table("ontology_assertion"):
        identifier = str(assertion.get("key") or assertion.get("id"))
        label = " ".join(
            part
            for part in (
                _text(assertion.get("label")) or "",
                _text(assertion.get("object_literal")) or "",
            )
            if part
        )
        score, matched = _keyword_score(label, terms)
        if score <= 0:
            continue
        for evidence in _evidence_for_claim(view, identifier, evidence_all)[:1]:
            candidate = _row_from(view, evidence)
            if candidate is not None:
                ranker.add(
                    _with(
                        candidate,
                        score=score * _ASSERTION_WEIGHT,
                        matched_terms=matched,
                    )
                )
    diagnostics["counts"]["keyword"] = keyword_hits

    # 3. The bounded graph expansion from the matched claims.
    seeds = [
        item.row
        for item in ranker.ordered()
        if item.tier in ("keyword", "edition", "exact_clause", "graph")
    ]
    graph_rows = _expand_graph(view, seeds, evidence_all)
    diagnostics["counts"]["graph"] = len(graph_rows)
    for row in graph_rows:
        ranker.add(row)

    # 4. Optional vector discovery, always the weakest candidate.
    if scope.vector:
        vector_rows, vector_note = await _vector_rows(view, query, scope)
        diagnostics["counts"]["vector"] = len(vector_rows)
        diagnostics["warnings"].extend(vector_note)
        for row in vector_rows:
            ranker.add(row)

    rows = ranker.rows(scope.limit)
    registry.returned(rows)
    # The graph neighbours an answer may cite are registered too: their IDs
    # are real evidence this request read, and their bindings are checked
    # again when they are cited.
    registry.register(graph_rows)
    labels = {
        str(row.get("key") or row.get("id")): _text(row.get("label")) or ""
        for row in view.table("ontology_assertion")
    }
    registry.applicability = _applicability_rows(view, rows, labels)
    diagnostics["counts"]["returned"] = len(rows)
    return registry


async def _exit_target(
    view: SnapshotView,
    condition: Condition,
    query: str,
) -> tuple[list[EvidenceRow], dict[str, Any] | None]:
    """Evidence that exits first because the query names it exactly."""
    editions = {
        str(row.get("key") or row.get("id")): row
        for row in view.table("ontology_edition")
        if row.get("key") or row.get("id")
    }
    families = {
        str(row.get("key") or row.get("id")): row
        for row in view.table("ontology_spec_family")
        if row.get("key") or row.get("id")
    }
    evidence_all = view.table("ontology_evidence")
    rows: list[EvidenceRow] = []
    target: dict[str, Any] | None = None

    if condition.editions:
        held = [
            designation
            for designation in condition.editions
            if _designation_matches(designation, editions, "edition")
            or _designation_matches(designation, families, "spec_family")
        ]
        if held:
            target = {"kind": "edition", "value": held[0], "status": "held"}
            if len(held) > 1:
                # "Compare ISO 1402:2015 with ISO 1402:2019": every held
                # edition the question names contributes its requirements.
                target["editions"] = list(held)
            for designation in held:
                for row in _claim_rows_for_edition(
                    view, designation, evidence_all, "edition", editions=editions
                ):
                    if all(row.evidence_id != known.evidence_id for known in rows):
                        rows.append(row)
        else:
            target = {
                "kind": "edition",
                "value": condition.editions[0],
                "status": "missing",
            }
    elif not condition.clauses:
        bare = _bare_designation(view, query, editions)
        if bare is not None:
            target = bare
            rows = _claim_rows_for_edition(view, bare["value"], evidence_all, "edition")

    if condition.clauses and target is not None and target["status"] == "missing":
        # The edition the question names is not held. Another edition's
        # clause must not be promoted into an exact target for it.
        return [], target

    if condition.clauses:
        edition = target["value"] if target and target["kind"] == "edition" else None
        # A question naming both keeps both exits: the edition's requirements
        # first, then the passage printed at the clause.
        edition_rows = rows
        clause_rows = _clause_target(
            view, condition.clauses, evidence_all, edition=edition
        )
        rows = edition_rows + [
            row
            for row in clause_rows
            if row.evidence_id not in {known.evidence_id for known in edition_rows}
        ]
        if clause_rows:
            target = {
                "kind": "clause",
                "value": condition.clauses[0],
                "status": "held",
            }
            if edition:
                target["edition"] = edition
        elif target is None:
            target = {
                "kind": "clause",
                "value": condition.clauses[0],
                "status": "missing",
            }
    return rows, target


def _clause_target(
    view: SnapshotView,
    clauses: Sequence[str],
    evidence_all: list[dict[str, Any]],
    *,
    edition: str | None = None,
) -> list[EvidenceRow]:
    """The evidence printed at a named clause, exact before sub-clauses.

    When the question names an edition as well, only evidence whose claim
    invokes that edition is a target: the same clause number in another
    edition is a different requirement.
    """
    printed: list[tuple[str, str, dict[str, Any]]] = []
    for evidence in evidence_all:
        clause = _text(_locator(view, evidence).get("clause"))
        if clause:
            printed.append((_norm(clause), clause, evidence))
    wanted = [_norm(clause).rstrip(".") for clause in clauses]
    for exact in (True, False):
        rows = []
        for normalised, clause, evidence in printed:
            if edition is not None:
                assertion = _assertion_of(view, evidence)
                invoked = _edition_of(view, assertion)
                if _loose(invoked) != _loose(edition):
                    continue
            if exact:
                matched = [
                    target
                    for target in wanted
                    if normalised == target or normalised == f"{target}."
                ]
            else:
                matched = [
                    target for target in wanted if _clause_matches(clause, target)
                ]
            if not matched:
                continue
            row = _row_from(view, evidence, tier="exact_clause", score=1.0)
            if row is not None:
                rows.append(row)
        if rows:
            return rows
    return []


def _bare_designation(
    view: SnapshotView,
    query: str,
    editions: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """An edition the query names without a date (``what does ISO 1402 cover``)."""
    stripped = " ".join(query.split())
    if len(stripped) > 400:
        return None
    for key, row in editions.items():
        for name in _edition_names(key, row):
            if re.search(
                r"(?<![\w.:-])" + re.escape(name) + r"(?![\w.:-])",
                stripped,
                re.IGNORECASE,
            ):
                return {"kind": "edition", "value": name, "status": "held"}
    return None


def _edition_names(key: str, row: Mapping[str, Any]) -> list[str]:
    metadata = _mapping(row.get("metadata"))
    names = [row.get("edition_key"), row.get("label")]
    names.extend([metadata.get("designation"), metadata.get("family")])
    return [str(name) for name in names if name and len(str(name)) >= 3]


def _claim_rows_for_edition(
    view: SnapshotView,
    designation: str,
    evidence_all: list[dict[str, Any]],
    tier: str,
    *,
    editions: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[EvidenceRow]:
    """The evidence of every requirement that invokes ``designation``.

    A requirement invokes an edition when it names it, when its revision's
    payload names it, or when one of its references resolves to the edition
    or to its family. ``editions`` are the corpus' held edition records; a
    requirement that names a held edition by its own designation is therefore
    matched, whatever spelling the question used. All of these are things the
    corpus recorded, so the tier follows the record rather than a guess.
    """
    rows: list[EvidenceRow] = []
    seen: set[str] = set()
    wanted = _loose(designation)
    # The names a claim may use for this edition: its own printed designation,
    # its key and IRI, and the family it belongs to. A *sibling* edition's
    # names or its shared family name must not match, or one edition's
    # requirements would answer for another's. A ``urn:racn:`` IRI names its
    # record by key, whatever designation the question used.
    names: set[str] = set()
    keys: set[str] = set()
    family_names: set[str] = set()

    def belongs(edition: str | None) -> bool:
        if not edition:
            return False
        printed = _loose(edition)
        if printed in keys:
            return True
        return printed == wanted or printed.startswith(wanted) or printed in names

    named_by_iri = designation.startswith("urn:racn:") or designation.startswith(
        "ontology_edition:"
    )
    for key, edition_row in (editions or {}).items():
        candidate_names = {_loose(name) for name in _edition_names(key, edition_row)}
        if named_by_iri or wanted in candidate_names or _loose(key) == wanted:
            names.update(candidate_names)
            keys.add(_loose(key))
            family = _text(_mapping(edition_row.get("metadata")).get("family"))
            if family:
                family_names.add(_loose(family))
    names |= family_names
    if designation.startswith("urn:racn:") or designation.startswith(
        "ontology_edition:"
    ):
        # The question named the record itself: its key is the match.
        identifier = _loose(designation).removeprefix("urnracnontologyedition")
        keys |= {key for key in map(_loose, editions or {}) if identifier in key}
        keys.add(_loose(designation))
    iri_names = {_loose(_edition_iri(key)) for key in keys}
    if _loose(designation).startswith("urnracn"):
        iri_names.add(_loose(designation))
    invoked: set[str] = set()
    for assertion in view.table("ontology_assertion"):
        identifier = str(assertion.get("key") or assertion.get("id"))
        if belongs(_edition_of(view, identifier)):
            invoked.add(identifier)
    for revision in view.table("ontology_assertion_revision"):
        edition = _text(_mapping(revision.get("metadata")).get("edition"))
        if belongs(edition):
            invoked.add(str(revision.get("assertion") or revision.get("assertion_key")))
    for reference in view.table("ontology_reference"):
        # A reference stages its target as a canonical ``urn:racn:`` IRI; the
        # designation it was written as is kept on the resolution or, for an
        # earlier record, on the reference itself.
        candidates = {
            _loose(reference.get("target_iri")),
            _loose(reference.get("designation")),
            _loose(_mapping(reference.get("resolution")).get("designation")),
        }
        resolution = _mapping(reference.get("resolution"))
        if isinstance(reference.get("resolution"), str):
            # An older record stores only the resolution's status.
            resolution = {"status": reference["resolution"]}
        candidates |= {_loose(name) for name in _resolution_names(resolution)}
        candidates.discard("")
        matched = bool(candidates & ({wanted} | names | iri_names))
        if matched:
            owner = repository._as_id(reference.get("from_assertion")) or str(
                reference.get("from_assertion_key") or ""
            )
            if owner:
                invoked.add(owner)
    for identifier in sorted(invoked):
        for evidence in _evidence_for_claim(view, identifier, evidence_all)[
            :MAX_EVIDENCE_PER_CLAIM
        ]:
            row = _row_from(view, evidence, tier=tier, score=1.0)
            if row is not None and row.evidence_id not in seen:
                seen.add(row.evidence_id)
                rows.append(row)
    return rows[: MAX_EDITION_REQUIREMENTS * 2]


def _resolution_names(resolution: Mapping[str, Any]) -> list[str]:
    """The designations and keys a reference's resolution records.

    A resolution is stored either as text or as the resolution object the
    normalizer wrote; both name the edition, its designation and its key.
    """
    if isinstance(resolution, str):
        return [resolution] if resolution.strip() else []
    names: list[str] = []
    for field_name in ("edition", "edition_key", "designation", "family", "iri"):
        value = resolution.get(field_name)
        if isinstance(value, str) and value.strip():
            names.append(value)
    for held in resolution.get("held") or []:
        if isinstance(held, Mapping):
            for field_name in ("edition_key", "designation", "key"):
                value = held.get(field_name)
                if isinstance(value, str) and value.strip():
                    names.append(value)
    return names


def _stronger(row: EvidenceRow, current: EvidenceRow) -> bool:
    """Whether ``row`` ranks above ``current`` for the same evidence."""
    return (_TIER_BONUS.get(row.tier, 0.0), row.score) > (
        _TIER_BONUS.get(current.tier, 0.0),
        current.score,
    )


def _link_target(
    view: SnapshotView, link: Mapping[str, Any], visited: Collection[str] = ()
) -> str:
    """The claim a reference points at, whoever staged it.

    A reference stages its target either as a direct claim pointer
    (``to_assertion``) or, as the import pipeline does, as the canonical IRI
    of the edition or family it names. In the second case every claim of that
    record is a neighbour, found through the snapshot's own records: an
    edition's claims state the edition they were read under, a family's
    claims are its editions'.
    """
    direct = str(repository._as_id(link.get("to_assertion")) or "")
    if direct:
        return direct
    target = str(link.get("target_iri") or "")
    if not target.startswith("urn:racn:"):
        return ""
    table, _, identifier = target.removeprefix("urn:racn:").partition("/")
    key = f"{table}:{identifier}"
    wanted: set[str] = set()
    if table == "ontology_edition":
        row = view.record("ontology_edition", key)
        if row is not None:
            for name in _edition_names(key, row):
                wanted.add(_loose(name))
            family = _text(_mapping(row.get("metadata")).get("family"))
            if family:
                wanted.add(_loose(family))
        claims = {
            str(assertion.get("key") or assertion.get("id"))
            for assertion in view.table("ontology_assertion")
            if _loose(
                _edition_of(view, str(assertion.get("key") or assertion.get("id")))
            )
            in wanted
        }
    elif table == "ontology_spec_family":
        row = view.record("ontology_spec_family", key)
        for name in (_edition_names(key, row) if row is not None else []) + [key]:
            wanted.add(_loose(name))
        claims = {
            str(assertion.get("key") or assertion.get("id"))
            for assertion in view.table("ontology_assertion")
            if _loose(
                _edition_of(view, str(assertion.get("key") or assertion.get("id")))
            )
            in wanted
        }
    else:
        claims = set()
    # One deterministic neighbour per reference keeps the hop bound meaningful;
    # a claim the walk already holds is skipped, so a reference still leads
    # somewhere on the next hop.
    pending = sorted(claims - set(visited))
    return pending[0] if pending else ""


def _expand_graph(
    view: SnapshotView,
    seeds: Sequence[EvidenceRow],
    evidence_all: list[dict[str, Any]],
) -> list[EvidenceRow]:
    """Follow at most two typed references from the matched claims.

    A hop is a reference from a matched claim to another claim (a superseded
    edition, a referenced method, …), and then that claim's own evidence.
    Every hop re-checks the scope: the neighbour must be a record of this
    snapshot, its evidence is rebuilt for this request (so an evidence row
    whose Source the caller's notebooks no longer reach is not returned), and
    the number of references, claims and hops is bounded.
    """
    references = view.table("ontology_reference")
    outgoing: dict[str, list[Mapping[str, Any]]] = {}
    for reference in references:
        owner = repository._as_id(reference.get("from_assertion")) or str(
            reference.get("from_assertion_key") or ""
        )
        if owner:
            outgoing.setdefault(owner, []).append(reference)
    rows: list[EvidenceRow] = []
    visited: set[str] = set()
    frontier: list[str] = []
    for seed in seeds:
        if seed.assertion and seed.assertion not in visited:
            visited.add(seed.assertion)
            frontier.append(seed.assertion)
    for age in range(1, MAX_GRAPH_HOPS + 1):
        following: list[str] = []
        for assertion_id in frontier:
            links: list[Mapping[str, Any]] = sorted(
                outgoing.get(assertion_id, []),
                key=lambda item: (
                    str(item.get("relation") or ""),
                    str(item.get("key") or item.get("id") or ""),
                ),
            )
            taken = 0
            for link in links:
                if taken >= MAX_REFERENCES_PER_HOP:
                    break
                if str(link.get("resolution") or "") != "resolved":
                    continue
                neighbour = _link_target(view, link, visited)
                if not neighbour or neighbour in visited:
                    continue
                visited.add(neighbour)
                if view.record("ontology_assertion", neighbour) is None:
                    continue
                taken += 1
                following.append(neighbour)
                for evidence in _evidence_for_claim(view, neighbour, evidence_all)[
                    :MAX_EVIDENCE_PER_CLAIM
                ]:
                    # Its own tier: a fixed neighbour score must never
                    # outrank a passage that matched the question's words.
                    row = _row_from(
                        view,
                        evidence,
                        tier="graph",
                        score=_GRAPH_WEIGHT - age * 0.01,
                        hops=age,
                    )
                    if row is not None:
                        rows.append(row)
        frontier = following
        if not frontier:
            break
    return rows


async def _vector_rows(
    view: SnapshotView, query: str, scope: RetrievalScope
) -> tuple[list[EvidenceRow], list[str]]:
    """Optional discovery: embedding hits over the scoped evidence text.

    The model is the configured embedding model (the workflow's own when it
    has one). It is optional because keyword and graph retrieval answer
    without it: a query that selects vector discovery without a usable model
    gets a typed configuration error instead of a silent downgrade.
    """
    from open_notebook.ai.models import model_manager

    model = scope.embedding_model
    if model is None:
        model = await model_manager.get_embedding_model()
    if model is None:
        raise ConfigurationError(
            "Vector discovery needs an embedding model. Configure one in Manage "
            "and Models, or search without vector discovery."
        )
    candidates = [row for row in _all_rows(view) if (row.statement or "").strip()]
    if not candidates:
        return [], []
    try:
        # The async API, as the embedding pipeline uses it; the synchronous
        # ``embed()`` returns a list that cannot be awaited (AGENTS.md).
        vectors = await model.aembed([row.statement or "" for row in candidates])
        target = await model.aembed([query])
        scores = _cosine(vectors, target)
    except Exception as exc:
        raise ConfigurationError(
            "The embedding model selected for vector discovery is unavailable"
        ) from exc
    rows: list[EvidenceRow] = []
    order = sorted(
        range(len(candidates)), key=lambda index: scores[index], reverse=True
    )
    for index in order[: scope.limit * _RANK_OVERFETCH]:
        if scores[index] <= 0:
            continue
        rows.append(_with(candidates[index], tier="vector", score=scores[index]))
    return rows, []


def _cosine(left: Any, right: Any) -> list[float]:
    """Cosine similarity of each vector in ``left`` to ``right[0]``."""
    import numpy as np

    left_array = np.asarray(left, dtype=float)
    right_array = np.asarray(right, dtype=float).reshape(-1)
    if left_array.ndim == 1:
        left_array = left_array.reshape(1, -1)
    norms = np.linalg.norm(left_array, axis=1) * float(np.linalg.norm(right_array))
    with np.errstate(divide="ignore", invalid="ignore"):
        values = left_array @ right_array / norms
    return [float(value) if value == value else 0.0 for value in values]


def _applicability_rows(
    view: SnapshotView,
    rows: Sequence[EvidenceRow],
    labels: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Deterministic applicability data for the claims the evidence cites.

    This is computed from the snapshot, never asked of the model, and is kept
    beside the prose: one row per cited claim names its latest revision, the
    review state the snapshot records (a candidate is reported as a candidate),
    the edition it was read under, the conditions it states and the other
    requirements that state a condition on the same parameter. Nothing here
    depends on what the model wrote.
    """
    revisions: dict[str, dict[str, Any]] = {}
    for revision in view.table("ontology_assertion_revision"):
        owner = str(revision.get("assertion") or revision.get("assertion_key") or "")
        current = revisions.get(owner)
        if current is None or int(revision.get("revision") or 0) > int(
            current.get("revision") or 0
        ):
            revisions[owner] = revision
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        assertion_id = row.assertion
        if not assertion_id or assertion_id in seen:
            continue
        seen.add(assertion_id)
        assertion = view.record("ontology_assertion", assertion_id)
        if assertion is None:
            continue
        latest = revisions.get(assertion_id) or {}
        metadata = _mapping(assertion.get("metadata"))
        conditions = [
            dict(item)
            for item in metadata.get("conditions") or []
            if isinstance(item, Mapping)
        ]
        # Approval is required of the assertion *and* of the revision that
        # cites the evidence: an approved assertion with an unreviewed
        # revision is still a candidate, exactly as the applicability
        # evaluator treats it.
        states = [
            str(state)
            for state in (assertion.get("review_state"), latest.get("review_state"))
            if state
        ]
        review_state = (
            "approved"
            if states and all(state == "approved" for state in states)
            else (states[0] if states else "unreviewed")
        )
        output.append(
            {
                "assertion_id": assertion_id,
                "revision_id": str(latest.get("key") or latest.get("id") or ""),
                "label": labels.get(assertion_id),
                "review_state": review_state,
                "candidate": review_state != "approved",
                "knowledge_type": assertion.get("knowledge_type"),
                "assertion_kind": assertion.get("assertion_kind"),
                "edition": row.edition,
                "conditions": conditions,
                "overlaps": _overlapping_assertions(view, assertion_id, conditions),
            }
        )
    return output


def _overlapping_assertions(
    view: SnapshotView,
    assertion_id: str,
    conditions: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Other claims that state a condition on one of the same parameters."""
    own = condition_parameters(conditions)
    if not own:
        return []
    found: list[str] = []
    for assertion in view.table("ontology_assertion"):
        identifier = str(assertion.get("key") or assertion.get("id"))
        if identifier == assertion_id:
            continue
        other = condition_parameters(
            _mapping(assertion.get("metadata")).get("conditions") or []
        )
        if own & other:
            found.append(identifier)
    return sorted(found)


def condition_parameters(conditions: Iterable[Any]) -> set[str]:
    """The profile parameters a claim's applicability conditions name."""
    from open_notebook.ontology.applicability import parameter_of

    names: set[str] = set()
    for item in conditions:
        if not isinstance(item, Mapping):
            continue
        name = item.get("parameter") or item.get("name")
        parameter = parameter_of(name) if name else ""
        if parameter:
            names.add(parameter)
    return names


# --------------------------------------------------------------------------
# Resolving one evidence record


async def resolve_evidence(scope: RetrievalScope, evidence_id: str) -> dict[str, Any]:
    """One registered evidence record, its citation and its live binding.

    The evidence must be part of the corpus' pinned snapshot and reachable
    through the caller's notebooks; anything else is a ``404``, exactly as an
    id that names nothing. The record is re-read on every call, so a source
    deleted or replaced after the answer was given is reported instead of
    returned.
    """
    _require_scope(scope)
    parsed = str(evidence_id or "").strip()
    if parsed.split(":", 1)[0] != "ontology_evidence" or len(parsed) > 200:
        raise InvalidInputError("evidence id must be an ontology_evidence key")
    view = await _view(scope, scope.snapshot_id)
    evidence = next(
        (
            row
            for row in view.table("ontology_evidence")
            if str(row.get("key") or row.get("id")) == parsed
        ),
        None,
    )
    if evidence is None:
        raise NotFoundError(f"ontology evidence {parsed} not found in this scope")
    row = _row_from(view, evidence)
    if row is None:
        raise EvidenceUnavailable(
            "its source or asset is outside the live scope", parsed
        )
    row, reason = await revoke(scope, scope.snapshot_id, row)
    if row is None:
        raise EvidenceUnavailable(reason or "unavailable", parsed)
    binding = view.binding_for(row.source) or {}
    source = await _source_record(row.source)
    response = row.as_dict()
    response.update(
        {
            "citation": f"[{row.evidence_id}]",
            "source": {"id": row.source, "title": (source or {}).get("title")},
            "asset": {
                "id": row.asset,
                "sha256": row.binding_sha256,
                "media_type": (view.assets.get(row.asset or "") or {}).get(
                    "media_type"
                ),
                "manifest_key": _manifest_key(view, row.asset),
            },
            "binding": {
                "id": binding.get("id"),
                "binding_key": binding.get("binding_key"),
                "notebooks": list(binding.get("notebooks") or []),
                "asset_sha256": binding.get("asset_sha256"),
            },
            "snapshot_id": view.snapshot_id,
            "snapshot_key": view.snapshot_key,
            "locator": row.locator(),
            "live": True,
        }
    )
    return response


def _manifest_key(view: SnapshotView, asset: str | None) -> str | None:
    if not asset:
        return None
    value = _mapping((view.assets.get(asset) or {}).get("metadata")).get("manifest_key")
    return str(value) if value else None


async def _source_record(source_id: str) -> dict[str, Any] | None:
    from open_notebook.database.repository import repo_query

    rows = await repo_query(
        "SELECT title FROM ONLY type::thing($table, $ident);",
        {"table": "source", "ident": repository._ident(source_id)},
    )
    return rows if isinstance(rows, dict) else None


async def asset_for_evidence(
    scope: RetrievalScope, evidence_id: str
) -> tuple[str, dict[str, Any]]:
    """The original file behind one evidence record, if the corpus may serve it.

    The file is read from the read-only import root the operator configured, at
    the manifest key the import recorded — never from a path in the request.
    It is served only while the evidence's binding is live and the file's
    digest is still the one the evidence was staged against, so a replaced
    file is refused instead of served next to an old citation.
    """
    import hashlib

    from open_notebook.ontology import manifest as manifest_module
    from open_notebook.ontology.config import get_ontology_settings

    settings = get_ontology_settings()
    if settings.import_root is None:
        raise NotFoundError(
            "the original file is not available: no import root is configured"
        )
    resolved = await resolve_evidence(scope, evidence_id)
    asset = resolved.get("asset") or {}
    manifest_key = asset.get("manifest_key")
    expected = asset.get("sha256")
    if not manifest_key or not expected:
        raise NotFoundError(
            "the original file is not available: the import recorded no asset"
        )
    path = manifest_module.resolve_manifest_key(settings.import_root, manifest_key)
    if not path.is_file():
        raise NotFoundError("the original file is no longer in the import root")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise EvidenceUnavailable(
            "the file changed since the evidence was read", evidence_id
        )
    return str(path), {
        "evidence_id": evidence_id,
        "snapshot_key": resolved.get("snapshot_key"),
        "sha256": expected,
        "media_type": asset.get("media_type") or "application/octet-stream",
        "filename": path.name,
    }


# --------------------------------------------------------------------------
# Recorded runs


def run_record(
    registry: EvidenceRegistry,
    *,
    run_id: str,
    snapshot_id: str,
    evidence_ids: Sequence[str],
    exit_target: Mapping[str, Any] | None = None,
    citation_issues: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The stored row for one ontology retrieval run."""
    provenance = {
        "retrieval": [
            row.as_dict()
            | {"tier": row.tier, "score": round(row.score, 6), "hops": row.hops}
            for row in registry.rows
        ],
        "applicability": registry.applicability,
    }
    return {
        "run_id": make_key("ontology_retrieval_run", registry.corpus_id, run_id),
        "corpus": registry.corpus_id,
        "corpus_key": registry.corpus_id,
        "snapshot": snapshot_id,
        "snapshot_key": snapshot_id,
        "scope": list(registry.notebook_ids),
        "notebook_keys": list(registry.notebook_ids),
        "query": str((registry.diagnostics or {}).get("query") or "")[:2000],
        "mode": registry.scope.mode,
        "binding_generation": registry.binding_generation,
        "evidence_ids": list(evidence_ids),
        "exit_target": dict(exit_target) if exit_target else None,
        "retrieval_sha256": sha256_text(canonical_json(provenance)),
        "citation_issues": sorted({str(item.get("key")) for item in citation_issues}),
    }


async def record_run(row: Mapping[str, Any]) -> None:
    """Persist one run; the record is what both Ask routes report back."""
    from open_notebook.database.repository import repo_query

    await repo_query(
        "UPSERT type::thing($table, $ident) SET key = $run_id, run_id = $run_id, "
        "corpus = type::thing('ontology_corpus', $corpus_key), corpus_key = $corpus_key, "
        "snapshot = type::thing('ontology_snapshot', $snapshot_key), "
        "snapshot_key = $snapshot_key, scope = $scope, notebook_keys = $notebook_keys, "
        "query = $query, mode = $mode, binding_generation = $binding_generation, "
        "evidence_ids = $evidence_ids, exit_target = $exit_target, "
        "retrieval_sha256 = $retrieval_sha256, citation_issues = $citation_issues;",
        {
            "table": "ontology_retrieval_run",
            "ident": repository._ident(str(row["run_id"])),
            "run_id": row["run_id"],
            "corpus_key": row["corpus_key"],
            "snapshot_key": row["snapshot_key"],
            "scope": [repository._bind_id(item) for item in row["scope"]],
            "notebook_keys": list(row["notebook_keys"]),
            "query": row["query"],
            "mode": row["mode"],
            "binding_generation": int(row["binding_generation"]),
            "evidence_ids": list(row["evidence_ids"]),
            "exit_target": row.get("exit_target"),
            "retrieval_sha256": row["retrieval_sha256"],
            "citation_issues": list(row.get("citation_issues") or []),
        },
    )


async def read_run(run_id: str, context: Mapping[str, Any]) -> dict[str, Any] | None:
    """Read one recorded run, returning it only for the caller's own scope.

    A run names the corpus, the notebook scope and the snapshot it was
    recorded for. Another scope asking for the same id gets the same answer as
    an unknown id, so the record cannot be used to learn what a notebook the
    caller cannot read was asked.
    """
    from open_notebook.database.repository import repo_query

    run_id = str(run_id or "").strip()
    if run_id.split(":", 1)[0] != "ontology_retrieval_run":
        return None
    rows = await repo_query(
        "SELECT * FROM ONLY type::thing($table, $ident);",
        {"table": "ontology_retrieval_run", "ident": repository._ident(run_id)},
    )
    row = rows if isinstance(rows, dict) else None
    if row is None or not _run_matches(row, context):
        return None
    snapshot_id = str(row.get("snapshot_key") or "")
    evidence_ids = [str(item) for item in row.get("evidence_ids") or []]
    return {
        "run_id": run_id,
        "retrieval_mode": str(row.get("mode") or ""),
        "corpus": str(row.get("corpus_key") or ""),
        "snapshot_id": snapshot_id,
        "snapshot_key": snapshot_id,
        "scope": {
            "notebooks": [str(item) for item in row.get("notebook_keys") or []],
            "binding_generation": int(row.get("binding_generation") or 0),
        },
        "evidence_ids": evidence_ids,
        "evidence": [{"evidence_id": item} for item in evidence_ids],
        "exit_target": row.get("exit_target"),
        "citation_issues": list(row.get("citation_issues") or []),
    }


def _run_matches(row: Mapping[str, Any], context: Mapping[str, Any]) -> bool:
    corpus = str(context.get("corpus") or "").strip()
    notebooks = context.get("notebook_ids") or []
    if not corpus or not notebooks:
        return False
    if not set(map(str, notebooks)) <= {
        str(item) for item in row.get("notebook_keys") or []
    }:
        return False
    recorded = str(row.get("corpus_key") or "")
    wanted = corpus if ":" in corpus else f"ontology_corpus:{corpus}"
    return recorded == wanted
