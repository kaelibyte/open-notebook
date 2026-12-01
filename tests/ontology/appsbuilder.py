"""Applicability fixtures: reviewed requirements, their evidence, their editions.

The module is named ``appsbuilder`` rather than ``applicability`` on purpose:
the project's virtualenv holds a third-party ``tests`` package on
``sys.path``, which extends this one as a namespace package, and a fixture
module named after the production module it exercises was loaded from that
package instead. The helper module's name says nothing production imports.

The applicability tests are about the four outcomes and the reasons behind
them, so the fixtures below build the records a requirement is read from
exactly as the claim normalizer stages them (issue #20's payload shape), with
the conditions, values and test methods each case needs. A test states one
requirement per case and reads the one matrix row back.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from open_notebook.ontology.models import StagedItem, make_key, sha256_text

CORPUS = "ontology_corpus:applicabilitytests"

#: The printed limits the cases are about, and what the claim parser read of
#: each: its number, its unit, its dimension and the factor into the
#: dimension's base unit (``kPa`` for pressure, ``°C`` for temperature).
_LIMITS: dict[str, tuple[float, str, str, float]] = {
    "150 °C": (150.0, "°C", "temperature", 1.0),
    "120 °C": (120.0, "°C", "temperature", 1.0),
    "2 bar": (2.0, "bar", "pressure", 100.0),
    "16 mm": (16.0, "mm", "length", 1.0),
    "170 °C": (170.0, "°C", "temperature", 1.0),
    # 302 °F is 150 °C: one bound written in another unit.
    "302 °F": (302.0, "°F", "temperature", 0.0),
}
_BASE_UNIT = {"temperature": "°C", "pressure": "kPa", "length": "mm"}

#: The hose the synthetic drawing describes.
SUBJECT = "urn:racn:part/coolant-hose-4711"

#: The property most cases are about.
PREDICATE = "urn:racn:relates:max_temperature"


def comparator(kind: str = "max", raw: str = "shall not exceed") -> dict[str, Any]:
    return {"kind": kind, "raw": raw, "known": kind != "unclear"}


def condition(
    parameter: str,
    operator: str,
    stated: Mapping[str, Any] | str,
    *,
    raw: str | None = None,
    resolved: bool = True,
    field: str | None = None,
) -> dict[str, Any]:
    """One applicability condition, as the claim payload carries it."""
    entry: dict[str, Any] = {
        "parameter": parameter,
        "operator": operator,
        "value": stated,
        "raw": raw,
        "resolved": resolved,
    }
    if field:
        entry["field"] = field
    return entry


def dn_condition(size: str = "16") -> dict[str, Any]:
    """``Only for DN16`` from a table footnote (issue #20's parser output)."""
    return {
        "parameter": "nominal_size",
        "operator": "eq",
        "value": {
            "kind": "number",
            "raw": f"DN{size}",
            "number": float(size),
            "unit": "DN",
            "dimension": None,
            "normalized": None,
            "normalized_unit": None,
            "comparable": False,
            "note": "nominal size, not a unit",
        },
        "raw": f"DN{size}",
        "resolved": True,
    }


def test_method(
    method: str | None, conditions: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    return {
        "method": method,
        "conditions": [dict(item) for item in conditions],
        "footnote": None,
    }


def _copy(stated: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A fresh copy of a stated value, so a record never shares one."""
    if not stated:
        return None
    return {str(key): item for key, item in stated.items()}


def _limit(stated: str) -> dict[str, Any]:
    """The value a printed limit states, as the claim parser records it."""
    text = " ".join(stated.split())
    number, unit, dimension, factor = _LIMITS[text]
    normalized = number * factor
    if text == "302 °F":
        normalized = (number - 32.0) * 5.0 / 9.0
    return {
        "kind": "number",
        "raw": text,
        "number": number,
        "unit": unit,
        "dimension": dimension,
        "normalized": round(normalized, 6),
        "normalized_unit": _BASE_UNIT[dimension],
        "comparable": True,
        "note": None,
        "tolerance": None,
    }


def typed(
    stated: str, *, kind: str = "text", number: float | None = None
) -> dict[str, Any]:
    """A claim value that is not a limit: a term, a missing value, an unknown."""
    return {
        "kind": kind,
        "raw": stated,
        "number": number,
        "unit": None,
        "dimension": None,
        "normalized": None,
        "normalized_unit": None,
        "comparable": False,
        "note": None,
        "tolerance": None,
    }


def _printed_condition(entry: Mapping[str, Any]) -> dict[str, Any]:
    """One test condition the statement prints (``at 120 °C for 1000 h``).

    The claim parser records these in ``conditions`` with the value it read,
    and in the test block with the preposition that introduced each one.
    """
    stated = entry.get("value") or {}
    number = stated.get("number")
    return {
        "parameter": str(entry.get("kind") or "at"),
        "operator": "eq",
        "value": {
            "kind": "number",
            "raw": str(stated.get("raw") or ""),
            "number": number,
            "unit": None,
            "dimension": None,
            "normalized": number,
            "normalized_unit": None,
            "comparable": False,
            "note": None,
            "tolerance": None,
        },
        "raw": str(stated.get("raw") or ""),
        "resolved": True,
    }


def requirement(
    *,
    corpus: str,
    name: str,
    statement: str,
    predicate: str = PREDICATE,
    subject: str = SUBJECT,
    review_state: str = "approved",
    value: Mapping[str, Any] | None = None,
    stated: str | None = None,
    comparators: Mapping[str, Any] | None = None,
    conditions: Sequence[Mapping[str, Any]] = (),
    applies_to: Sequence[Mapping[str, Any]] = (),
    precedence: Sequence[Mapping[str, Any]] = (),
    test: Mapping[str, Any] | None = None,
    edition: str | None = None,
    position: Mapping[str, Any] | None = None,
    conditions_complete: bool | None = None,
    source: str,
    locator: Mapping[str, Any] | None = None,
    revision_review_state: str | None = None,
    kind: str = "requirement",
    knowledge_type: str = "requirement",
    revision: int = 1,
) -> dict[str, Any]:
    """One requirement's assertion, revision and evidence, keyed and linked.

    Returns ``{"assertion": …, "revision": …, "evidence": …}`` where the
    records name each other exactly as a staged snapshot does, so a test can
    stage them without a second pass.
    """
    assertion_key = make_key("ontology_assertion", corpus, name, statement)
    stated_position = dict(position or {"page": 12, "clause": "4.2"})
    if stated is not None:
        value = _limit(stated)
    method = dict(test) if test else test_method(None)
    printed = [
        _printed_condition(entry)
        for entry in method.get("conditions") or ()
        if isinstance(entry, Mapping)
    ]
    payload: dict[str, Any] = {
        "value": _copy(value),
        "comparator": dict(comparators or comparator()),
        "unit": value.get("unit") if value else None,
        "test": method,
        "conditions": [*printed, *(dict(item) for item in conditions)],
        "conditions_complete": True
        if conditions_complete is None
        else conditions_complete,
        "fields": [],
        "position": stated_position,
        "edition": edition,
        "kind": kind,
        "candidate": True,
        "notes": [],
    }
    if applies_to:
        payload["applies_to"] = [dict(item) for item in applies_to]
    if precedence:
        payload["precedence"] = [dict(item) for item in precedence]
    content = sha256_text(statement)
    revision_key = make_key(
        "ontology_assertion_revision", corpus, assertion_key, revision, content
    )
    evidence_key = make_key(
        "ontology_evidence", corpus, revision_key, source, stated_position
    )
    return {
        "assertion": {
            "corpus": corpus,
            "assertion_key": assertion_key,
            "subject": subject,
            "predicate": predicate,
            "object_literal": statement,
            "knowledge_type": knowledge_type,
            "label": statement[:200],
            "assertion_kind": "requirement" if kind == "requirement" else kind,
            "review_state": review_state,
            "metadata": payload,
        },
        "revision": {
            "corpus": corpus,
            "revision_key": revision_key,
            "assertion": assertion_key,
            "assertion_key": assertion_key,
            "revision": revision,
            "content_sha256": content,
            "statement": statement,
            "review_state": revision_review_state or review_state,
            "review_state_source": "normalized",
            "metadata": payload,
        },
        "evidence": {
            "corpus": corpus,
            "evidence_key": evidence_key,
            "revision": revision_key,
            "revision_key": revision_key,
            "source": source,
            "locator": dict(locator or stated_position),
            "quote_sha256": sha256_text(statement),
            "role": "supports",
        },
    }


def edition_item(
    *,
    corpus: str,
    designation: str,
    family: str,
    date: str = "2019",
    state: str | None = None,
) -> StagedItem:
    """A held edition record (issue #20's catalogue shape)."""
    key = make_key("ontology_edition", corpus, family, designation, date)
    return StagedItem(
        "ontology_edition",
        {
            "corpus": corpus,
            "edition_key": key,
            "label": designation,
            "publication_date": date,
            "metadata": {
                "family": family,
                "designation": designation,
                "date": date,
                "state": state,
                "language": "en",
            },
        },
    )


def reference(
    *,
    from_assertion: str,
    target_iri: str,
    relation: str = "normative",
    resolution: str = "resolved",
    locator: Mapping[str, Any] | None = None,
) -> StagedItem:
    key = make_key(
        "ontology_reference", from_assertion, target_iri, relation, locator or {}
    )
    return StagedItem(
        "ontology_reference",
        {
            "reference_key": key,
            "from_assertion": from_assertion,
            "target_iri": target_iri,
            "relation": relation,
            "resolution": resolution,
            "locator": dict(locator or {"page": 12, "clause": "4.2"}),
        },
    )


def gap(kind: str, statement: str, *, assertion: str | None = None) -> StagedItem:
    key = make_key("ontology_gap", CORPUS, kind, statement, assertion or "")
    record: dict[str, Any] = {
        "corpus": CORPUS,
        "gap_key": key,
        "kind": kind,
        "statement": statement,
        "status": "open",
    }
    if assertion:
        record["assertion"] = assertion
    return StagedItem("ontology_gap", record)
