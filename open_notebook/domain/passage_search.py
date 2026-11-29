import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from surrealdb import RecordID

from open_notebook.database import repository
from open_notebook.database.repository import ensure_record_id, repo_query

_MAX_TERMS = 12
_TERM_CANDIDATES = 80
_MATCHES_PER_SOURCE = 5
_RRF_CONSTANT = 60
_STOP_WORDS = frozenset(
    "a about after all an and are as at be can could do does for from have how i "
    "if in is it may of on or please say should that the their this to us was "
    "were what when where which who will with would".split()
)
_TOKEN = re.compile(r"[^\W_]+(?:[-.][^\W_]+)*")
_CLAUSE = re.compile(r"(?<![\w.])[1-9]\d{0,2}(?:\.\d{1,3}){1,5}(?!\w|\.[.\d])")
_CLAUSE_CUE = re.compile(r"\b(?:section|clause|paragraph|article|item|row)\s+$", re.I)
_REVISION = re.compile(r"\brev(?:ision)?[.\s_-]*(\d+)\b", re.I)
_TITLE_NUMBER = re.compile(r"^(?:([a-z]{2,8})[ ._-]*)?(\d{4,8})\b", re.I)
_CONTENTS_LEADER = re.compile(r"(?:\.{3,}|…{2,})")

_TERM_SELECT = """
(
    SELECT id, search::score(1) AS score
    FROM source_embedding
    WHERE content @1@ $term_{index} AND ($sources = NONE OR source IN $sources)
    ORDER BY score DESC, id
    LIMIT $per_term
)
"""
_EXACT_QUERY = """
SELECT id, source, source.title AS title, order, content
FROM source_embedding
WHERE ($sources = NONE OR source IN $sources)
  AND string::matches(content, $pattern)
"""


@dataclass(frozen=True)
class PassageHit:
    source_id: str
    title: str
    order: int
    content: str
    score: float
    heading_priority: int


def _search_terms(keyword: str) -> list[str]:
    terms = dict.fromkeys(_TOKEN.findall(keyword.casefold()))
    return [term for term in terms if term not in _STOP_WORDS][:_MAX_TERMS]


def _clause_references(keyword: str) -> list[str]:
    references = dict.fromkeys(
        match.group()
        for match in _CLAUSE.finditer(keyword)
        if match.group().count(".") > 1 or _CLAUSE_CUE.search(keyword[: match.start()])
    )
    return list(references)[:4]


def _named_sources(
    keyword: str, sources: list[dict[str, Any]]
) -> list[RecordID] | None:
    """Resolve an explicit title or standard number before intersecting scope."""
    requested_revision = _REVISION.search(keyword)
    query_words = " " + " ".join(re.findall(r"\w+", keyword.casefold())) + " "
    named = []
    for source in sources:
        title = source.get("title") or ""
        filename = re.sub(r"\.(?:pdf|docx?|md|txt)$", "", title, flags=re.I)
        title_words = re.findall(r"\w+", filename.casefold())
        if len(title_words) >= 2 and f" {' '.join(title_words)} " in query_words:
            named.append(source)
            continue
        label = _TITLE_NUMBER.match(title)
        if label is None:
            continue
        prefix, number = label.groups()
        reference = re.escape(number)
        if prefix:
            reference = re.escape(prefix) + r"[ ._-]*" + reference
        if re.search(rf"(?<!\w){reference}(?!\w)", keyword, re.IGNORECASE):
            named.append(source)
    if not named:
        return None
    if requested_revision:
        revision = int(requested_revision.group(1))
        named = [
            source
            for source in named
            if (match := _REVISION.search(source["title"]))
            and int(match.group(1)) == revision
        ]
    return [ensure_record_id(source["id"]) for source in named]


async def _exact_passages(
    keyword: str, clauses: list[str], source_ids: list[RecordID] | None, connection: Any
) -> dict[str, tuple[dict[str, Any], int]]:
    if not clauses:
        return {}
    titles = await repo_query("SELECT id, title FROM source", connection=connection)
    named = _named_sources(keyword, titles)
    if named is not None and source_ids is not None:
        named = [source_id for source_id in named if source_id in source_ids]
    if named == []:
        return {}
    clause_numbers = "|".join(re.escape(clause) for clause in clauses)
    heading = (
        rf"^([ \t|]*)(?:#{{1,6}}[ \t]+)?(?:{clause_numbers})"
        r"([.)]?)[ \t|]+([^ \t|\r\n][^\r\n]*)"
    )
    rows = await repo_query(
        _EXACT_QUERY,
        {
            "sources": source_ids if named is None else named,
            "pattern": "(?m)" + heading,
        },
        connection=connection,
    )
    pattern = re.compile(heading, re.MULTILINE)
    table_query = bool(re.search(r"\b(?:table|row)\b", keyword, re.I))
    hits = {}
    for row in rows:
        priorities = []
        for match in pattern.finditer(row["content"]):
            if _CONTENTS_LEADER.search(match.group(3)):
                continue
            table_row = "|" in match.group(1) and "|" in match.group(3)
            if not table_row:
                table_row = not match.group(2) and "|" in match.group(0)
            priorities.append(1 + int(table_row == table_query))
        if priorities:
            hits[row["id"]] = (row, max(priorities))
    return hits


async def find_passages(
    keyword: str, limit: int, notebook_ids: list[RecordID] | None
) -> list[PassageHit]:
    terms = _search_terms(keyword)
    if not terms:
        return []
    async with repository.db_connection() as connection:
        return await _find_passages(keyword, limit, notebook_ids, terms, connection)


async def _find_passages(
    keyword: str,
    limit: int,
    notebook_ids: list[RecordID] | None,
    terms: list[str],
    connection: Any,
) -> list[PassageHit]:
    source_ids = None
    if notebook_ids is not None:
        references = await repo_query(
            "SELECT in AS source_id FROM reference WHERE out IN $notebooks",
            {"notebooks": notebook_ids},
            connection=connection,
        )
        if not references:
            return []
        source_ids = [ensure_record_id(ref["source_id"]) for ref in references]

    scores: dict[str, float] = defaultdict(float)
    selects = ", ".join(_TERM_SELECT.format(index=i) for i in range(len(terms)))
    bindings = {f"term_{i}": term for i, term in enumerate(terms)}
    for row in await repo_query(
        f"RETURN array::flatten([{selects}]);",
        {**bindings, "sources": source_ids, "per_term": _TERM_CANDIDATES},
        connection=connection,
    ):
        scores[row["id"]] += row.get("score") or 0.0
    exact = await _exact_passages(
        keyword, _clause_references(keyword), source_ids, connection
    )

    # Scores and index ordering identify candidates before loading passage text.
    ordered_ids = sorted(scores, key=lambda key: (-scores[key], key))
    candidates = [
        ensure_record_id(key)
        for key in ordered_ids[: max(limit * _MATCHES_PER_SOURCE, 80)]
        if key not in exact
    ]
    passages = [
        PassageHit(
            row["source"],
            row.get("title") or "",
            row["order"],
            row["content"],
            scores[key],
            priority,
        )
        for key, (row, priority) in exact.items()
    ]
    if candidates:
        passages.extend(
            PassageHit(
                row["source"],
                row.get("title") or "",
                row["order"],
                row["content"],
                scores[row["id"]],
                0,
            )
            for row in await repo_query(
                "SELECT id, source, source.title AS title, order, content FROM $passages",
                {"passages": candidates},
                connection=connection,
            )
        )
    return sorted(
        passages,
        key=lambda hit: (-hit.heading_priority, -hit.score, hit.source_id, hit.order),
    )


def merge_text_results(
    legacy: list[dict[str, Any]], passages: list[PassageHit], limit: int
) -> list[dict[str, Any]]:
    if not passages:
        return legacy
    by_id = {row["id"]: dict(row) for row in legacy}
    scores = {
        row["id"]: 1 / (_RRF_CONSTANT + rank) for rank, row in enumerate(legacy, 1)
    }
    grouped: dict[str, list[str]] = {}
    exact_priority: dict[str, int] = {}
    for hit in passages:
        matches = grouped.setdefault(hit.source_id, [])
        if len(matches) < _MATCHES_PER_SOURCE and hit.content not in matches:
            matches.append(hit.content)
        exact_priority.setdefault(hit.source_id, hit.heading_priority)
        by_id.setdefault(
            hit.source_id,
            {"id": hit.source_id, "parent_id": hit.source_id, "title": hit.title},
        )
    for rank, (source_id, matches) in enumerate(grouped.items(), 1):
        by_id[source_id]["matches"] = matches
        scores[source_id] = scores.get(source_id, 0.0) + 1 / (_RRF_CONSTANT + rank)

    ordered = sorted(
        by_id,
        key=lambda source_id: (
            -exact_priority.get(source_id, 0),
            -scores[source_id],
            source_id,
        ),
    )
    return [
        {**by_id[result_id], "relevance": 1 / rank}
        for rank, result_id in enumerate(ordered[:limit], 1)
    ]
