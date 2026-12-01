"""Which two requirement assertions disagree, and on what basis (issue #22).

Two requirements conflict only when they are about the same thing: the same
property, the same scope and the same test conditions. Anything else is two
different requirements, and reporting them as a conflict would send a reviewer
looking for a disagreement that is really a difference in context. So
assertions are compared only when

* their **property** is the same (the claim's ``predicate``, with the reviewed
  vocabulary of the revision's metadata mapping written labels onto it),
* their **scope** is the same: the same subject record, or a subject the
  caller declares equivalent, and the same applicability conditions, every one
  comparable; and
* their **test conditions** are the same: the same method edition, and the
  same conditions, each converting into the same dimension.

When all three hold, the two statements are checked against each other:

**contradiction**
    Both state the same property, scope and test conditions, and no value
    satisfies both: ``at most 40 °C`` next to ``shall withstand 150 °C`` for
    the same hose at the same conditions; two different values a requirement
    fixes; two disjoint accepted ranges; two different materials for one part.
**equivalent**
    They state the same thing, in different words or units (``150 °C`` and
    ``302 °F``).
**different**
    They are about different subjects, properties or test conditions.
**incomparable**
    Nothing here says they agree or disagree: an unread value, a unit with no
    dimension, a value that states no comparator, a missing test condition, or
    a scope that names a different edition or a different value for one of its
    conditions. The reason says which.

A conflict is **open**, and what is reported is what the sources print. It is
never resolved by this module, and by no preference: two statements can be
resolved only by a reviewed authority, which this module does not read, so a
caller that holds one passes it in as ``resolution`` and the comparison reports
which revision that authority names. Without one, ``resolved`` stays false and
the row says so.

A candidate assertion can conflict: saying that two candidates disagree is
useful to the reviewer who has to settle them. The row records both review
states, so a reader knows whether a conflicting revision could govern.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology.applicability import (
    CONDITION_PARAMETERS,
    RequirementCondition,
    Typed,
    _condition,
    conditions_from_claim,
    normalise_kind,
    normalise_term,
    parameter_of,
    profile_typed,
    range_bounds,
    typed_number,
)

#: The comparison outcomes, in the order a conflict list sorts them.
CONTRADICTION = "contradiction"
EQUIVALENT = "equivalent"
DIFFERENT = "different"
INCOMPARABLE = "incomparable"
OUTCOMES: tuple[str, ...] = (CONTRADICTION, EQUIVALENT, DIFFERENT, INCOMPARABLE)
OUTCOME_ORDER: dict[str, int] = {name: index for index, name in enumerate(OUTCOMES)}

#: The format of a comparison's ``details`` row.
COMPARISON_FORMAT = "racn-assertion-comparison/1"

#: Operators that state a bound on a value, as a test condition or a scope.
_BOUND_OPERATORS = frozenset({"max", "min", "eq", "range", "in", "target"})


@dataclass(frozen=True)
class AssertionSide:
    """One assertion as the comparison reads it: its records and its payload."""

    assertion: Mapping[str, Any]
    revision: Mapping[str, Any] | None = None

    @property
    def key(self) -> str | None:
        value = self.assertion.get("key") or self.assertion.get("assertion_key")
        return str(value) if value else None

    @property
    def revision_key(self) -> str | None:
        value = self.revision or {}
        found = value.get("key") or value.get("revision_key")
        return str(found) if found else None

    @property
    def review_state(self) -> str:
        if self.revision is None:
            return str(self.assertion.get("review_state") or "unreviewed")
        return str(self.revision.get("review_state") or "unreviewed")

    @property
    def payload(self) -> dict[str, Any]:
        """The claim payload: the revision's, or the assertion's.

        It is computed on every read rather than in ``__post_init__`` so a
        record mutated after it was constructed (a fixture setting a field) is
        read as it stands.
        """
        for source in (self.revision or {}, self.assertion):
            metadata = source.get("metadata")
            if isinstance(metadata, Mapping) and metadata:
                return dict(metadata)
            if isinstance(metadata, str) and metadata:
                import json

                try:
                    decoded = json.loads(metadata)
                except ValueError:
                    continue
                if isinstance(decoded, Mapping):
                    return dict(decoded)
        return {}

    @property
    def property_name(self) -> str:
        predicate = self.assertion.get("predicate")
        return normalise_term(
            re.sub(r"^(?:urn:[^:]+:|[a-z][a-z0-9+.\-]*:)", "", str(predicate or ""))
        )

    @property
    def subject(self) -> str:
        return str(self.assertion.get("subject") or "")


def _side(source: Any) -> AssertionSide:
    if isinstance(source, AssertionSide):
        return source
    if isinstance(source, Mapping) and "assertion" in source:
        assertion = source["assertion"]
        revision = source.get("revision")
        if not isinstance(assertion, Mapping):
            raise InvalidInputError("an assertion side's 'assertion' must be an object")
        if revision is not None and not isinstance(revision, Mapping):
            raise InvalidInputError("an assertion side's 'revision' must be an object")
        return AssertionSide(assertion=assertion, revision=revision)
    if isinstance(source, Mapping):
        return AssertionSide(assertion=source)
    raise InvalidInputError("each assertion side must be an assertion record")


# --------------------------------------------------------------------------
# Values


@dataclass(frozen=True)
class StatedValue:
    """What one assertion states for its property, and how it reads it."""

    operator: str
    typed: Typed | None
    terms: tuple[str, ...]
    raw: str | None
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "operator": self.operator,
            "value": self.typed.as_dict() if self.typed else None,
            "terms": list(self.terms),
            "raw": self.raw,
            "reason": self.reason,
        }


_OPERATOR_FROM_CLAIM = {
    "max": "max",
    "min": "min",
    "eq": "eq",
    "range": "range",
    "target": "target",
}


def stated_value(
    side: AssertionSide, vocabulary: Mapping[str, Mapping[str, str]] | None = None
) -> StatedValue:
    """The value a side states for its property, typed and with its comparator.

    ``vocabulary`` maps a written predicate onto a reviewed property name and
    its unit (``{"torque": {"unit": "N·m"}}``), used when the claim's payload
    states no unit of its own: a legacy row that says ``18`` under a column
    nobody recorded the unit of is not a value this module will compare.
    """
    payload = side.payload
    value = payload.get("value")
    raw: str | None = None
    if isinstance(value, Mapping):
        raw = str(value.get("raw") or "") or None
        kind = value.get("kind")
        if kind in ("dash", "tbd", "not_applicable"):
            return StatedValue("none", None, (), raw, reason="no_value_stated")
        if kind == "unknown":
            return StatedValue("unknown", None, (), raw, reason="value_unknown")
        if kind == "text" or kind in (None, "number") and value.get("number") is None:
            terms = _terms_of(str(value.get("raw") or ""))
            return StatedValue(
                "eq", None, terms, raw, reason=None if terms else "no_value_stated"
            )
        typed = profile_typed(value)
        if typed is None:
            return StatedValue("none", None, (), raw, reason="no_value_stated")
    else:
        statement = (side.revision or {}).get("statement") or side.assertion.get(
            "object_literal"
        )
        raw = " ".join(str(statement or "").split()) or None
        typed = typed_number(str(statement or "")) if raw else None
        if typed is None:
            terms = _terms_of(str(payload.get("value") or ""))
            return StatedValue(
                "eq", None, terms, raw, reason=None if terms else "no_value_stated"
            )
    comparator = payload.get("comparator")
    known_operator = (
        str(comparator.get("kind") or "")
        if isinstance(comparator, Mapping) and comparator.get("known")
        else ""
    )
    operator = _OPERATOR_FROM_CLAIM.get(known_operator, "")
    if not operator:
        return StatedValue(
            "unclear",
            typed,
            (),
            raw,
            reason="comparator_not_stated",
        )
    if vocabulary:
        entry = _vocabulary_entry(vocabulary, side.property_name)
        if typed.unit is None and entry and entry.get("unit"):
            reread = typed_number(f"{typed.raw} {entry['unit']}")
            if reread is not None:
                typed = reread
    return StatedValue(operator, typed, (), raw)


def _vocabulary_entry(
    vocabulary: Mapping[str, Mapping[str, str]], predicate: str
) -> Mapping[str, str] | None:
    for name, entry in vocabulary.items():
        if normalise_term(name) == predicate and isinstance(entry, Mapping):
            return entry
    return None


def _terms_of(text: str) -> tuple[str, ...]:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return ()
    absence = normalise_kind(cleaned)
    if absence is not None:
        return ()
    return (normalise_term(cleaned),)


def _interval(stated: StatedValue) -> tuple[float | None, float | None, Typed] | None:
    """A stated value's interval: ``(low, high, value)``, open ends as ``None``.

    The interval is in the value's base unit when it has a dimension, and as
    written when it has none, so two values are only compared when they are
    offered in one space.
    """
    typed = stated.typed
    if typed is None or typed.number is None:
        return None
    value = typed.normalized if typed.dimension else typed.number
    if value is None:
        return None
    operator = stated.operator
    if operator == "max":
        return None, value, typed
    if operator == "min":
        return value, None, typed
    if operator in ("eq", "target"):
        # "100 ± 10" is the interval 90 to 110, not the point 100: a tolerance
        # the source states is part of what the requirement accepts.
        tolerance = _tolerance_of(stated)
        if tolerance:
            return value - tolerance, value + tolerance, typed
        return value, value, typed
    if operator == "range":
        bounds = range_bounds(typed)
        if bounds is None:
            return None
        low = bounds[0].normalized if bounds[0].dimension else bounds[0].number
        high = bounds[1].normalized if bounds[1].dimension else bounds[1].number
        if low is None or high is None:
            return None
        return low, high, typed
    return None


def _empty(low: float | None, high: float | None) -> bool:
    if low is None or high is None:
        return False
    return low > high + 1e-9 * max(1.0, abs(low), abs(high))


def _overlap(
    left: tuple[float | None, float | None, Typed],
    right: tuple[float | None, float | None, Typed],
) -> bool:
    low = max(
        [value for value in (left[0], right[0]) if value is not None],
        default=None,
    )
    high = min(
        [value for value in (left[1], right[1]) if value is not None],
        default=None,
    )
    return not _empty(low, high)


def _same(
    left: tuple[float | None, float | None, Typed], right: tuple[float, float, Typed]
) -> bool:
    if left[0] is None or left[1] is None:
        return False
    return abs(left[0] - right[0]) <= 1e-9 * max(1.0, abs(right[0])) and abs(
        left[1] - right[1]
    ) <= 1e-9 * max(1.0, abs(right[1]))


def _dimension_kind(condition: RequirementCondition) -> str:
    """Which dimension a condition constrains (``nominal_size``, ``outer_diameter``)."""
    typed = condition.value
    if typed.field:
        return normalise_term(typed.field)
    if typed.raw:
        named = typed.raw.strip()
        if not re.search(r"\d", named):
            return normalise_term(named)
    return "dimension"


def _tolerance_of(stated: StatedValue) -> float | None:
    """The stated half-width of a value (``100 ± 10``), in its base unit."""
    typed = stated.typed
    if typed is None or not typed.tolerance:
        return None
    if typed.dimension is None or not typed.number:
        return abs(typed.tolerance)
    # A tolerance is read in the same base unit as the value it qualifies.
    ratio = (typed.normalized or 0.0) / typed.number
    return abs(typed.tolerance * ratio)


def _units_compare(left: Typed, right: Typed) -> bool:
    if left.dimension is not None or right.dimension is not None:
        return (
            left.dimension is not None
            and left.dimension == right.dimension
            and left.normalized is not None
            and right.normalized is not None
        )
    from open_notebook.ontology.claims import normalise_unit

    return normalise_unit(left.unit) == normalise_unit(right.unit)


# --------------------------------------------------------------------------
# Conditions


def _conditions(side: AssertionSide) -> list[RequirementCondition]:
    return conditions_from_claim(side.payload)


def _scope_conditions(side: AssertionSide) -> list[RequirementCondition]:
    """The conditions a requirement states for its scope.

    A claim's printed conditions qualify its value, so they are test
    conditions and are compared as such. The scope of a requirement is
    therefore what a reviewer stated in ``applies_to``, plus any printed
    condition the evaluation could not read (an unclassified parameter, an
    unreadable phrase), which may be the restriction that decides it.
    """
    stated = conditions_from_claim(side.payload)
    unread = [
        item
        for item in conditions_from_claim(side.payload)
        if item.parameter not in CONDITION_PARAMETERS
    ]
    return [
        *stated,
        *(
            RequirementCondition(
                parameter=item.parameter,
                operator=item.operator,
                value=item.value,
            )
            for item in unread
        ),
    ]


def _test_conditions(side: AssertionSide) -> list[RequirementCondition]:
    """The conditions a side's value holds under (``at 120 °C``, ``for 1000 h``).

    They are the claim payload's own ``conditions`` — what the claim parser
    read for the value (issue #20) — because those are what say a limit was
    measured at one temperature and not another. A payload with none, and no
    test method either, states no test condition; one with a method but no
    condition is a different comparison, and both are reported as they are.
    """
    found: list[RequirementCondition] = []
    stated = side.payload.get("conditions")
    if isinstance(stated, list):
        for entry in stated:
            if isinstance(entry, Mapping):
                found.append(
                    _condition(entry, origin="claim", aliases=frozenset(), locator=None)
                )
    test = side.payload.get("test")
    nested = test.get("conditions") if isinstance(test, Mapping) else None
    statements = list(side.payload.get("test_conditions") or [])
    if isinstance(nested, list):
        # ``claim_payload()`` files the settings the value was read under
        # (``at 120 °C``) here, beside the method they were read to.
        statements.extend(nested)
    for entry in statements:
        if not isinstance(entry, Mapping):
            continue
        parameter = parameter_of(entry.get("parameter") or entry.get("kind"))
        found.append(
            RequirementCondition(
                parameter=parameter or "test_condition",
                operator="eq",
                value=_test_value(entry.get("value")),
            )
        )
    return found


def _test_value(value: Any) -> Typed:
    if isinstance(value, Mapping):
        typed = profile_typed(value)
        if typed is not None:
            return typed
        return Typed(kind="unknown", raw=str(value.get("raw") or ""))
    typed = typed_number(str(value or ""))
    if typed is not None:
        return typed
    return Typed(kind="unknown", raw=str(value or ""))


def _method(side: AssertionSide) -> str | None:
    test = side.payload.get("test")
    if not isinstance(test, Mapping):
        return None
    method = test.get("method")
    return " ".join(str(method).split()) if isinstance(method, str) and method else None


def _method_edition(side: AssertionSide) -> str | None:
    test = side.payload.get("test")
    if not isinstance(test, Mapping):
        return None
    for name in ("edition", "method_edition"):
        value = test.get(name)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return None


def _edition(side: AssertionSide) -> str | None:
    value = side.payload.get("edition")
    return (
        " ".join(str(value).split())
        if isinstance(value, str) and value.strip()
        else None
    )


def _condition_value_matches(
    left: RequirementCondition, right: RequirementCondition
) -> bool | None:
    """Whether two conditions on one parameter are the same restriction.

    It is ``None`` when the two were not compared (units or terms this
    evaluation cannot relate), and otherwise whether they state one scope.
    Numeric restrictions are compared symmetrically: both must accept the very
    same values, so ``at most 40 °C`` and ``at most 50 °C`` are different
    scopes whichever order they are given in.
    """
    if left.value.kind != "number" or right.value.kind != "number":
        if left.value.kind in ("unknown", "unresolved", "raw") or right.value.kind in (
            "unknown",
            "unresolved",
            "raw",
        ):
            # Two requirements that both do not state a test setting say
            # nothing comparable: "unknown" twice is not one shared value.
            return None
        return normalise_term(left.value.raw) == normalise_term(right.value.raw)
    if not _units_compare(left.value, right.value):
        return None
    if _bound_kind(left.operator) != _bound_kind(right.operator):
        return False
    left_interval = _stated_interval(left)
    right_interval = _stated_interval(right)
    if left_interval is None or right_interval is None:
        return normalise_term(left.value.raw) == normalise_term(right.value.raw)
    return _same_restriction(left_interval, right_interval)


#: The side of the value a condition accepts: a maximum, a minimum or a fixed
#: value. Two conditions on one parameter are the same restriction only when
#: they accept it from the same side and with the same limits.
def _bound_kind(operator: str) -> str:
    if operator == "max":
        return "max"
    if operator == "min":
        return "min"
    if operator in ("eq", "target"):
        return "fixed"
    return operator


def _stated_interval(
    condition: RequirementCondition,
) -> tuple[float | None, float | None] | None:
    """The interval a numeric condition accepts, in its dimension's unit.

    A bound accepts every value on one side of it and a fixed value accepts
    only itself; two bounds are equal only when they accept the same values
    from the same side, which is what the operator check beside this one says.
    """
    typed = condition.value
    if typed.number is None:
        return None
    if typed.dimension is None and typed.unit is None:
        return None
    value = typed.normalized if typed.dimension else typed.number
    if value is None:
        return None
    if condition.operator == "max":
        return None, value
    if condition.operator == "min":
        return value, None
    if condition.operator in ("eq", "target"):
        return value, value
    return None


def _same_restriction(
    left: tuple[float | None, float | None],
    right: tuple[float | None, float | None],
) -> bool:
    """Two condition intervals accept the same values."""
    for first, second in zip(left, right):
        if first is None and second is None:
            continue
        if first is None or second is None:
            return False
        if abs(first - second) > 1e-6 * max(1.0, abs(first), abs(second)):
            return False
    return True


def _conditions_compatible(
    left: Sequence[RequirementCondition],
    right: Sequence[RequirementCondition],
) -> tuple[bool, str | None]:
    """Whether two sides' conditions can be the same scope."""
    for condition in left:
        for other in right:
            if condition.parameter != other.parameter:
                continue
            if (
                condition.field_name
                and other.field_name
                and condition.field_name != other.field_name
            ):
                continue
            matched = _condition_value_matches(condition, other)
            if matched is None:
                return (
                    False,
                    f"the {condition.parameter} condition is stated in units or "
                    "terms this comparison cannot relate",
                )
            if not matched:
                return (
                    False,
                    f"the {condition.parameter} conditions differ "
                    f"({condition.value.raw!r} and {other.value.raw!r})",
                )

    def same(subject: RequirementCondition, other: RequirementCondition) -> bool:
        if subject.parameter != other.parameter:
            return False
        if subject.parameter != "dimension":
            return True
        # ``outer_diameter = 20 mm`` and ``inner_diameter = 20 mm`` are not one
        # condition, whichever order the two requirements are given in.
        return _dimension_kind(subject) == _dimension_kind(other)

    for condition in left:
        if not any(same(condition, other) for other in right):
            return (
                False,
                f"only one side states the {condition.parameter} condition, "
                "so one requirement is scoped more narrowly than the other",
            )
    for other in right:
        if not any(same(other, condition) for condition in left):
            return (
                False,
                f"only one side states the {other.parameter} condition, "
                "so one requirement is scoped more narrowly than the other",
            )
    return True, None


def _test_conditions_compatible(
    left: AssertionSide, right: AssertionSide
) -> tuple[bool, str | None]:
    left_conditions = _test_conditions(left)
    right_conditions = _test_conditions(right)
    if bool(left_conditions) != bool(right_conditions):
        return (
            False,
            "only one side states the test conditions its value holds under",
        )
    for condition in [*left_conditions, *right_conditions]:
        matches = [
            other
            for other in (
                right_conditions if condition in left_conditions else left_conditions
            )
            if other.parameter == condition.parameter
        ]
        if not matches:
            return (
                False,
                f"only one side states the {condition.parameter} test condition",
            )
        for other in matches:
            matched = _condition_value_matches(condition, other)
            if matched is None:
                return (
                    False,
                    f"the {condition.parameter} test conditions are in "
                    "incommensurable units",
                )
            if not matched:
                return (
                    False,
                    f"the test conditions differ ({condition.value.raw!r} and "
                    f"{other.value.raw!r})",
                )
    return True, None


# --------------------------------------------------------------------------
# Comparison


@dataclass
class Comparison:
    """Two assertions compared, with every step of the reasoning."""

    outcome: str
    property: str
    reason: str
    detail: str
    left: Mapping[str, Any]
    right: Mapping[str, Any]
    conflicts: bool
    resolved: bool = False
    resolved_by: str | None = None
    checks: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": COMPARISON_FORMAT,
            "outcome": self.outcome,
            "property": self.property,
            "reason": self.reason,
            "detail": self.detail,
            "conflicts": self.conflicts,
            "resolved": self.resolved,
            "resolved_by": self.resolved_by,
            "left": dict(self.left),
            "right": dict(self.right),
            "checks": [dict(item) for item in self.checks],
        }


def _side_view(side: AssertionSide) -> dict[str, Any]:
    value = stated_value(side)
    return {
        "assertion": side.key,
        "revision": side.revision_key,
        "subject": side.subject,
        "predicate": side.assertion.get("predicate"),
        "property": side.property_name,
        "review_state": side.review_state,
        "statement": (side.revision or {}).get("statement")
        or side.assertion.get("object_literal"),
        "edition": _edition(side),
        "stated": value.as_dict(),
        "scope": [item.as_dict() for item in _scope_conditions(side)],
        "test_method": _method(side),
        "test_edition": _method_edition(side),
        "test_conditions": [item.as_dict() for item in _test_conditions(side)],
    }


def compare_assertions(
    left: Any,
    right: Any,
    *,
    vocabulary: Mapping[str, Mapping[str, str]] | None = None,
    subject_equivalents: Sequence[Sequence[str]] | None = None,
    resolution: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare two requirement assertions, and say whether they disagree.

    ``left`` and ``right`` are assertion records or ``{"assertion": …,
    "revision": …}`` objects. ``vocabulary`` maps a written predicate onto its
    reviewed name and unit. ``subject_equivalents`` lists classes of subjects
    a reviewer declared the same part (``[["urn:racn:part/hose-4711",
    "urn:racn:part/hose-4712"]]``); without one, two different subjects are
    different requirements. ``resolution`` is a reviewed authority's decision
    (``{"revision": "ontology_assertion_revision:…", "actor": …, "rationale":
    …}``); a conflict it names a side of is reported as resolved by it, and
    every other conflict is left open.
    """
    first = _side(left)
    second = _side(right)
    checks: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": passed, "detail": detail})

    # 1. Property.
    same_property = _same_property(
        first.property_name, second.property_name, vocabulary
    )
    record(
        "property",
        same_property[0],
        same_property[1],
    )

    # 2. Scope: subject, editions, applicability conditions.
    same_subject = _same_subject(first.subject, second.subject, subject_equivalents)
    record("subject", same_subject[0], same_subject[1])
    editions = _same_edition(_edition(first), _edition(second))
    record("edition", editions[0], editions[1])
    scope = _conditions_compatible(_scope_conditions(first), _scope_conditions(second))
    record("scope", scope[0], scope[1] or "the applicability conditions are the same")

    # 3. Test conditions and method edition.
    method = _same_method(first, second)
    record("test_method", method[0], method[1])
    tests = _test_conditions_compatible(first, second)
    record("test_conditions", tests[0], tests[1] or "the test conditions are the same")

    left_value = stated_value(first, vocabulary)
    right_value = stated_value(second, vocabulary)
    comparable, comparable_reason = _values_comparable(left_value, right_value)
    record("values", comparable, comparable_reason or "the two values compare")

    result = _result(
        same_property=same_property[0],
        same_subject=same_subject[0],
        same_edition=editions[0],
        scope_compatible=scope[0],
        method_same=method[0],
        tests_compatible=tests[0],
        comparable=comparable,
        reasons=[
            same_property[1],
            same_subject[1],
            editions[1],
            scope[1],
            method[1],
            tests[1],
            comparable_reason,
        ],
        left=left_value,
        right=right_value,
    )
    conflicts = result[0] == CONTRADICTION
    resolved, resolved_by = _resolution(conflicts, resolution, first, second, LEFT_SIDE)
    return Comparison(
        outcome=result[0],
        property=(
            first.property_name
            if first.property_name == second.property_name
            else f"{first.property_name} vs {second.property_name}"
        ),
        reason=result[1],
        detail=result[2],
        left=_side_view(first),
        right=_side_view(second),
        conflicts=conflicts,
        resolved=resolved,
        resolved_by=resolved_by,
        checks=checks,
    ).as_dict()


#: The side a resolution names.
LEFT_SIDE = "left"


def _same_property(
    left: str, right: str, vocabulary: Mapping[str, Mapping[str, str]] | None
) -> tuple[bool, str]:
    if left and right and left == right:
        return True, f"both state the property {left!r}"
    if vocabulary:
        canonical = {
            normalise_term(name): normalise_term(entry.get("property") or name)
            for name, entry in vocabulary.items()
            if isinstance(entry, Mapping)
        }
        left_name = canonical.get(left, left)
        right_name = canonical.get(right, right)
        if left_name and left_name == right_name:
            return True, f"the reviewed vocabulary maps both onto {left_name!r}"
    if not left or not right:
        return False, "one assertion states no property"
    return False, f"the assertions state different properties ({left!r} and {right!r})"


def _same_subject(
    left: str, right: str, equivalents: Sequence[Sequence[str]] | None
) -> tuple[bool, str]:
    if not left or not right:
        return False, "one assertion states no subject"
    if left == right:
        return True, f"both are about {left}"
    for group in equivalents or ():
        members = {str(item) for item in group}
        if left in members and right in members:
            return True, "a reviewed decision declares the two subjects the same part"
    return False, f"the assertions are about different subjects ({left} and {right})"


def _same_edition(left: str | None, right: str | None) -> tuple[bool, str]:
    if left is None and right is None:
        return True, "neither was read from a dated edition"
    if left is None or right is None:
        return (
            False,
            "only one assertion was read from a dated edition, so the two texts "
            "may govern in different editions",
        )
    if normalise_term(left) == normalise_term(right):
        return True, f"both were read from {left}"
    return (
        False,
        f"the assertions were read from different editions ({left} and {right})",
    )


def _same_method(left: AssertionSide, right: AssertionSide) -> tuple[bool, str]:
    left_method = _method(left)
    right_method = _method(right)
    if left_method is None and right_method is None:
        return True, "neither states a test method"
    if left_method is None or right_method is None:
        return False, "only one assertion states the test method"
    if normalise_term(left_method) != normalise_term(right_method):
        return (
            False,
            f"the assertions name different test methods ({left_method!r} and {right_method!r})",
        )
    left_edition = _method_edition(left)
    right_edition = _method_edition(right)
    if normalise_term(left_edition) != normalise_term(right_edition):
        return (
            False,
            "the assertions cite the test method in different editions "
            f"({left_edition!r} and {right_edition!r})",
        )
    return True, f"both state {left_method}"


def _values_comparable(
    left: StatedValue, right: StatedValue
) -> tuple[bool, str | None]:
    if left.reason in ("no_value_stated", "value_unknown"):
        return False, f"the left assertion's value cannot be read ({left.reason})"
    if right.reason in ("no_value_stated", "value_unknown"):
        return False, f"the right assertion's value cannot be read ({right.reason})"
    if (
        left.reason == "comparator_not_stated"
        or right.reason == "comparator_not_stated"
    ):
        return (
            False,
            "at least one value states no comparator, so which side is the bound "
            "is unknown",
        )
    if left.typed is None or right.typed is None:
        return (True, None)
    if not _units_compare(left.typed, right.typed):
        return (
            False,
            f"the values are in incommensurable units ({left.typed.raw!r} and "
            f"{right.typed.raw!r})",
        )
    return True, None


def _result(
    *,
    same_property: bool,
    same_subject: bool,
    same_edition: bool,
    scope_compatible: bool,
    method_same: bool,
    tests_compatible: bool,
    comparable: bool,
    reasons: Sequence[str | None],
    left: StatedValue,
    right: StatedValue,
) -> tuple[str, str, str]:
    """The outcome and its reason, from the checks the comparison made."""
    if not same_property:
        return DIFFERENT, "different_property", str(reasons[0])
    if not same_subject:
        return DIFFERENT, "different_subject", str(reasons[1])
    if not same_edition:
        return DIFFERENT, "different_edition", str(reasons[2])
    if not scope_compatible:
        return DIFFERENT, "different_scope", str(reasons[3])
    if not method_same:
        return INCOMPARABLE, "incomparable_test_method", str(reasons[4])
    if not tests_compatible:
        return INCOMPARABLE, "incomparable_test_conditions", str(reasons[5])
    if not comparable:
        return INCOMPARABLE, "incomparable_values", str(reasons[6])
    if left.terms or right.terms:
        return _terms_result(left, right)
    if left.operator == "unclear" or right.operator == "unclear":
        return (
            INCOMPARABLE,
            "comparator_not_stated",
            "at least one value states no comparator",
        )
    return _interval_result(left, right)


def _terms_result(left: StatedValue, right: StatedValue) -> tuple[str, str, str]:
    left_terms = set(left.terms)
    right_terms = set(right.terms)
    if left_terms and left_terms == right_terms:
        return EQUIVALENT, "same_value", "both state the same term"
    return (
        CONTRADICTION,
        "contradictory_terms",
        f"the same property is stated as {_first(left_terms, left.raw)!r} and "
        f"{_first(right_terms, right.raw)!r}",
    )


def _first(terms: set[str], raw: str | None) -> str:
    """One stated term: a term when the claim stated one, else its wording."""
    return sorted(terms)[0] if terms else str(raw or "")


def _interval_result(left: StatedValue, right: StatedValue) -> tuple[str, str, str]:
    """Whether two values of one bound kind agree or contradict.

    A requirement states a bound the part must meet, and the two statements
    hold for one value between them:

    * a maximum and a minimum bound the range between them: ``at most 150 °C``
      next to ``at least 120 °C`` is 120–150 °C, one range and not a conflict,
      while ``at most 150 °C`` next to ``at least 170 °C`` leaves no value and
      contradicts;
    * two bounds of one direction are the same statement when their limits are
      equal (``at most 150 °C`` and ``at most 302 °F``), and a wider bound
      contains the narrower one, so the two agree.
    """
    left_interval = _interval(left)
    right_interval = _interval(right)
    if left_interval is None or right_interval is None:
        return INCOMPARABLE, "incomparable_values", "a stated value could not be read"
    low = max(
        [value for value in (left_interval[0], right_interval[0]) if value is not None],
        default=None,
    )
    high = min(
        [value for value in (left_interval[1], right_interval[1]) if value is not None],
        default=None,
    )
    if _empty(low, high):
        return (
            CONTRADICTION,
            "no_common_value",
            f"no value satisfies both bounds ({left.raw!r} and {right.raw!r})",
        )
    if left.operator == right.operator and _same_bounds(left_interval, right_interval):
        # One bound, written in each's own unit (``at most 150 °C`` and ``at
        # most 302 °F``): the same statement, not two bounds that meet.
        return EQUIVALENT, "same_value", "both state the same value and bound"
    return (
        EQUIVALENT,
        "compatible_bounds",
        f"some value satisfies both bounds ({left.raw!r} and {right.raw!r})",
    )


def _same_bounds(
    left: tuple[float | None, float | None, Typed],
    right: tuple[float | None, float | None, Typed],
) -> bool:
    """True when two intervals are one bound with the same limits."""
    for first, second in ((left[0], right[0]), (left[1], right[1])):
        if first is None and second is None:
            continue
        if first is None or second is None:
            return False
        if abs(first - second) > 1e-6 * max(1.0, abs(first), abs(second)):
            return False
    return True


def _resolution(
    conflicts: bool,
    resolution: Mapping[str, Any] | None,
    left: AssertionSide,
    right: AssertionSide,
    side: str,
) -> tuple[bool, str | None]:
    """Whether a reviewed authority settles this conflict, and which one."""
    del side
    if not conflicts or not resolution:
        return False, None
    for name in ("revision", "revision_id", "kept_revision", "resolved_by"):
        value = resolution.get(name)
        if not isinstance(value, str) or not value:
            continue
        for candidate in (left, right):
            revision = candidate.revision or {}
            key = str(revision.get("key") or revision.get("revision_key") or "")
            if value == key and key:
                return True, value
    return False, None


__all__ = (
    "COMPARISON_FORMAT",
    "CONTRADICTION",
    "DIFFERENT",
    "EQUIVALENT",
    "INCOMPARABLE",
    "OUTCOMES",
    "AssertionSide",
    "StatedValue",
    "compare_assertions",
    "stated_value",
)
