"""Which reviewed requirements govern a part, and why (issue #22).

An applicability matrix answers one question per requirement: does this
reviewed requirement apply to *this* drawing, revision, application, part,
material, fluid, pressure, temperature, dimensions and set of invoked
editions? Every row says what was decided and what the decision rests on: its
reasons, the evidence that was read, the test method the requirement names
with its conditions and acceptance criteria, and the exact source locators.

Four outcomes, and nothing else:

**Applies**
    Every condition the requirement prints was checked against the profile and
    holds, the profile records every parameter the requirement is read against
    and every edition it depends on governs, and every cited evidence record
    resolves in the caller's live scope.
**Excluded**
    Some condition was checked and shown false. A verified false condition is
    a decision, not an absence of information.
**Conditional**
    A condition whose trigger is a known contingency the profile reports as
    pending: the pressure or temperature range the part must cover which is
    not settled yet. The row names that trigger: what it is, why it is
    pending, and what each resolution would make of the requirement.
**Undetermined**
    The evaluation could not reach a decision: a printed condition it cannot
    read, a profile that leaves a parameter the requirement constrains (or is
    read against) unrecorded, a governing edition that is missing, uninvoked
    or ambiguous, a requirement that is not reviewed, a precedence nobody
    recorded, or evidence that is missing or unreadable.

Only a candidate never governs. The review state is checked first, and a
candidate assertion or revision produces ``Undetermined`` with the reason
``candidate_assertion`` or ``candidate_revision``, whatever else holds: an
approval later changes the row, and until a reviewer records one the requirement
is not an obligation.

Conditions are typed, never guessed. A requirement's conditions come from its
claim payload (the applicability conditions read in issue #20) and from the
``applies_to`` conditions or ``precedence`` a reviewer stated in the
revision's metadata. The profile states a value for every parameter it knows.
A value the profile reports as ``unknown`` is unknown, a value the requirement
printed as ``unknown`` is unknown, and neither is ever a satisfied condition.
A numeric comparison is made only when both sides are in one dimension:
``120 °F`` against ``40 °C`` compares, a DN size against a hose length does
not, and the row says ``not_comparable`` instead of guessing.

The profile, the requirement's reasons and the resulting matrix are all
returned, so a reviewer can reproduce every decision by hand.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology.claims import normalise_unit, parse_value
from open_notebook.ontology.models import canonical_json, sha256_text

#: The four outcomes, in the order a matrix lists them.
APPLIES = "Applies"
CONDITIONAL = "Conditional"
EXCLUDED = "Excluded"
UNDETERMINED = "Undetermined"
OUTCOMES: tuple[str, ...] = (APPLIES, CONDITIONAL, EXCLUDED, UNDETERMINED)
OUTCOME_ORDER: dict[str, int] = {name: index for index, name in enumerate(OUTCOMES)}

#: An explicit "not recorded": the profile states the parameter without a value.
UNKNOWN = "unknown"
#: An explicit "nobody can tell": no profile value, or the word "undetermined".
UNDETERMINED_VALUE = "undetermined"
#: A requirement condition the parser or a reviewer could not read.
UNRESOLVED = "unresolved"

#: The content format of a matrix's ``details`` row and of a profile digest.
MATRIX_FORMAT = "racn-applicability-matrix/1"
PROFILE_FORMAT = "racn-applicability-profile/1"

#: Review states of an assertion or a revision that may govern a row.
GOVERNING_REVIEW_STATES: frozenset[str] = frozenset({"approved"})

#: The words an explicit absence is written with, as the state each states.
ABSENCE_STATES: dict[str, str] = {
    "unknown": UNKNOWN,
    "not recorded": UNKNOWN,
    "unrecorded": UNKNOWN,
    "undetermined": UNDETERMINED_VALUE,
    "unresolved": UNDETERMINED_VALUE,
    "tbd": UNDETERMINED_VALUE,
    "n/a": UNDETERMINED_VALUE,
    "not known": UNDETERMINED_VALUE,
}

MAX_ENGINEERING_NOTE = 2000
MAX_CONDITIONS = 100
MAX_PROFILE_TEXT = 200

#: The profile parameters. ``drawing`` and ``revision`` identify the part
#: under review; ``edition`` is the set of invoked editions; the rest are the
#: part's own parameters, which a requirement's condition may be about.
PROFILE_PARAMETERS: tuple[str, ...] = (
    "drawing",
    "revision",
    "application",
    "customer",
    "platform",
    "part",
    "component",
    "construction",
    "material",
    "service_fluid",
    "pressure",
    "temperature",
    "dimension",
    "edition",
)

#: Parameters a requirement's condition may be about.
CONDITION_PARAMETERS: tuple[str, ...] = (
    "application",
    "customer",
    "platform",
    "part",
    "component",
    "construction",
    "material",
    "service_fluid",
    "pressure",
    "temperature",
    "dimension",
)

#: Parameters a requirement constrains by printing a limit, which the profile
#: must state for the requirement to be checked at all.
LIMIT_PARAMETERS: frozenset[str] = frozenset({"pressure", "temperature"})

#: Parameters whose value may be the part's operating range.
RANGE_PARAMETERS: frozenset[str] = frozenset({"pressure", "temperature"})

#: The field that states the dimension a dimension condition is about. A
#: dimension condition without a field is compared only when the profile
#: states exactly one dimension, so a thread size is never checked against a
#: hose length.
DIMENSION_FIELD = "nominal_size"

_NAMESPACE = re.compile(r"^urn:[A-Za-z0-9][A-Za-z0-9_.\-]*:")
_SLUG = re.compile(r"[^a-z0-9]+")
_DN = re.compile(r"^dn\s*(?P<size>[0-9]{1,3})$", re.I)
_BRACKETED = re.compile(r"[\[\(]")
#: The operators whose comparison depends on which value of a range the
#: requirement bounds: an equality with a provisional value, or a ``min``.
_BOUND_OPERATORS = frozenset({"min", "eq", "target", "range"})
_INLINE_DN = re.compile(r"\bDN\s*(?P<size>[0-9]{1,3})\b", re.I)
#: The absence a claim payload's value kind states.
_ABSENCE_KINDS: dict[str, str] = {
    "unknown": UNKNOWN,
    "tbd": UNRESOLVED,
    "not_applicable": UNRESOLVED,
    "dash": UNRESOLVED,
}

#: The prepositions a printed test condition opens with (``at 120 °C``).
_TEST_CONDITION_PARAMETERS = frozenset(
    {"at", "for", "under", "during", "within", "after", "with", "in", "of", "rate"}
)

#: A word that starts like a number this module reads (``150 °C``, ``DN16``).
_NUMERIC_LIKE = re.compile(r"^[-+\u2212]?[0-9]|^dn\s*[0-9]", re.I)
#: The units a nominal size is written in (``DN16`` is a size, not a length).
_SIZE_UNITS = frozenset({"DN"})

_RANGE_SPLIT = re.compile(r"\s*(?:\.\.|~|–|—|\bto\b)\s*", re.I)


# --------------------------------------------------------------------------
# Typed values


@dataclass(frozen=True)
class Typed:
    """One side of a condition: a number with its unit, or a controlled term.

    ``kind`` is ``number``, ``term``, ``unknown`` or ``unresolved``. ``term``
    carries the comparison form in ``term`` (a vocabulary term, lowercased;
    ``DN16`` as written). A number in a dimension carries its value in the
    dimension's base unit in ``normalized``.
    """

    kind: str
    raw: str
    number: float | None = None
    unit: str | None = None
    dimension: str | None = None
    normalized: float | None = None
    normalized_unit: str | None = None
    term: str | None = None
    note: str | None = None
    #: The dimension field a profile states this value under.
    field: str | None = None
    #: The half-width a stated tolerance gives a value (``100 ± 10 N·m``).
    tolerance: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "raw": self.raw,
            "number": self.number,
            "unit": self.unit,
            "dimension": self.dimension,
            "normalized": self.normalized,
            "normalized_unit": self.normalized_unit,
            "term": self.term,
            "note": self.note,
            "field": self.field,
        }


def _absence(text: str) -> Typed | None:
    state = ABSENCE_STATES.get(" ".join(text.strip().lower().split()))
    if state is None:
        return None
    return Typed(kind=state, raw=" ".join(text.split()))


def typed_number(text: str) -> Typed | None:
    """A written number as a typed value, or ``None`` when it is not one.

    A nominal size (``DN16``) is read as the number its text states in ``DN``,
    so two DN sizes compare with each other and never with a length. Every
    other number goes through :func:`parse_value`, which converts only inside
    one dimension and leaves an unknown unit marked ``note``.
    """
    stripped = " ".join(str(text or "").split())
    if not stripped:
        return None
    dn = _DN.match(stripped)
    if dn:
        return Typed(
            kind="number",
            raw=stripped,
            number=float(dn.group("size")),
            unit="DN",
        )
    parsed = parse_value(stripped)
    if parsed is None or parsed.kind != "number":
        return None
    return Typed(
        kind="number",
        raw=stripped,
        number=parsed.number,
        unit=parsed.unit,
        dimension=parsed.dimension,
        normalized=parsed.normalized,
        normalized_unit=parsed.normalized_unit,
        note=parsed.note,
    )


def normalise_kind(value: Any) -> str | None:
    """``unknown`` or ``undetermined`` for the words an explicit absence uses."""
    if not isinstance(value, str):
        return None
    return ABSENCE_STATES.get(" ".join(value.strip().lower().split()))


def normalise_term(value: Any) -> str:
    """A label's or identifier's comparison form.

    Lowercased, with runs of whitespace collapsed to one space. A vocabulary
    IRI (``urn:racn:ontology_edition/abc``) is reduced to its last segment; a
    record key (``ontology_edition:abc``) and a printed designation
    (``ISO 1402:2019``) are kept whole, because a record's key is its id and a
    designation's ``:`` is part of its name. ``EPDM (peroxide cured)`` and
    ``epdm`` stay different terms: a label that adds a qualifier says more
    than the vocabulary term, so it is not flattened into it.
    """
    if value is None:
        return ""
    text = " ".join(str(value).strip().lower().split())
    namespace = _NAMESPACE.match(text)
    rest = text[namespace.end() :] if namespace else ""
    if namespace and "/" in rest:
        text = text.rsplit("/", 1)[1]
    return text


def parameter_of(name: Any, *, aliases: frozenset[str] = frozenset()) -> str:
    """The profile parameter a condition's printed name refers to.

    The claim parser's own parameter names are mapped (``nominal_size`` is a
    dimension, ``fluid`` the service fluid); ``aliases`` adds a caller's
    vocabulary, so a corpus that writes ``客户`` can say so. Any other name is
    its own slug and is reported unresolved unless the profile states it.
    """
    text = normalise_term(name).strip(":")
    if not text:
        return ""
    if text in _PARAMETER_ALIASES:
        return _PARAMETER_ALIASES[text]
    if text in aliases:
        return text
    return _SLUG.sub("_", text).strip("_")


_PARAMETER_ALIASES: dict[str, str] = {
    "fluid": "service_fluid",
    "service fluid": "service_fluid",
    "medium": "service_fluid",
    "service": "service_fluid",
    "size": "dimension",
    "nominal size": "dimension",
    "nominal_size": "dimension",
    "hose": "part",
    "part number": "part",
    "part_no": "part",
    "part no": "part",
    "model": "part",
    "product": "part",
    "vehicle": "application",
    "climate": "application",
    "environment": "application",
    "ambient temperature": "temperature",
    "ambient_temperature": "temperature",
    "operating temperature": "temperature",
    "max temperature": "temperature",
    "operating pressure": "pressure",
    "working pressure": "pressure",
    "burst pressure": "pressure",
    "length": "dimension",
    "diameter": "dimension",
    "od": "dimension",
    "outer diameter": "dimension",
    "dn": "dimension",
    "type": "construction",
    "grade": "material",
}


# --------------------------------------------------------------------------
# Requirement conditions


@dataclass(frozen=True)
class RequirementCondition:
    """One condition a requirement prints, or a reviewer stated on it."""

    parameter: str
    operator: str
    value: Typed
    field_name: str | None = None
    raw: str | None = None
    source: str = "claim"
    locator: Mapping[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "parameter": self.parameter,
            "field": self.field_name,
            "operator": self.operator,
            "value": self.value.as_dict(),
            "raw": self.raw,
            "source": self.source,
            "locator": dict(self.locator or {}),
        }


#: The operators a condition may state. ``unclear`` is what a condition the
#: parser could not read carries; ``exists`` asks only that the profile records
#: the parameter; ``unknown`` records a condition nobody can decide.
_OPERATORS: frozenset[str] = frozenset(
    {
        "max",
        "min",
        "eq",
        "in",
        "range",
        "exists",
        "unknown",
        "unclear",
        "target",
    }
)


def _condition(
    source: Mapping[str, Any],
    *,
    origin: str,
    aliases: frozenset[str],
    locator: Mapping[str, Any] | None,
) -> RequirementCondition:
    """One conditioning record (claim payload, or a reviewer's ``applies_to``)."""
    parameter = parameter_of(
        source.get("parameter") or source.get("name"), aliases=aliases
    )
    if not parameter:
        raise InvalidInputError("a requirement condition needs its parameter")
    operator = source.get("operator")
    operator_name = str(operator or "").strip().lower()
    if operator_name == "not_eq":
        # A negative condition is not decidable from one profile value.
        operator_name = "unknown"
    if operator_name not in _OPERATORS:
        raise InvalidInputError(
            "a requirement condition's operator must be one of "
            + ", ".join(sorted(_OPERATORS))
        )
    unresolved = source.get("resolved", True)
    if not isinstance(unresolved, bool):
        raise InvalidInputError(
            "a requirement condition's 'resolved' must be a boolean"
        )
    raw = source.get("raw")
    raw_text = " ".join(str(raw).split()) if isinstance(raw, str) else ""
    if not unresolved or operator_name == "unclear":
        return RequirementCondition(
            parameter=parameter,
            operator="unclear",
            value=Typed(
                kind=UNRESOLVED, raw=raw_text or str(source.get("value") or "")
            ),
            raw=raw_text or None,
            source=origin,
            locator=locator,
        )
    value = _condition_value(source.get("value"), operator_name)
    if value is None:
        return RequirementCondition(
            parameter=parameter,
            operator="unclear",
            value=Typed(
                kind=UNRESOLVED, raw=raw_text or str(source.get("value") or "")
            ),
            raw=raw_text or None,
            source=origin,
            locator=locator,
        )
    field_name = source.get("field")
    if field_name is not None and not isinstance(field_name, str):
        raise InvalidInputError("a requirement condition's 'field' must be a string")
    own_locator = source.get("locator")
    if own_locator is not None and not isinstance(own_locator, Mapping):
        raise InvalidInputError("a requirement condition's 'locator' must be an object")
    return RequirementCondition(
        parameter=parameter,
        operator=operator_name,
        value=value,
        field_name=" ".join(field_name.split()) if field_name else None,
        raw=raw_text or None,
        source=origin,
        locator=dict(own_locator) if own_locator else locator,
    )


def _condition_value(value: Any, operator: str) -> Typed | None:
    """The typed value a condition states, or ``None`` when it states none."""
    if value is None:
        return None
    if isinstance(value, Mapping):
        # The claim payload's own value shape (issue #20).
        raw = value.get("raw")
        kind = value.get("kind")
        if kind == "unknown":
            # ``unknown`` is the word for a value nobody recorded. ``tbd`` and
            # ``not_applicable`` name no value either, and neither is compared:
            # both stay unresolved, and the row says so rather than treating
            # the absence as a condition the part's unknown would satisfy.
            return Typed(kind=UNKNOWN, raw=str(raw or kind))
        if kind in ("tbd", "not_applicable"):
            return Typed(kind=UNRESOLVED, raw=str(raw or kind), note=str(kind))
        if kind == "dash":
            return Typed(kind=UNRESOLVED, raw=str(raw or ""), note="no_value_printed")
        if kind == "number":
            number = value.get("number")
            if not isinstance(number, (int, float)) or isinstance(number, bool):
                return typed_number(str(raw or ""))
            return Typed(
                kind="number",
                raw=str(raw or number),
                number=float(number),
                unit=value.get("unit"),
                dimension=value.get("dimension"),
                normalized=value.get("normalized"),
                normalized_unit=value.get("normalized_unit"),
                note=value.get("note"),
            )
        return _condition_value(raw, operator)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Typed(kind="number", raw=str(value), number=float(value))
    if isinstance(value, (list, tuple)):
        if operator != "in":
            return None
        terms = [normalise_term(item) for item in value]
        if not terms or not all(terms):
            return None
        raw = " or ".join(str(item) for item in value)
        return Typed(kind="term", raw=raw, term="|".join(terms))
    if isinstance(value, str):
        text = " ".join(value.split())
        if not text:
            return None
        absence = _absence(text)
        if absence is not None:
            return absence
        if operator in ("eq", "max", "min", "target", "range"):
            number = typed_number(text)
            if number is not None:
                return number
        return Typed(kind="term", raw=text, term=normalise_term(text))
    return None


def conditions_from_claim(
    metadata: Mapping[str, Any] | None,
    *,
    locator: Mapping[str, Any] | None = None,
    aliases: frozenset[str] = frozenset(),
    known: Iterable[str] = (),
) -> list[RequirementCondition]:
    """The scope conditions a claim's payload carries, with where each was read.

    A claim's ``conditions`` are what the parser read *for the condition the
    value holds under* (issue #20: ``at 120 °C for 1000 h``, ``for DN16`` in a
    footnote). They qualify the value, so they are test conditions and belong
    to the comparison of two requirements, never to the scope of a
    requirement: a hose rated 150 °C at 120 °C ambient prints ``at 120 °C``,
    and reading that as "the requirement governs only at 120 °C" would drop
    every other part.

    The scope conditions are therefore the ones a reviewer *stated*:
    ``applies_to`` (a condition the requirement governs under), and
    ``precedence`` (a statement that the source says which requirement wins,
    which no reviewed decision has settled).

    A printed condition whose parameter is **not** one of the part parameters
    — a model designation, a clause, an application nobody could read — was
    never a part property, and might be an applicability restriction the parser
    could not classify. It is kept as an unreadable scope condition, so the
    row is undetermined rather than silently unrestricted. ``aliases`` names
    the corpus' own parameter vocabulary, and any parameter the profile states
    is a part parameter too.
    """
    found: list[RequirementCondition] = []
    if not isinstance(metadata, Mapping):
        return found
    position = metadata.get("position")
    base = dict(position) if isinstance(position, Mapping) else locator
    applies_to = metadata.get("applies_to")
    if isinstance(applies_to, list):
        for entry in applies_to[:MAX_CONDITIONS]:
            if isinstance(entry, Mapping):
                found.append(
                    _condition(entry, origin="stated", aliases=aliases, locator=base)
                )
    printed = metadata.get("conditions")
    if isinstance(printed, list):
        for entry in printed[:MAX_CONDITIONS]:
            if not isinstance(entry, Mapping):
                continue
            clause = _unclassified_scope_condition(
                entry, base=base, aliases=aliases, known=known
            )
            if clause is not None:
                found.append(clause)
    precedence = metadata.get("precedence")
    if isinstance(precedence, list):
        for entry in precedence[:MAX_CONDITIONS]:
            raw = entry.get("raw") if isinstance(entry, Mapping) else entry
            text = " ".join(str(raw or "precedence").split())
            found.append(
                RequirementCondition(
                    parameter="precedence",
                    operator="unknown",
                    value=Typed(kind="term", raw=text, term=normalise_term(text)),
                    raw=text,
                    source="precedence",
                    locator=base,
                )
            )
    return found


def _unclassified_scope_condition(
    entry: Mapping[str, Any],
    *,
    base: Mapping[str, Any] | None,
    aliases: frozenset[str],
    known: Iterable[str],
) -> RequirementCondition | None:
    """A printed condition whose parameter is not a part parameter, unread.

    A claim's printed conditions qualify its value, so one about a part
    parameter (``at 120 °C``, ``for DN16``) is a test condition and belongs to
    the comparison of two requirements, not to this one's scope. A condition
    the parser could not place on a part parameter says something the claim's
    rendering kept and this evaluation cannot read: it is kept as an unreadable
    scope condition, so the row is undetermined rather than silently
    unrestricted. A parameter the corpus states for the part is a part
    parameter too.
    """
    parameter = parameter_of(
        entry.get("parameter") or entry.get("name"), aliases=aliases
    )
    if not parameter or parameter == "precedence":
        return None
    if parameter in CONDITION_PARAMETERS or parameter in set(known or ()):
        return None
    if parameter in _TEST_CONDITION_PARAMETERS:
        # ``at 120 °C``, ``for 1000 h``: a setting the value was read under.
        return None
    text = " ".join(str(entry.get("raw") or entry.get("value") or parameter).split())
    return RequirementCondition(
        parameter=parameter,
        operator="unclear",
        value=Typed(kind=UNRESOLVED, raw=text),
        raw=text,
        source="claim",
        locator=base,
    )


def test_conditions(
    metadata: Mapping[str, Any] | None,
) -> list[RequirementCondition]:
    """The conditions a claim's value holds under (``at 120 °C``, ``for 1000 h``).

    They are read from the claim payload's ``conditions`` and its ``test``
    block; a value with no printed condition has none, and says so.
    """
    found: list[RequirementCondition] = []
    if not isinstance(metadata, Mapping):
        return found
    stated = metadata.get("conditions")
    if isinstance(stated, list):
        for entry in stated[:MAX_CONDITIONS]:
            if not isinstance(entry, Mapping):
                continue
            parameter = parameter_of(entry.get("parameter") or entry.get("name"))
            if not parameter:
                continue
            operator = str(entry.get("operator") or "eq").strip().lower()
            if operator not in _OPERATORS:
                operator = "unclear"
            if entry.get("resolved") is False:
                operator = "unclear"
            value = _condition_value(entry.get("value"), operator)
            found.append(
                RequirementCondition(
                    parameter=parameter,
                    operator=operator,
                    value=value
                    or Typed(kind=UNRESOLVED, raw=str(entry.get("raw") or "")),
                    raw=entry.get("raw") if isinstance(entry.get("raw"), str) else None,
                    source="claim",
                )
            )
    test = metadata.get("test")
    if isinstance(test, Mapping):
        for entry in test.get("conditions") or []:
            if not isinstance(entry, Mapping):
                continue
            parameter = parameter_of(entry.get("kind") or entry.get("parameter"))
            value = _condition_value(entry.get("value"), "eq")
            if not parameter or value is None:
                continue
            found.append(
                RequirementCondition(
                    parameter=parameter,
                    operator="eq",
                    value=value,
                    raw=value.raw,
                    source="test",
                    locator={"footnote": entry.get("footnote")}
                    if entry.get("footnote")
                    else None,
                )
            )
    return found


# --------------------------------------------------------------------------
# The application profile


@dataclass
class ApplicabilityProfile:
    """The part and its application, as the request stated them.

    A parameter that is absent is *not recorded*; one whose text is an absence
    word (``unknown``, ``undetermined``) says exactly which absence it is. The
    two lead to the same undetermined row with different wording, and a
    reviewer correcting a record needs to know which one they are looking at.

    A dimension is stated either as one value (``{"dimension": "320 mm"}``) or,
    to say which dimension it is, as ``{"dimension": {"field": "nominal_size",
    "value": "16 mm"}}``. A ``nominal_size`` entry is a dimension under that
    field. The temperature and pressure ranges are the parts' operating
    envelope, reported as known contingencies: a requirement's bound on them is
    checked against the envelope first, and a bound only the envelope's pending
    extent could change is a trigger.
    """

    values: dict[str, Any] = field(default_factory=dict)
    drawing: str | None = None
    revision: str | None = None
    requested_editions: tuple[str, ...] = ()
    uninvoked_editions: tuple[str, ...] = ()
    engineering_note: str | None = None

    # -- parameters -------------------------------------------------------
    def _raw(self, parameter: str) -> Any:
        if parameter in self.values:
            return self.values[parameter]
        if parameter == "dimension":
            return self.values.get(DIMENSION_FIELD)
        return None

    def stated(self, parameter: str) -> bool:
        """True when the profile states this parameter (a value or a range)."""
        return self._raw(parameter) is not None

    def typed(self, parameter: str) -> Typed | None:
        """The profile's value for a parameter, or ``None`` when not recorded.

        A parameter stated as a range has no single value; its known extents
        are :meth:`window`. What the profile does say about it is returned
        instead, so ``undetermined`` reads as an absent value rather than as
        a term: whether the range's pending extent makes the row conditional
        is decided by the comparison that needs it.
        """
        raw = self._raw(parameter)
        if raw is None:
            return None
        if isinstance(raw, Mapping) and not _is_value_object(raw):
            state = self.window_state(parameter)
            if state == UNKNOWN:
                return Typed(
                    kind=UNKNOWN, raw=" ".join(str(raw.get("value") or state).split())
                )
            if state == UNDETERMINED_VALUE:
                return Typed(kind=UNDETERMINED_VALUE, raw="undetermined")
            window = self.window(parameter)
            return window[-1] if window else None
        return profile_typed(raw)

    def state(self, parameter: str) -> str:
        typed = self.typed(parameter)
        if typed is None:
            return UNDETERMINED_VALUE
        if typed.kind in (UNKNOWN, UNDETERMINED_VALUE, UNRESOLVED):
            # ``undetermined`` is what the request said: the value is not known,
            # and it must never read as a value the requirement was checked
            # against.
            return typed.kind
        return "known"

    def field_of(self, parameter: str) -> str | None:
        """The dimension field a dimension is stated under.

        A structured value names its own field. A plain one states no field,
        so a profile that names its only dimension ``dimension`` is taken to
        state the nominal size: that is the field the claim parser's own
        conditions use (issue #20), so ``Only for DN16`` and ``16 mm`` are the
        same dimension.
        """
        if parameter != "dimension":
            return None
        raw = self._raw("dimension")
        if isinstance(raw, Mapping) and isinstance(raw.get("field"), str):
            return " ".join(str(raw["field"]).split())
        if raw is None:
            return None
        return DIMENSION_FIELD

    def dimensions(self) -> list[tuple[str | None, Typed]]:
        """Every dimension the profile states, each with its field."""
        found: list[tuple[str | None, Typed]] = []
        raw = self.values.get("dimension")
        if raw is not None:
            stated = raw if isinstance(raw, list) else [raw]
            for item in stated:
                typed = profile_typed(item)
                if typed is not None:
                    found.append((typed.field or self.field_of("dimension"), typed))
        if DIMENSION_FIELD in self.values and "dimension" not in self.values:
            typed = profile_typed(self.values[DIMENSION_FIELD])
            if typed is not None:
                found.append((DIMENSION_FIELD, typed))
        return found

    def dimension_value(self, field_name: str) -> Typed | None:
        """The dimension stated under ``field_name``, or ``None``.

        A plain dimension that names no field of its own is stated under the
        name the request used for it (``dimension``) unless the profile wrote
        it as ``nominal_size``.
        """
        for name, typed in self.dimensions():
            if name == field_name:
                return typed
        return None

    def window(self, parameter: str) -> list[Typed]:
        """The known extents of a parameter's operating range (``range``)."""
        raw = self.values.get(parameter)
        if not isinstance(raw, Mapping):
            return []
        found: list[Typed] = []
        for name in ("limit", "low", "from"):
            value = raw.get(name)
            if value is not None:
                typed = profile_typed(value)
                if typed is not None and typed.kind == "number":
                    found.append(typed)
                break
        for name in ("high", "to", "upper"):
            value = raw.get(name)
            if value is not None:
                typed = profile_typed(value)
                if typed is not None and typed.kind == "number":
                    found.append(typed)
                break
        full = raw.get("value")
        if not found and full is not None:
            typed = profile_typed(full)
            if typed is not None and typed.kind == "number":
                found.append(typed)
        return found

    def window_state(self, parameter: str) -> str | None:
        """A parameter's range state: ``known``, ``unknown`` or ``undetermined``.

        ``None`` says the profile states no range for it, which is not a
        range nobody settled: it is a value, and :meth:`state` describes it.
        """
        raw = self.values.get(parameter)
        if not isinstance(raw, Mapping) or not raw:
            return None
        value = raw.get("value")
        if isinstance(value, str):
            state = normalise_kind(value)
            if state is not None:
                return state
        return "known" if self.window(parameter) else UNDETERMINED_VALUE

    def value_view(self) -> list[dict[str, Any]]:
        view: list[dict[str, Any]] = []
        for parameter in PROFILE_PARAMETERS:
            if parameter in ("drawing", "revision", "edition"):
                continue
            typed = self.typed(parameter)
            window = self.window(parameter)
            view.append(
                {
                    "parameter": parameter,
                    "raw": self._raw(parameter),
                    "field": self.field_of(parameter),
                    "state": self.state(parameter),
                    "value": typed.as_dict() if typed else None,
                    "window": [item.as_dict() for item in window],
                    "window_state": (
                        self.window_state(parameter)
                        if isinstance(self.values.get(parameter), Mapping)
                        else None
                    ),
                }
            )
        return view

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": PROFILE_FORMAT,
            "drawing": self.drawing,
            "revision": self.revision,
            "application": {
                parameter: self.values.get(parameter)
                for parameter in sorted(self.values)
            },
            "editions": {
                "invoked": list(self.requested_editions),
                "uninvoked": list(self.uninvoked_editions),
            },
            "engineering_note": self.engineering_note,
            "values": self.value_view(),
            "sha256": self.sha256(),
        }

    def sha256(self) -> str:
        return sha256_text(canonical_json(_canonical(self._identity())))

    def _identity(self) -> dict[str, Any]:
        return {
            "format": PROFILE_FORMAT,
            "drawing": self.drawing,
            "revision": self.revision,
            "values": self.values,
            "invoked": sorted(self.requested_editions),
            "uninvoked": sorted(self.uninvoked_editions),
            "engineering_note": self.engineering_note,
        }


def _canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def _tolerance_value(raw: Any) -> float | None:
    """The half-width a claim normalizer recorded for a value (``± 10``)."""
    if isinstance(raw, Mapping):
        raw = raw.get("number") if raw.get("number") is not None else raw.get("raw")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return abs(float(raw))
    if isinstance(raw, str):
        typed = typed_number(raw)
        if typed is not None and typed.number is not None:
            return abs(typed.number)
    return None


def profile_typed(raw: Any) -> Typed | None:
    """A stated value as a typed value.

    A number is a value; a controlled term is anything else. Only a word that
    starts like one of the numbers this module reads (``150 °C``, ``DN16``,
    ``2 bar``, ``unknown``) is tried as a number, so a vocabulary term such as
    ``DOWELL-3`` is never read as a quantity. A stored value object is read
    from its own fields, keeping the unit and dimension the claim recorded.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return Typed(kind="number", raw=str(raw), number=float(raw))
    if isinstance(raw, Mapping):
        # The claim normalizer's own value shape (issue #20): its kind, raw
        # text, number and the unit and dimension it was read with.
        kind = raw.get("kind")
        if kind in _ABSENCE_KINDS:
            return Typed(kind=_ABSENCE_KINDS[kind], raw=str(raw.get("raw") or kind))
        if kind is not None and raw.get("number") is not None:
            typed = Typed(
                kind="number",
                raw=str(raw.get("raw") or raw.get("number")),
                number=float(raw["number"]),
                unit=raw.get("unit"),
                dimension=raw.get("dimension"),
                normalized=raw.get("normalized"),
                normalized_unit=raw.get("normalized_unit"),
                note=raw.get("note"),
                # ``100 ± 10 N·m`` keeps its tolerance: the interval the value
                # accepts, not a point.
                tolerance=_tolerance_value(raw.get("tolerance")),
            )
        else:
            typed = profile_typed(raw.get("value"))  # type: ignore[assignment]
        field_name = raw.get("field")
        if typed is not None and isinstance(field_name, str) and field_name.strip():
            return replace(typed, field=field_name.strip())
        return typed
    if isinstance(raw, (list, tuple)):
        terms = [normalise_term(item) for item in raw]
        if not terms or not all(terms):
            return None
        return Typed(
            kind="term",
            raw=" or ".join(str(item) for item in raw),
            term="|".join(terms),
        )
    text = " ".join(str(raw).split())
    if not text:
        return None
    absence = _absence(text)
    if absence is not None:
        return absence
    if _NUMERIC_LIKE.match(text):
        number = typed_number(text)
        if number is not None:
            return number
    return Typed(kind="term", raw=text, term=normalise_term(text))


def _text_field(
    body: Mapping[str, Any], name: str, *, limit: int = MAX_PROFILE_TEXT
) -> str | None:
    value = body.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidInputError(f"'{name}' must be a string")
    text = " ".join(value.split())
    if not text:
        return None
    if len(text) > limit:
        raise InvalidInputError(f"'{name}' must be at most {limit} characters")
    return text


def _application_values(source: Any) -> dict[str, Any]:
    """The ``application`` block, with every parameter named and validated."""
    if source is None:
        return {}
    if not isinstance(source, Mapping):
        raise InvalidInputError("'application' must be an object")
    allowed = set(PROFILE_PARAMETERS) - {"drawing", "revision", "edition"}
    values: dict[str, Any] = {}
    for name, value in source.items():
        if not isinstance(name, str):
            raise InvalidInputError("application keys must be strings")
        parameter = parameter_of(name)
        if parameter not in allowed and _is_dimension_name(name):
            # ``outer_diameter: "20 mm"`` states the dimension it names.
            parameter = "dimension"
        if parameter not in allowed:
            if parameter in ("drawing", "revision", "edition"):
                raise InvalidInputError(
                    f"application parameter {name!r} belongs to the profile's "
                    "drawing, revision or editions and may not be set twice"
                )
            raise InvalidInputError(
                f"unknown application parameter {name!r}; known parameters: "
                + ", ".join(sorted(allowed))
            )
        if parameter in values:
            # The field name is attached before merging: ``nominal_size`` and
            # ``outer_diameter`` are two dimensions, not one stated twice.
            merged = _merge_dimensions(
                values[parameter], _named_dimension(parameter, value, name)
            )
            if merged is None:
                raise InvalidInputError(
                    f"application parameter {parameter!r} is stated twice"
                )
            values[parameter] = merged
            continue
        # The field a dimension was stated under is the dimension it
        # describes (``nominal_size: "16 mm"``); a plain ``dimension`` says
        # none and leaves the value to name it.
        values[parameter] = _named_dimension(parameter, value, name)
    if "platform" in values and "application" not in values:
        # A platform is where the part is used: a profile that states only the
        # platform still states the application.
        values["application"] = values["platform"]
    return values


def _named_dimension(parameter: str, value: Any, name: str) -> Any:
    """A second statement of a parameter, with the field name it came under.

    ``{"nominal_size": "DN16", "outer_diameter": "20 mm"}`` states two
    dimensions, and each keeps the field that names it so the two can be told
    apart when they are merged.
    """
    stated = _application_value(parameter, value, name)
    if parameter == "dimension":
        field = _dimension_field(name)
        if isinstance(stated, Mapping):
            if field and not stated.get("field"):
                return {**stated, "field": field}
            return stated
        if field:
            return {"field": field, "value": stated}
    return stated


def _dimension_field(name: str) -> str | None:
    """The dimension a stated field names, or ``None`` for a plain ``dimension``.

    ``nominal_size`` keeps its own name, because two dimensions stated under
    different fields (a nominal size and an outer diameter) are separate
    dimensions, while a bare ``dimension`` names none and is left to the value.
    """
    text = normalise_term(name)
    if not text or text == "dimension":
        return None
    return text if _is_dimension_name(name) or text == DIMENSION_FIELD else name.strip()


def _merge_dimensions(first: Any, second: Any) -> list[dict[str, Any]] | None:
    """Two dimensions stated under different fields, or ``None``.

    A part has several dimensions (a nominal size, an outer diameter), and a
    profile states each under its own field. Two values of one field are the
    same dimension stated twice, and that is rejected.
    """
    statements = [
        item if isinstance(item, Mapping) else {"field": "dimension", "value": item}
        for item in (first, second)
    ]
    fields = [str(item.get("field") or "dimension") for item in statements]
    if len(set(fields)) != len(fields):
        return None
    return [dict(item) for item in statements]


def _is_value_object(raw: Mapping[str, Any]) -> bool:
    """True for a stored claim value (it carries its own ``kind``)."""
    return isinstance(raw.get("kind"), str) and "number" in raw


def _is_dimension_name(name: str) -> bool:
    """True for an application field that names a dimension (``outer diameter``)."""
    text = normalise_term(name)
    return bool(
        re.search(r"\b(?:diameter|od|id|length|width|height|thickness|size|dn)\b", text)
        or text.endswith("_diameter")
    )


def _application_value(parameter: str, value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        allowed_keys = {"field", "value", "limit", "high", "low", "from", "to", "upper"}
        unknown = set(value) - allowed_keys
        if unknown:
            raise InvalidInputError(
                f"structured {name!r} value has unknown keys: "
                + ", ".join(sorted(str(item) for item in unknown))
            )
        stated = dict(value)
        if "field" in stated and not isinstance(stated["field"], str):
            raise InvalidInputError(
                f"a structured {name!r} value's field must be a string"
            )
        for key in ("value", "limit", "high", "low", "from", "to", "upper"):
            if key in stated and not isinstance(stated[key], (str, int, float)):
                raise InvalidInputError(
                    f"a structured {name!r} value's {key!r} must be a string or number"
                )
        if not any(key in stated for key in ("value", "limit", "high", "low")):
            raise InvalidInputError(
                f"a structured {name!r} value must state 'value' or one of its "
                "range's extents"
            )
        if parameter != "dimension" and "field" in stated:
            raise InvalidInputError(
                f"only a dimension states its 'field' (for example {DIMENSION_FIELD})"
            )
        return stated
    if isinstance(value, (list, tuple)):
        raise InvalidInputError(
            f"application parameter {name!r} must be a single value; "
            "state the accepted terms as one string"
        )
    if value is not None and not isinstance(value, (str, int, float)):
        raise InvalidInputError(
            f"application parameter {name!r} must be a string or a number"
        )
    if isinstance(value, str) and len(value) > MAX_PROFILE_TEXT:
        raise InvalidInputError(
            f"application parameter {name!r} must be at most {MAX_PROFILE_TEXT} characters"
        )
    return value


def _with_ranges(
    values: dict[str, Any],
    range_block: Any,
    application: Any,
) -> dict[str, Any]:
    """The part's operating ranges, merged into the parameters they are about.

    ``range`` states the envelope the part must cover: ``{"temperature":
    {"limit": "130 °C"}}`` is the extent known so far and ``{"temperature":
    "undetermined"}`` is the part of it nobody settled. A parameter's range is
    how the part is described, so it replaces the parameter stated alone in
    ``application``; a range stated twice is rejected.
    """
    if not isinstance(range_block, Mapping):
        raise InvalidInputError("'range' must be an object")
    merged = dict(values)
    for name, raw in range_block.items():
        if not isinstance(name, str):
            raise InvalidInputError("'range' keys must be strings")
        parameter = parameter_of(name)
        if parameter not in RANGE_PARAMETERS:
            raise InvalidInputError(
                f"'range' states {name!r}; only "
                + " and ".join(sorted(RANGE_PARAMETERS))
                + " have an operating range this evaluation checks a bound against"
            )
        if parameter in merged and isinstance(merged[parameter], Mapping):
            raise InvalidInputError(
                f"{parameter!r} is stated twice as a range; state its value once"
            )
        merged[parameter] = raw if isinstance(raw, Mapping) else {"value": raw}
    del application
    return merged


def _edition_names(source: Any, name: str) -> tuple[str, ...]:
    if source is None:
        return ()
    if not isinstance(source, (list, tuple)):
        raise InvalidInputError(f"'{name}' must be a list of edition designations")
    names: list[str] = []
    for item in source:
        value = item
        if isinstance(item, Mapping):
            value = item.get("edition") or item.get("designation")
        if not isinstance(value, str) or not value.strip():
            raise InvalidInputError(
                f"every entry of '{name}' must name an edition designation"
            )
        text = " ".join(value.split())
        if len(text) > MAX_PROFILE_TEXT:
            raise InvalidInputError(
                f"an entry of '{name}' must be at most {MAX_PROFILE_TEXT} characters"
            )
        if text not in names:
            names.append(text)
    return tuple(names)


def parse_profile(body: Mapping[str, Any]) -> ApplicabilityProfile:
    """The application profile a request states.

    ``drawing`` and ``revision`` identify the part under review;
    ``application`` states its parameters; ``editions`` lists the document
    editions the caller invoked and ``uninvoked_editions`` the editions held
    but deliberately not invoked, so a requirement citing one of them is
    reported as uninvoked rather than as unresolved.
    """
    if not isinstance(body, Mapping):
        raise InvalidInputError("the request must be an object")
    drawing = _text_field(body, "drawing")
    revision = _text_field(body, "revision")
    if drawing is None and revision is None:
        raise InvalidInputError(
            "the profile must state the drawing or the revision it applies to"
        )
    stated = body.get("application")
    values = _application_values(stated)
    range_block = (
        body.get("range") if body.get("range") is not None else body.get("ranges")
    )
    if range_block is not None:
        values = _with_ranges(values, range_block, stated)
    editions = _edition_names(body.get("editions"), "editions")
    uninvoked = _edition_names(body.get("uninvoked_editions"), "uninvoked_editions")
    overlap = sorted(set(editions) & set(uninvoked))
    if overlap:
        raise InvalidInputError(
            "an edition cannot be both invoked and deliberately not invoked: "
            + ", ".join(overlap)
        )
    note = _text_field(body, "engineering_note", limit=MAX_ENGINEERING_NOTE)
    return ApplicabilityProfile(
        values=values,
        drawing=drawing,
        revision=revision,
        requested_editions=editions,
        uninvoked_editions=uninvoked,
        engineering_note=note,
    )


# --------------------------------------------------------------------------
# Editions


@dataclass(frozen=True)
class EditionInvocation:
    """One requested edition, the held editions of its family, and its verdict.

    ``designations`` are the names a reference or a requirement may use for
    this invocation besides the requested edition: the held edition's printed
    designation, the vocabulary IRI it is exported under
    (``urn:racn:ontology_edition/<key>``) and the edition record's key.
    """

    edition: str
    family: str | None
    held: tuple[dict[str, Any], ...]
    governing: tuple[dict[str, Any], ...]
    reason: str | None = None
    designations: tuple[str, ...] = ()

    def matches(self, name: str) -> bool:
        """Whether ``name`` (a designation, IRI or record key) names this edition."""
        candidates = {normalise_term(name)}
        identifier = _identifier_of(name)
        if identifier:
            candidates.add(normalise_term(identifier))
            candidates.add(normalise_term(edition_iri(identifier)))
            candidates.add(normalise_term(identifier.rsplit(":", 1)[1]))
        names = {normalise_term(item) for item in self.designations}
        names.add(normalise_term(self.edition))
        names.update(normalise_term(item.get("designation")) for item in self.held)
        names.update(normalise_term(item.get("edition_key")) for item in self.held)
        if self.family:
            names.add(normalise_term(self.family))
            names.add(normalise_term(edition_iri(self.family)))
        if self.matches_family(name):
            return True
        return bool(candidates & names)

    def matches_family(self, name: str) -> bool:
        """Whether ``name`` is the family this invocation resolved."""
        if not self.family:
            return False
        identifier = _identifier_of(name)
        if not identifier:
            return normalise_term(name) == normalise_term(self.family)
        _table, _, value = identifier.partition(":")
        # The IRI's identifier is a key fragment (``iso1402``) while the family
        # is printed (``ISO 1402``): both are compared without punctuation.
        return _loose(value) == _loose(self.family)

    def as_dict(self) -> dict[str, Any]:
        return {
            "edition": self.edition,
            "family": self.family,
            "held": [dict(item) for item in self.held],
            "governing": [dict(item) for item in self.governing],
            "reason": self.reason,
        }


def edition_iri(edition_key: str) -> str:
    """The IRI an edition record exports under (``urn:racn:ontology_edition/…``)."""
    identifier = str(edition_key).partition(":")[2] or str(edition_key)
    return f"urn:racn:ontology_edition/{identifier}"


def _loose(value: Any) -> str:
    """A name with every non-alphanumeric character removed, lowercased."""
    return re.sub(r"[^a-z0-9]+", "", normalise_term(value))


def _identifier_of(value: Any) -> str | None:
    """The record key a reference names, from a key or from the IRI it exports as.

    ``ontology_edition:abc`` names its own key; ``urn:racn:ontology_edition/abc``
    is its IRI, and ``urn:racn:ontology_edition:abc`` is the form a reference
    row writes when it lacks the slash.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    for table in ("ontology_edition", "ontology_spec_family"):
        for separator in (f"/{table}/", f"{table}/", f":{table}:", f"{table}:"):
            if separator in text:
                identifier = text.rsplit(separator, 1)[-1]
                identifier = identifier.strip("/")
                if not identifier:
                    return None
                if separator in (f"{table}:", f":{table}:"):
                    return f"{table}:{identifier}"
                return f"{table}:{identifier}"
    return None


def _matching_row(
    held: Mapping[str, dict[str, Any]], name: str
) -> dict[str, Any] | None:
    """The held edition a requested designation, key or IRI names, if held.

    The match is the whole designation, the record's key or the IRI it
    exports under. A family prefix in the requested name never makes a held
    sibling the edition that was asked for.
    """
    for candidate in (name, _identifier_of(name) or ""):
        if not candidate:
            continue
        row = held.get(normalise_term(candidate))
        if row is not None:
            return row
    return None


def _metadata(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value:
        try:
            decoded = json.loads(value)
        except ValueError:
            return {}
        return dict(decoded) if isinstance(decoded, Mapping) else {}
    return {}


def _held_editions(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The corpus' held editions by their designation, with every name they have."""
    held: dict[str, dict[str, Any]] = {}
    for row in rows:
        metadata = _metadata(row.get("metadata"))
        designation = metadata.get("designation") or row.get("label")
        if not designation:
            continue
        name = " ".join(str(designation).split())
        if not name:
            continue
        edition_key = str(row.get("edition_key") or row.get("key") or "")
        aliases = tuple(
            alias
            for alias in (
                name,
                edition_key,
                edition_iri(edition_key) if edition_key else "",
            )
            if alias
        )
        family = metadata.get("family")
        entry = {
            "designation": name,
            "edition_key": edition_key,
            "family": str(family) if family else None,
            "state": metadata.get("state"),
            "date": metadata.get("date") or row.get("publication_date"),
            "aliases": aliases,
        }
        held[normalise_term(name)] = entry
        for alias in aliases:
            held.setdefault(normalise_term(alias), entry)
    return held


def _family_of(designation: str) -> str | None:
    """The family a requested name states (``ISO 1402`` for its family or IRI)."""
    from open_notebook.ontology import catalog

    text = " ".join(str(designation).split())
    identifier = _identifier_of(text)
    if identifier:
        # A family IRI or key names the family's record, not a printed
        # designation: its identifier is the family's own fragment.
        if identifier.startswith("ontology_spec_family:"):
            return identifier.partition(":")[2]
        return None
    parsed = catalog.parse_designation(text)
    if parsed is not None and parsed.family_designation:
        return parsed.family_designation
    return None


def resolve_editions(
    requested: Sequence[str], held_rows: Iterable[Mapping[str, Any]]
) -> list[EditionInvocation]:
    """Resolve each requested edition against what the corpus holds.

    A held edition governs when its designation, its IRI or its key is the
    requested one. A requested *family* governs every held edition of that
    family, and is ambiguous when the corpus holds several: choosing one would
    make an edition nobody invoked govern.
    """
    held = _held_editions(held_rows)
    resolved: list[EditionInvocation] = []
    for designation in requested:
        name = " ".join(str(designation).split())
        key = normalise_term(name)
        family = _family_of(name)
        family_key = normalise_term(family) if family else None
        row = _matching_row(held, name)
        if row is not None:
            resolved.append(
                EditionInvocation(
                    edition=name,
                    family=family or row.get("family"),
                    held=(row,),
                    governing=(row,),
                    designations=tuple(row["aliases"]),
                )
            )
            continue
        matches: list[dict[str, Any]] = []
        family_iri = _identifier_of(name)
        family_value = family_iri.partition(":")[2] if family_iri else ""
        family_idents = {
            item
            for item in (
                family_key,
                _loose(family_value) if family_value else "",
            )
            if item
        }
        if family_idents:
            for held_key, row in held.items():
                if row in matches:
                    continue
                family_of_row = normalise_term(str(row.get("family") or ""))
                if (
                    family_of_row in family_idents
                    or _loose(family_of_row) in family_idents
                ):
                    matches.append(row)
        matches.sort(key=lambda row: str(row.get("designation")))
        # A held edition of the family governs a request for the *family*
        # only. A request for a dated edition this corpus does not hold names
        # an edition nobody read, and a held sibling never stands in for it.
        # A family is named as the bare family (``ISO 1402``), its IRI
        # (``urn:racn:ontology_spec_family/iso1402``) or its key; a dated
        # edition (``ISO 1402:2009``) is not a family name, whatever its
        # family is.
        asks_for_family = family is not None and (
            key == normalise_term(family) or _identifier_of(name) is not None
        )
        if len(matches) == 1 and asks_for_family:
            resolved.append(
                EditionInvocation(
                    edition=name,
                    family=family,
                    held=(matches[0],),
                    governing=(matches[0],),
                    designations=tuple(matches[0]["aliases"]),
                )
            )
            continue
        if not matches:
            reason = "edition_not_held"
        elif asks_for_family:
            reason = "edition_ambiguous"
        else:
            # A dated edition nobody holds: the corpus holds others of its
            # family, and none of them is the edition that was asked for.
            reason = "edition_not_held"
        resolved.append(
            EditionInvocation(
                edition=name,
                family=family,
                held=tuple(matches),
                governing=(),
                reason=reason,
            )
        )
    return resolved


# --------------------------------------------------------------------------
# Comparison


@dataclass(frozen=True)
class Comparison:
    """One condition checked against the profile."""

    #: ``satisfied``, ``false``, ``unknown``, ``pending``, ``unresolved`` or
    #: ``not_comparable``. ``pending`` is a condition that holds against the
    #: extent of the part's range that is known, while that range is not
    #: settled and a different one would change the outcome.
    state: str
    parameter: str
    operator: str
    condition: RequirementCondition
    profile: Typed | None
    reason: str
    detail: str | None = None
    trigger: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "parameter": self.parameter,
            "operator": self.operator,
            "condition": self.condition.as_dict(),
            "profile": self.profile.as_dict() if self.profile else None,
            "state": self.state,
            "reason": self.reason,
            "detail": self.detail,
            "trigger": dict(self.trigger) if self.trigger else None,
        }


#: What a check needs to know about one requirement condition.
_Outcome = Any  # a callable (state, reason, detail, trigger) -> Comparison


def _same_unit(left: Typed, right: Typed) -> bool:
    return normalise_unit(left.unit) == normalise_unit(right.unit)


def _comparable(left: Typed, right: Typed) -> bool:
    """True when two numbers are in one dimension (or share one bare unit)."""
    if left.dimension is None and right.dimension is None:
        return _same_unit(left, right)
    return (
        left.dimension is not None
        and left.dimension == right.dimension
        and left.normalized is not None
        and right.normalized is not None
    )


def _value_in(value: Typed) -> float | None:
    """A number in its dimension's base unit, or as written when it has none."""
    if value.dimension is not None:
        return value.normalized
    return value.number


def _holds(operator: str, actual: float, limit: float) -> bool:
    if operator == "max":
        return actual <= limit + 1e-9 * max(1.0, abs(limit))
    if operator == "min":
        return actual >= limit - 1e-9 * max(1.0, abs(limit))
    if operator in ("eq", "target"):
        return abs(actual - limit) <= 1e-9 * max(1.0, abs(limit))
    return False


def range_bounds(value: Typed) -> tuple[Typed, Typed] | None:
    """The two bounds of a written range (``-40 to 120 °C``), in one unit."""
    parts = _RANGE_SPLIT.split(value.raw, maxsplit=1)
    if len(parts) != 2:
        return None
    low_text, high_text = parts[0].strip(), parts[1].strip()
    low = typed_number(low_text)
    if low is None:
        return None
    high = typed_number(high_text)
    if high is None:
        return None
    if high.unit is not None and low.unit is None:
        # ``0 to 100 °C`` writes the unit once, on the last number.
        reread = typed_number(f"{low_text} {high.unit}")
        if reread is not None:
            low = reread
    elif high.unit is None and low.unit is not None:
        # ``2 to 10 bar`` writes it on the first number.
        reread = typed_number(f"{high_text} {low.unit}")
        if reread is not None:
            high = reread
    if not _comparable(low, high):
        # The two bounds are in different dimensions or units: the range states
        # no interval this evaluation can read.
        return None
    return low, high


def _describe(condition: RequirementCondition) -> str:
    symbols = {
        "max": "at most",
        "min": "at least",
        "eq": "equal to",
        "range": "within",
        "in": "one of",
    }
    return f"{symbols.get(condition.operator, condition.operator)} {condition.value.raw}".strip()


def compare_condition(
    condition: RequirementCondition,
    profile: Typed | None,
    *,
    window: Sequence[Typed] = (),
    window_state: str | None = None,
    orderable: bool = True,
) -> Comparison:
    """Check one condition against the profile's value for its parameter.

    ``window`` is the extent of the part's operating range that is known. A
    condition the known extent alone already decides is decided, even while
    the range is unsettled: a bound the known extent contradicts is false
    whatever more is found later. A condition that holds against the known
    extent but that a different extent would change, while the range is
    undetermined (``window_state`` ``undetermined``), is ``pending`` and names
    the trigger the row waits for; a profile that states the range as
    ``unknown`` said nobody knows it, which leaves the row undetermined.

    ``orderable`` is false for a parameter whose ordering nobody stated: a
    bound on it is then ``not_comparable`` rather than a comparison of units.
    """

    def outcome(
        state: str,
        reason: str,
        detail: str | None = None,
        trigger: dict[str, Any] | None = None,
    ) -> Comparison:
        return Comparison(
            state=state,
            parameter=condition.parameter,
            operator=condition.operator,
            condition=condition,
            profile=profile,
            reason=reason,
            detail=detail,
            trigger=trigger,
        )

    operator = condition.operator
    if operator == "unclear" or condition.value.kind == UNRESOLVED:
        return outcome(
            "unresolved",
            "condition_not_resolved",
            "the requirement prints a condition this evaluation cannot read: "
            + (condition.raw or condition.value.raw or condition.parameter),
        )
    if condition.value.kind == UNKNOWN:
        return outcome(
            "unknown",
            "condition_unknown",
            "the requirement states its condition as unknown",
        )
    if operator == "unknown":
        return outcome(
            "unresolved",
            "unresolved_condition_kind",
            "the requirement states this condition without a value this "
            "evaluation can decide: "
            + (condition.raw or condition.value.raw or condition.parameter),
        )
    if profile is None:
        return outcome(
            "unknown",
            "profile_missing",
            f"the profile does not record {condition.parameter}, which the "
            "requirement's condition is checked against",
        )
    if profile.kind in (UNKNOWN, UNDETERMINED_VALUE, UNRESOLVED):
        if (
            profile.kind == UNDETERMINED_VALUE
            and window_state == UNDETERMINED_VALUE
            and operator in _BOUND_OPERATORS
        ):
            # The part's range is the part of it nobody settled: the condition
            # is a known contingency, not an absence of information, so the
            # row becomes conditional on where the range lands.
            return outcome(
                "pending",
                "condition_depends_on_settled_range",
                f"the part's {condition.parameter} range is a known contingency "
                f"nobody has settled, and the requirement's condition "
                f"({_describe(condition)}) is checked against it",
                _trigger(condition, profile, window),
            )
        return outcome(
            "unknown",
            "profile_unknown" if profile.kind == UNKNOWN else "profile_undetermined",
            f"the profile states {condition.parameter} as {profile.raw!r}",
        )
    if operator == "exists":
        return outcome("satisfied", "condition_met")
    pending = window_state == UNDETERMINED_VALUE
    if condition.value.kind == "term" or profile.kind == "term":
        return _compare_terms(condition, profile, outcome)
    if operator == "range":
        return _compare_range(
            condition, profile, window=window, pending=pending, outcome=outcome
        )
    return _compare_boundary(
        condition,
        profile,
        window=window,
        pending=pending,
        outcome=outcome,
        orderable=orderable,
    )


def _compare_boundary(
    condition: RequirementCondition,
    profile: Typed,
    *,
    window: Sequence[Typed],
    pending: bool,
    outcome: _Outcome,
    orderable: bool = True,
) -> Comparison:
    """``max``/``min``/``eq``/``target`` between two numbers."""
    if not orderable:
        return outcome(
            "not_comparable",
            "not_comparable",
            f"the requirement states a bound on {condition.parameter} "
            f"({condition.value.raw!r}) and nothing says how "
            f"{condition.parameter} orders",
        )
    if profile.number is None or not _comparable(condition.value, profile):
        if condition.parameter == "dimension" and _same_dimension_kind(
            condition.value, profile
        ):
            # Two nominal sizes written in different units (``DN16`` and
            # ``16 mm``) are one dimension: the numbers compare as they are.
            return _compare_dimension_value(condition, profile, outcome)
        return outcome(
            "not_comparable",
            "not_comparable",
            f"the requirement states {condition.value.raw!r} for "
            f"{condition.parameter} and the profile states {profile.raw!r}; "
            "the two do not share a dimension this evaluation can convert",
        )
    if (
        condition.value.dimension is None
        and profile.dimension is None
        and condition.value.unit != profile.unit
    ):
        # Two bare numbers of different kinds (a DN size against a count) have
        # no common dimension to convert through.
        return outcome(
            "not_comparable",
            "not_comparable",
            f"the requirement states {condition.value.raw!r} and the profile "
            f"states {profile.raw!r}; the two are written in different units "
            "with no dimension this evaluation can convert between",
        )
    limit = _value_in(condition.value)
    assert limit is not None
    operator = condition.operator
    extent = _extent(window, condition.value)
    if extent:
        if not any(_holds(operator, value, limit) for value in extent):
            return outcome(
                "false",
                "condition_not_met",
                f"the requirement's condition ({_describe(condition)}) and the "
                f"part's {condition.parameter} range "
                f"({', '.join(item.raw for item in window)}) share no value",
            )
        if pending and not all(_holds(operator, value, limit) for value in extent):
            return outcome(
                "pending",
                "condition_holds_only_within_known_extent",
                f"the part's {condition.parameter} range is not settled: the "
                "requirement's condition holds for the known extent only",
                _trigger(condition, profile, window),
            )
        return outcome(
            "satisfied",
            "condition_met",
            f"the requirement's condition ({_describe(condition)}) holds for "
            f"the part's {condition.parameter} range "
            f"({', '.join(item.raw for item in window)})",
        )
    actual = _value_in(profile)
    assert actual is not None
    if pending and not _holds(operator, actual, limit):
        # The requirement's bound does not hold of the provisional value, so
        # whether it governs depends on where the part's range finally lands.
        return outcome(
            "pending",
            "condition_depends_on_settled_range",
            f"the requirement's condition ({_describe(condition)}) does not "
            f"hold for the part's {condition.parameter} {profile.raw!r}, and "
            "the range it must cover is not settled",
            _trigger(condition, profile, window),
        )
    met = _holds(operator, actual, limit)
    return outcome(
        "satisfied" if met else "false",
        "condition_met" if met else "condition_not_met",
        f"the requirement's condition ({_describe(condition)}) and the "
        f"profile's {condition.parameter} {profile.raw!r}",
    )


def _compare_dimension_value(
    condition: RequirementCondition,
    profile: Typed,
    outcome: _Outcome,
) -> Comparison:
    """A nominal size against the part's nominal size, in whatever unit each is."""

    def same() -> bool:
        assert condition.value.number is not None
        return abs(float(condition.value.number) - float(profile.number or 0.0)) <= 1e-9

    if condition.operator in ("eq", "target"):
        met = same()
    elif condition.operator == "max":
        met = (condition.value.number or 0.0) >= (profile.number or 0.0)
    elif condition.operator == "min":
        met = (condition.value.number or 0.0) <= (profile.number or 0.0)
    elif condition.operator == "in":
        met = normalise_term(condition.value.raw) == normalise_term(profile.raw)
    else:
        return outcome(
            "unresolved",
            "condition_not_resolved",
            f"the nominal size condition {condition.value.raw!r} could not be read",
        )
    return outcome(
        "satisfied" if met else "false",
        "condition_met" if met else "condition_not_met",
        f"the requirement's nominal size ({condition.value.raw!r}) and the "
        f"part's ({profile.raw!r})",
    )


def _compare_range(
    condition: RequirementCondition,
    profile: Typed,
    *,
    window: Sequence[Typed],
    pending: bool,
    outcome: _Outcome,
) -> Comparison:
    """A ``range`` condition (``within -40 to 120 °C``)."""
    bounds = range_bounds(condition.value)
    if bounds is None:
        return outcome(
            "unresolved",
            "condition_not_resolved",
            f"the range {condition.value.raw!r} could not be read",
        )
    low, high = bounds
    if (
        profile.number is None
        or not _comparable(low, profile)
        or not _comparable(high, profile)
    ):
        return outcome(
            "not_comparable",
            "not_comparable",
            f"the range {condition.value.raw!r} and the profile's "
            f"{profile.raw!r} do not share a dimension this evaluation can "
            "convert",
        )
    low_value = _value_in(low)
    high_value = _value_in(high)
    assert low_value is not None and high_value is not None
    extent = _extent(window, condition.value)
    actual = _value_in(profile)
    assert actual is not None

    def inside(value: float) -> bool:
        return low_value - 1e-9 <= value <= high_value + 1e-9

    values = extent if extent else [actual]
    if not any(inside(value) for value in values):
        # No stated value and neither endpoint of a stated range lies inside:
        # if the whole stated range lies on one side of the condition the
        # requirement cannot govern, otherwise the range straddles it and
        # whether the part meets it depends on values nobody recorded.
        if extent and low_value < min(values) <= max(values) < high_value:
            return outcome(
                "pending",
                "condition_straddled_by_range",
                f"the part's known {condition.parameter} extent "
                f"({min(values)!r} to {max(values)!r}) reaches beyond the "
                f"requirement's {condition.value.raw!r}, so whether it meets "
                "it depends on values nobody recorded",
                _trigger(condition, profile, window),
            )
        return outcome(
            "false",
            "condition_not_met",
            f"the profile states {profile.raw!r} for {condition.parameter} "
            f"and the requirement's condition is within {condition.value.raw!r}",
        )
    if pending and not all(inside(value) for value in values):
        return outcome(
            "pending",
            "condition_holds_only_within_known_extent",
            f"the part's {condition.parameter} range is not settled: the "
            f"requirement's {condition.value.raw!r} covers its known extent only",
            _trigger(condition, profile, window),
        )
    if pending and not extent:
        return outcome(
            "pending",
            "condition_depends_on_settled_range",
            f"the part's {condition.parameter} range is not settled, and the "
            f"requirement's {condition.value.raw!r} covers only its value "
            f"{profile.raw!r}",
            _trigger(condition, profile, window),
        )
    return outcome(
        "satisfied",
        "condition_met",
        f"the profile states {profile.raw!r} for {condition.parameter} and "
        f"the requirement's condition is within {condition.value.raw!r}",
    )


def _compare_terms(
    condition: RequirementCondition,
    profile: Typed,
    outcome: _Outcome,
) -> Comparison:
    """``eq``/``in`` between two controlled terms (a material, an application)."""
    if _BRACKETED.search(condition.value.raw) or _BRACKETED.search(profile.raw):
        # A bracketed alternative (``EPDM (peroxide cured)``) states a
        # qualifier or an alternative whose relation nobody recorded.
        if normalise_term(condition.value.raw) != normalise_term(profile.raw):
            return outcome(
                "unresolved",
                "condition_not_resolved",
                "the condition states an alternative in a bracket whose "
                "relation this evaluation was not told: " + condition.value.raw,
            )
    condition_term = condition.value.term or normalise_term(condition.value.raw)
    profile_term = profile.term or normalise_term(profile.raw)
    if condition.operator == "in":
        if profile_term in set(condition_term.split("|")):
            return outcome("satisfied", "condition_met")
        return outcome(
            "false",
            "condition_not_met",
            f"the requirement applies to {condition.value.raw!r} and the "
            f"profile states {profile.raw!r}",
        )
    if profile_term == condition_term:
        return outcome("satisfied", "condition_met")
    if condition.operator == "eq":
        return outcome(
            "false",
            "condition_not_met",
            f"the requirement applies to {condition.parameter} "
            f"{condition.value.raw!r} and the profile states {profile.raw!r}",
        )
    return outcome(
        "not_comparable",
        "not_comparable",
        f"the requirement states {condition.parameter} {condition.value.raw!r} "
        f"and the profile {profile.raw!r}; neither side orders the other",
    )


def _extent(window: Sequence[Typed], condition: Typed) -> list[float]:
    """The numbers of a part's range that a comparison must consider.

    The range's known extents when the profile states them, so a requirement's
    bound is checked against the whole range rather than one point of it. An
    extent that does not share the condition's dimension is left out:
    comparing a bar with a millimetre would decide nothing.
    """
    found: list[float] = []
    for item in window:
        if _comparable(item, condition):
            value = _value_in(item)
            if value is not None:
                found.append(value)
    return found


def _trigger(
    condition: RequirementCondition, profile: Typed, window: Sequence[Typed]
) -> dict[str, Any]:
    """The known contingency a pending condition waits for."""
    return {
        "kind": "unresolved_operating_range",
        "parameter": condition.parameter,
        "condition": _describe(condition),
        "known_extent": [item.raw for item in window],
        "provisional_value": profile.raw,
        "if_settled_to_satisfy": APPLIES,
        "if_settled_otherwise": EXCLUDED,
        "why_pending": (
            f"the part's {condition.parameter} range is a known contingency "
            "nobody has settled; the requirement's condition holds only for "
            "the extent that is known"
        ),
        "locator": dict(condition.locator or {}),
    }


# --------------------------------------------------------------------------
# The matrix


@dataclass
class MatrixRow:
    """One reviewed requirement and the outcome of evaluating it."""

    outcome: str
    reasons: list[dict[str, Any]]
    assertion: Mapping[str, Any]
    revision: Mapping[str, Any] | None
    claim: Mapping[str, Any]
    conditions: list[Comparison]
    acceptance: Mapping[str, Any]
    editions: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    locators: list[dict[str, Any]]
    triggers: list[dict[str, Any]] = field(default_factory=list)

    @property
    def candidate(self) -> bool:
        return any(
            reason.get("code") in ("candidate_assertion", "candidate_revision")
            for reason in self.reasons
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "candidate": self.candidate,
            "assertion": _ident(self.assertion),
            "revision": _ident(self.revision),
            "subject": self.assertion.get("subject"),
            "predicate": self.assertion.get("predicate"),
            "claim": dict(self.claim),
            "reasons": [dict(item) for item in self.reasons],
            "conditions": [item.as_dict() for item in self.conditions],
            "triggers": [dict(item) for item in self.triggers],
            "acceptance": dict(self.acceptance),
            "editions": [dict(item) for item in self.editions],
            "evidence": [dict(item) for item in self.evidence],
            "citations": [dict(item) for item in self.citations],
            "locators": [dict(item) for item in self.locators],
        }

    def sort_key(self) -> tuple[Any, ...]:
        return (
            OUTCOME_ORDER.get(self.outcome, len(OUTCOMES)),
            str(self.assertion.get("subject") or ""),
            str(self.assertion.get("predicate") or ""),
            str(_ident(self.revision) or ""),
            str(_ident(self.assertion) or ""),
        )


def _ident(record: Any) -> str | None:
    """A record's id: ``key``, ``id``, or the key field its table declares.

    A link read from the database is already an id, so a string is returned
    as it stands.
    """
    if isinstance(record, str):
        return record or None
    if not isinstance(record, Mapping) or not record:
        return None
    for name in (
        "key",
        "id",
        "revision_key",
        "assertion_key",
        "evidence_key",
        "reference_key",
    ):
        # A revision carries ``assertion_key`` beside its own ``revision_key``,
        # so a record's own key field is read before the links it holds.
        value = record.get(name)
        if isinstance(value, str) and value:
            return value
    return None


def _reason(code: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "detail": detail, **extra}


def _review_state(record: Mapping[str, Any] | None) -> str:
    if record is None:
        return "missing"
    return str(record.get("review_state") or "unreviewed")


def _by_key(rows: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows by their record id.

    A stored row is identified by ``key`` and ``id`` (they are the same
    value), but a record handed in before it is written (a test fixture, an
    in-memory evaluation) carries only its table's key field, so that is read
    too rather than dropping the row.
    """
    keyed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        identifier = _ident(row)
        if identifier:
            keyed[identifier] = row
    return keyed


def _payload(
    assertion: Mapping[str, Any], revision: Mapping[str, Any] | None
) -> dict[str, Any]:
    payload = _metadata((revision or {}).get("metadata"))
    if not payload:
        payload = _metadata(assertion.get("metadata"))
    return payload


def _position(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    position = payload.get("position")
    return dict(position) if isinstance(position, Mapping) and position else None


def evaluate_applicability(
    *,
    profile: ApplicabilityProfile,
    assertions: Sequence[Mapping[str, Any]],
    revisions: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    references: Sequence[Mapping[str, Any]],
    held_editions: Sequence[Mapping[str, Any]],
    gaps: Sequence[Mapping[str, Any]] = (),
    aliases: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Evaluate every requirement in the scope against one profile.

    ``assertions``, ``revisions``, ``evidence`` and ``references`` are the rows
    of the caller's live scope, already filtered by the repository; nothing
    here reads the database. The result is the matrix rows, the evidence
    registry they read, the editions the profile invoked and the open gaps the
    profile does not resolve.

    ``aliases`` adds the corpus' own vocabulary for a condition parameter, so
    a source that writes a parameter this module does not know by another name
    can be mapped rather than reported unresolved.
    """
    invocations = resolve_editions(profile.requested_editions, held_editions)
    uninvoked = {normalise_term(name) for name in profile.uninvoked_editions}
    revisions_by_key = _by_key(revisions)
    evidence_by_revision: dict[str, list[Mapping[str, Any]]] = {}
    for row in evidence:
        evidence_by_revision.setdefault(
            str(_ident(row.get("revision")) or ""), []
        ).append(row)
    references_by_assertion: dict[str, list[Mapping[str, Any]]] = {}
    for row in references:
        key = str(_ident(row.get("from_assertion")) or "")
        if key:
            references_by_assertion.setdefault(key, []).append(row)
    open_gaps = [
        {
            "gap_key": str(row.get("gap_key") or row.get("key") or ""),
            "kind": row.get("kind"),
            "statement": row.get("statement"),
            "locator": _metadata(row.get("metadata")).get("locator"),
        }
        for row in gaps
        if str(row.get("status") or "open") == "open"
    ]

    representatives = _representatives(revisions)
    registry: dict[str, dict[str, Any]] = {}
    rows: list[MatrixRow] = []
    for assertion_key, assertion in sorted(_by_key(assertions).items()):
        if str(assertion.get("assertion_kind") or "requirement") != "requirement":
            # A supplier claim, a lab observation, a departure or a resolution
            # is evidence, never an obligation, so it has no governing row.
            continue
        revision = representatives.get(assertion_key)
        revision_key = str(_revision_ident(revision) or "")
        rows.append(
            _evaluate_requirement(
                profile=profile,
                assertion_key=assertion_key,
                assertion=assertion,
                revision=revision,
                revisions_by_key=revisions_by_key,
                evidence=evidence_by_revision.get(
                    revision_key,
                    evidence_by_revision.get(assertion_key, []),
                ),
                references=references_by_assertion.get(assertion_key, []),
                invocations=invocations,
                uninvoked=uninvoked,
                registry=registry,
                aliases=aliases,
            )
        )
    rows.sort(key=lambda item: item.sort_key())
    counts = {name: 0 for name in OUTCOMES}
    for matrix_row in rows:
        counts[matrix_row.outcome] += 1
    return {
        "outcome_counts": counts,
        "rows": [row.as_dict() for row in rows],
        "evidence_registry": [registry[key] for key in sorted(registry)],
        "editions": [invocation.as_dict() for invocation in invocations],
        "gaps": open_gaps,
    }


def _representatives(
    revisions: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """The revision that represents each assertion.

    A rejected revision never represents its assertion. Among the rest the
    approved one wins, then the highest revision number, and the revision key
    breaks the last tie, so a replay lists the same revision whatever order the
    rows arrive in.
    """
    representatives: dict[str, Mapping[str, Any]] = {}
    for row in revisions:
        assertion_key = str(_ident(row.get("assertion")) or "")
        if not assertion_key or _review_state(row) == "rejected":
            continue
        current = representatives.get(assertion_key)
        if current is None or _revision_rank(row) > _revision_rank(current):
            representatives[assertion_key] = row
    return representatives


def _revision_ident(record: Any) -> str | None:
    """A revision record's own id (never the assertion link it carries)."""
    if not isinstance(record, Mapping):
        return record if isinstance(record, str) else None
    for name in ("key", "id", "revision_key"):
        value = record.get(name)
        if isinstance(value, str) and value:
            return value
    return None


def _revision_rank(row: Mapping[str, Any]) -> tuple[int, int, str]:
    approved = 1 if _review_state(row) in GOVERNING_REVIEW_STATES else 0
    number = row.get("revision")
    return (
        approved,
        int(number) if isinstance(number, int) and not isinstance(number, bool) else 0,
        str(_ident(row) or ""),
    )


def _evaluate_requirement(
    *,
    profile: ApplicabilityProfile,
    assertion_key: str,
    assertion: Mapping[str, Any],
    revision: Mapping[str, Any] | None,
    revisions_by_key: Mapping[str, Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    references: Sequence[Mapping[str, Any]],
    invocations: Sequence[EditionInvocation],
    uninvoked: set[str],
    registry: dict[str, dict[str, Any]],
    aliases: frozenset[str],
) -> MatrixRow:
    """Evaluate one requirement: review state, conditions, editions, evidence."""
    reasons: list[dict[str, Any]] = []
    payload = _payload(assertion, revision)
    base = _position(payload)

    # 1. Review state. A candidate never governs, so its reasons are recorded
    #    first and the row is Undetermined whatever else holds.
    reasons.extend(_review_reasons(assertion, revision, revisions_by_key))

    # 2. Conditions the requirement prints or a reviewer stated.
    compared, condition_reasons = _conditions(
        payload, profile, base=base, aliases=aliases
    )
    reasons.extend(condition_reasons)
    triggers = [dict(item.trigger) for item in compared if item.trigger is not None]
    reasons.extend(_limit_reasons(profile, compared, payload))

    # 3. The editions the requirement depends on.
    edition_views, governing_editions, edition_reasons = _edition_reasons(
        payload=payload,
        references=references,
        invocations=invocations,
        uninvoked=uninvoked,
    )
    reasons.extend(edition_reasons)

    # 4. The evidence that supports it, and the editions its method names.
    evidence_views: list[dict[str, Any]] = []
    for row in evidence:
        evidence_views.append(_evidence_view(row))
        reasons.extend(_evidence_problems(row, invocations))
    reasons.extend(_method_edition_reasons(payload, uninvoked, invocations))
    if revision is not None and not evidence:
        reasons.append(
            _reason(
                "evidence_missing",
                "no evidence record in this scope cites the governing revision",
            )
        )

    locators = _unique_locators(
        [
            *(view["locator"] for view in evidence_views),
            *(item.condition.locator for item in compared),
            *(view.get("locator") for view in edition_views),
            base,
        ]
    )
    if not locators:
        reasons.append(
            _reason(
                "locator_missing",
                "no source locator identifies where the requirement was read",
            )
        )
    _register(registry, assertion_key, revision, evidence_views, governing_editions)
    return MatrixRow(
        outcome=_decide(reasons, compared, triggers),
        reasons=reasons,
        assertion=assertion,
        revision=revision,
        claim=_claim_view(assertion, revision, payload),
        conditions=compared,
        acceptance=_acceptance(payload, evidence_views),
        editions=_dedupe(edition_views),
        evidence=evidence_views,
        citations=[
            {
                "reference_key": str(_ident(reference) or ""),
                "relation": reference.get("relation"),
                "resolution": reference.get("resolution"),
                "target": reference.get("target_iri") or reference.get("target"),
                "locator": dict(reference.get("locator") or {}),
            }
            for reference in references
        ],
        locators=locators,
        triggers=_dedupe(triggers),
    )


def _review_reasons(
    assertion: Mapping[str, Any],
    revision: Mapping[str, Any] | None,
    revisions_by_key: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Why a requirement is not in a state that can govern."""
    reasons: list[dict[str, Any]] = []
    assertion_state = _review_state(assertion)
    if assertion_state not in GOVERNING_REVIEW_STATES:
        reasons.append(
            _reason(
                "candidate_assertion",
                f"the assertion is in review state {assertion_state!r}; only an "
                "approved requirement governs",
            )
        )
    if revision is None:
        reasons.append(
            _reason(
                "no_revision",
                "the requirement has no revision record that states its content",
            )
        )
    else:
        revision_state = _review_state(revision)
        if revision_state not in GOVERNING_REVIEW_STATES:
            reasons.append(
                _reason(
                    "candidate_revision",
                    f"the revision is in review state {revision_state!r}; only "
                    "an approved revision governs",
                )
            )
        superseded = revision.get("supersedes")
        if superseded and str(superseded) in revisions_by_key:
            reasons.append(
                _reason(
                    "revision_superseded",
                    "the revision supersedes an earlier one, so the corpus "
                    "states two content versions of this requirement",
                    superseded_revision=str(superseded),
                )
            )
    return reasons


def _conditions(
    payload: Mapping[str, Any],
    profile: ApplicabilityProfile,
    *,
    base: Mapping[str, Any] | None,
    aliases: frozenset[str],
) -> tuple[list[Comparison], list[dict[str, Any]]]:
    """Check every condition the requirement states against the profile.

    Returns the comparisons and the reasons they leave behind, so the row says
    in one place that a condition was unreadable, unknown, not comparable or a
    precedence nobody decided.
    """
    compared: list[Comparison] = []
    reasons: list[dict[str, Any]] = []
    for condition in conditions_from_claim(
        payload,
        locator=base,
        aliases=aliases,
        known=profile.values,
    ):
        parameter = condition.parameter
        if parameter == "precedence":
            reasons.append(
                _reason(
                    "precedence_unresolved",
                    "the source states which requirement wins, and this "
                    "evaluation cannot decide precedence without a reviewed "
                    "decision: " + (condition.raw or ""),
                    locator=dict(condition.locator or {}),
                )
            )
            continue
        if parameter in CONDITION_PARAMETERS:
            checked = (
                _compare_dimension(condition, profile)
                if parameter == "dimension"
                else compare_condition(
                    condition,
                    _profile_value(profile, parameter),
                    window=profile.window(parameter),
                    window_state=(
                        profile.window_state(parameter)
                        if condition.operator in _BOUND_OPERATORS
                        else None
                    ),
                )
            )
        elif profile.stated(parameter):
            # A parameter this module does not know, which the profile states,
            # is compared through the same vocabulary rules. A term is only
            # ever equal or different: as an unknown parameter nobody said how
            # it orders, so a bound on it is not comparable.
            checked = compare_condition(
                condition,
                profile.typed(parameter),
                orderable=False,
            )
        else:
            checked = Comparison(
                state="unresolved",
                parameter=parameter,
                operator=condition.operator,
                condition=condition,
                profile=None,
                reason="unresolved_condition_parameter",
                detail=(
                    "the requirement prints a condition this evaluation cannot "
                    "place on one of the profile's parameters: "
                    + (condition.raw or condition.value.raw or parameter)
                ),
            )
        compared.append(checked)
        if checked.state in ("unresolved", "unknown", "not_comparable"):
            reasons.append(
                _reason(
                    checked.reason,
                    checked.detail or checked.reason,
                    parameter=checked.parameter,
                )
            )
    return compared, reasons


def _same_dimension_kind(condition: Typed, stated: Typed) -> bool:
    """Whether two dimensions are of one kind (both sizes, both lengths).

    A nominal size (``DN16``) and a length (``16 mm``) are different
    dimensions, so they are never the same kind; two numbers of one dimension
    (both millimetres) or of one bare unit (both DN sizes) are.
    """
    if condition.kind != "number" or stated.kind != "number":
        return False
    if condition.dimension is None and stated.dimension is None:
        return condition.unit is not None and _same_unit(condition, stated)
    if condition.unit in _SIZE_UNITS or stated.note == "nominal size, not a unit":
        # A nominal size (``DN16``) is a size, not a length, whichever unit
        # the profile writes its own size in: a hose's nominal size is the
        # size, so ``DN8`` against ``16 mm`` is a decision about the part.
        return _same_unit(condition, stated) or (
            condition.unit in _SIZE_UNITS and stated.dimension in ("length", None)
        )
    if condition.dimension != stated.dimension:
        # A nominal size and a length are different dimensions, even when one
        # side is written in the other's unit: ``DN16`` names a size, not a
        # 16 mm hose.
        return False
    return _comparable(condition, stated)


def _compare_dimension(
    condition: RequirementCondition, profile: ApplicabilityProfile
) -> Comparison:
    """A dimension condition against the profile's dimension of its field.

    A condition that names its field compares with that field. One that names
    none compares with a profile that states exactly one dimension of its own;
    a profile whose only dimension is a nominal size is a different dimension,
    so a thread size is never checked against a hose length.
    """
    if condition.field_name:
        return compare_condition(
            condition, profile.dimension_value(condition.field_name)
        )
    own = profile.field_of("dimension")
    stated = profile.dimensions()
    same_kind = [
        typed for _, typed in stated if _same_dimension_kind(condition.value, typed)
    ]
    if len(same_kind) == 1:
        # The condition and the profile state one dimension of the same kind
        # (a nominal size each), so they are about the same dimension even
        # though the claim does not name the field.
        return compare_condition(condition, same_kind[0])
    if own is not None:
        # The profile states its dimension under a field, and a condition that
        # names none is about that one: a claim's footnote says ``DN16`` where
        # the drawing's table says the nominal size. The two are compared, and
        # a size that is not the part's dimension is reported as such.
        return compare_condition(condition, profile.dimension_value(own))
    if "dimension" in profile.values:
        return compare_condition(condition, profile_typed(profile.values["dimension"]))
    return Comparison(
        state="unresolved",
        parameter="dimension",
        operator=condition.operator,
        condition=condition,
        profile=None,
        reason="dimension_field_missing",
        detail=(
            "the requirement constrains a dimension without naming which one, "
            "and the profile states no dimension it can be compared with"
        ),
    )


def _profile_value(profile: ApplicabilityProfile, parameter: str) -> Typed | None:
    return profile.typed(parameter)


def _limit_reasons(
    profile: ApplicabilityProfile,
    compared: Sequence[Comparison],
    payload: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """What the requirement is read against but the profile does not record.

    A limit parameter (pressure, temperature) the requirement prints no
    condition for is still read against the part: a requirement was read from
    a part in a pressure class, and a part whose pressure nobody recorded has
    not been checked against it. A term parameter the requirement does not
    constrain (its material, its construction) is a property the requirement
    never asked about, so its absence excludes nothing: one part is made of one
    material.

    A requirement whose claim says its conditions were not all printed has not
    stated every condition it governs under.
    """
    constrained = {item.parameter for item in compared}
    reasons: list[dict[str, Any]] = []
    for parameter in sorted(LIMIT_PARAMETERS):
        if parameter in constrained:
            continue
        window_state = profile.window_state(parameter)
        if window_state == UNKNOWN:
            reasons.append(
                _reason(
                    "profile_unknown",
                    f"the profile states {parameter} as unknown",
                    parameter=parameter,
                )
            )
            continue
        if window_state == UNDETERMINED_VALUE:
            # The part's own range is the contingency: a requirement that does
            # not constrain this parameter is read against the values that are
            # known, and the row addresses the range it cannot settle rather
            # than claiming it was checked against a part nobody described.
            reasons.append(
                _reason(
                    "profile_range_unsettled",
                    f"the part's {parameter} range is a known contingency nobody "
                    "has settled",
                    parameter=parameter,
                )
            )
            continue
        state = profile.state(parameter)
        if state == UNKNOWN:
            reasons.append(
                _reason(
                    "profile_unknown",
                    f"the profile states {parameter} as unknown",
                    parameter=parameter,
                )
            )
        elif state == UNDETERMINED_VALUE:
            reasons.append(
                _reason(
                    "profile_undetermined",
                    f"the profile does not record {parameter}, which the "
                    "requirement is read against",
                    parameter=parameter,
                )
            )
    if payload.get("conditions_complete") is False:
        reasons.append(
            _reason(
                "conditions_incomplete",
                "the claim states that not every condition it governs under was "
                "printed, so its conditions are not the whole condition",
            )
        )
    return reasons


def _edition_reasons(
    *,
    payload: Mapping[str, Any],
    references: Sequence[Mapping[str, Any]],
    invocations: Sequence[EditionInvocation],
    uninvoked: set[str],
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """The editions a requirement depends on, and why one does not govern.

    Returns the edition views, the governing editions and the reasons. A
    requirement that was read from an edition nobody invoked, or that
    normatively cites one this corpus does not hold, does not invoke, or holds
    in several editions of one family, is undetermined: the text that governs
    it was never read.
    """
    views: list[dict[str, Any]] = []
    governing: list[str] = []
    reasons: list[dict[str, Any]] = []
    for invocation in invocations:
        governing.extend(str(item.get("designation")) for item in invocation.governing)
        views.append({"role": "invoked", **invocation.as_dict()})
    requirement_edition = payload.get("edition")
    if isinstance(requirement_edition, str) and requirement_edition.strip():
        name = " ".join(requirement_edition.split())
        matched_invocation = _matching_invocation(name, invocations)
        if (
            matched_invocation is None
            or matched_invocation.reason == "edition_not_held"
        ):
            views.append(
                {
                    "role": "requirement",
                    "edition": name,
                    "held": [],
                    "governing": [],
                    "reason": "edition_not_invoked",
                }
            )
            reasons.append(
                _reason(
                    "requirement_edition_not_invoked",
                    f"the requirement was read from {name!r}, which the profile "
                    "does not invoke or this corpus does not hold",
                    edition=name,
                )
            )
        elif matched_invocation.reason == "edition_ambiguous":
            views.append(
                {
                    "role": "requirement",
                    "edition": name,
                    "held": [dict(item) for item in matched_invocation.held],
                    "governing": [],
                    "reason": "edition_ambiguous",
                }
            )
            reasons.append(
                _reason(
                    "requirement_edition_ambiguous",
                    f"the requirement was read from {name!r} and the corpus holds "
                    "several editions of that family",
                    edition=name,
                )
            )
        else:
            governing.extend(
                str(item.get("designation")) for item in matched_invocation.governing
            )
    for reference in references:
        designation = _reference_designation(reference)
        if not designation:
            continue
        relation = str(reference.get("relation") or "unclassified")
        resolution = str(reference.get("resolution") or "resolved")
        entry: dict[str, Any] = {
            "role": "reference",
            "edition": designation,
            "relation": relation,
            "resolution": resolution,
            "reference_key": str(_ident(reference) or ""),
            "locator": dict(reference.get("locator") or {}),
            "held": [],
            "governing": [],
        }
        if relation != "normative":
            # Only a normative citation governs a requirement; an informative
            # or unclassified mention is recorded and decides nothing.
            views.append(entry)
            continue
        matched_invocation = _matching_invocation(designation, invocations)
        if resolution != "resolved":
            entry["reason"] = "edition_not_held"
            reasons.append(
                _reason(
                    "referenced_edition_missing",
                    f"the requirement normatively cites {designation}, which "
                    "this corpus does not hold",
                    edition=designation,
                    reference_key=entry["reference_key"],
                    locator=entry["locator"],
                )
            )
        elif normalise_term(designation) in uninvoked:
            entry["reason"] = "edition_not_invoked"
            reasons.append(
                _reason(
                    "referenced_edition_not_invoked",
                    f"the requirement normatively cites {designation}, which "
                    "the profile lists as deliberately not invoked",
                    edition=designation,
                    reference_key=entry["reference_key"],
                )
            )
        elif matched_invocation is None:
            entry["reason"] = "edition_not_invoked"
            reasons.append(
                _reason(
                    "referenced_edition_not_invoked",
                    f"the requirement normatively cites {designation}, which "
                    "the profile does not invoke",
                    edition=designation,
                    reference_key=entry["reference_key"],
                )
            )
        elif (
            matched_invocation.reason == "edition_not_held"
            and not matched_invocation.governing
        ):
            # The designation was invoked, but no edition of it is held in this
            # scope: the context the requirement cites was never read.
            entry["reason"] = "edition_not_held"
            reasons.append(
                _reason(
                    "referenced_edition_missing",
                    f"the requirement normatively cites {designation}, which "
                    "this corpus does not hold",
                    edition=designation,
                    reference_key=entry["reference_key"],
                    locator=entry["locator"],
                )
            )
        else:
            entry["held"] = [dict(item) for item in matched_invocation.held]
            entry["governing"] = [dict(item) for item in matched_invocation.governing]
            if matched_invocation.reason == "edition_ambiguous":
                entry["reason"] = "edition_ambiguous"
                reasons.append(
                    _reason(
                        "edition_ambiguous",
                        f"the requirement cites {designation} and the corpus "
                        "holds several editions of that family",
                        edition=designation,
                        revisions=[
                            item.get("designation") for item in matched_invocation.held
                        ],
                    )
                )
            else:
                governing.extend(
                    str(item.get("designation"))
                    for item in matched_invocation.governing
                )
        views.append(entry)
    return views, governing, reasons


def _matching_invocation(
    name: str, resolved: Mapping[str, EditionInvocation] | Sequence[EditionInvocation]
) -> EditionInvocation | None:
    """The invocation a name (designation, IRI or key) refers to, if any."""
    candidates = resolved.values() if isinstance(resolved, Mapping) else list(resolved)
    for invocation in candidates:
        if invocation.matches(name):
            return invocation
    return None


def _reference_designation(reference: Mapping[str, Any]) -> str | None:
    """The designation a reference row names, as written (an IRI or a key).

    The IRI is kept whole so a reference to ``urn:racn:ontology_edition/<key>``
    matches that edition record; only a printed designation is read as one.
    """
    from open_notebook.ontology import catalog

    for name in ("target_iri", "target"):
        value = reference.get(name)
        if not isinstance(value, str) or not value.strip():
            continue
        text = value.strip()
        if text.startswith("urn:"):
            return text
        parsed = catalog.parse_designation(text)
        if parsed is not None:
            return parsed.edition_designation or parsed.family_designation
        return text
    for name in ("designation", "target_key"):
        value = reference.get(name)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return None


def _evidence_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "evidence_key": str(_ident(row) or ""),
        "revision": str(row.get("revision") or ""),
        "source": str(row.get("source")) if row.get("source") else None,
        "asset": str(row.get("asset")) if row.get("asset") else None,
        "segment": str(row.get("segment")) if row.get("segment") else None,
        "passage": str(row.get("passage")) if row.get("passage") else None,
        "locator": dict(row.get("locator") or {}),
        "quote_sha256": row.get("quote_sha256"),
        "role": row.get("role"),
        "status": row.get("status"),
        "method_edition": row.get("method_edition"),
    }


def _evidence_problems(
    row: Mapping[str, Any],
    invocations: Sequence[EditionInvocation] = (),
) -> list[dict[str, Any]]:
    """Why an evidence record cannot support a governing row."""
    problems: list[dict[str, Any]] = []
    evidence_key = str(row.get("evidence_key") or _ident(row) or "")
    if not row.get("source"):
        problems.append(
            _reason(
                "evidence_unreadable",
                "the evidence record's Source no longer resolves",
                evidence_key=evidence_key,
            )
        )
    elif str(row.get("status") or "") == "stale":
        problems.append(
            _reason(
                "evidence_unreadable",
                "the evidence record is marked stale",
                evidence_key=evidence_key,
            )
        )
    if not row.get("revision"):
        problems.append(
            _reason(
                "evidence_unreadable",
                "the evidence record no longer resolves to its revision",
                evidence_key=evidence_key,
            )
        )
    if row.get("method_requires_edition") and not row.get("method_edition"):
        problems.append(
            _reason(
                "method_edition_missing",
                "the evidence cites a test method that states no edition",
                evidence_key=evidence_key,
            )
        )
    method_edition = row.get("method_edition")
    if isinstance(method_edition, str) and method_edition.strip():
        matched = _matching_invocation(method_edition, invocations)
        if matched is None or not matched.governing:
            problems.append(
                _reason(
                    "method_edition_not_held",
                    f"the evidence cites method edition {method_edition!r}, which "
                    "the profile does not invoke or this corpus does not hold",
                    evidence_key=evidence_key,
                    edition=method_edition,
                )
            )
    return problems


def _method_edition_reasons(
    payload: Mapping[str, Any],
    uninvoked: set[str],
    invocations: Sequence[EditionInvocation],
) -> list[dict[str, Any]]:
    """Why a requirement's stated verification-method edition cannot be read.

    A method is only comparable with another when both name the edition the
    test was run to: a method edition the profile does not invoke, or the
    corpus does not hold, leaves the row undetermined rather than comparing a
    test to a method nobody read.
    """
    test = payload.get("test")
    if not isinstance(test, Mapping):
        return []
    edition = test.get("edition") or test.get("method_edition")
    if not isinstance(edition, str) or not edition.strip():
        return []
    name = " ".join(edition.split())
    if normalise_term(name) in uninvoked:
        return [
            _reason(
                "method_edition_not_invoked",
                f"the requirement's verification method edition {name!r} is "
                "listed as deliberately not invoked",
                edition=name,
            )
        ]
    matched = _matching_invocation(name, invocations)
    if matched is None or not matched.governing:
        return [
            _reason(
                "method_edition_not_held",
                f"the requirement's verification method edition {name!r} is not "
                "invoked or not held by this corpus",
                edition=name,
            )
        ]
    return []


def _register(
    registry: dict[str, dict[str, Any]],
    assertion_key: str,
    revision: Mapping[str, Any] | None,
    evidence: Sequence[Mapping[str, Any]],
    editions: Sequence[str],
) -> None:
    """Record a requirement's rows in the evidence registry."""
    entry = registry.setdefault(
        assertion_key,
        {
            "assertion": assertion_key,
            "revisions": [],
            "evidence": [],
            "locators": [],
            "editions": [],
        },
    )
    revision_id = _ident(revision)
    if revision_id and revision_id not in entry["revisions"]:
        entry["revisions"].append(revision_id)
    known = {item["evidence_key"] for item in entry["evidence"]}
    for view in evidence:
        if view["evidence_key"] in known:
            continue
        known.add(view["evidence_key"])
        entry["evidence"].append(dict(view))
        if view["locator"] and view["locator"] not in entry["locators"]:
            entry["locators"].append(view["locator"])
    for edition in editions:
        if edition and edition not in entry["editions"]:
            entry["editions"].append(edition)
    entry["editions"].sort()


def _claim_view(
    assertion: Mapping[str, Any],
    revision: Mapping[str, Any] | None,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "statement": (revision or {}).get("statement")
        or assertion.get("object_literal")
        or assertion.get("label"),
        "edition": payload.get("edition"),
        "value": payload.get("value"),
        "comparator": payload.get("comparator"),
        "test": payload.get("test"),
        "kind": payload.get("kind") or assertion.get("assertion_kind"),
        "conditions_complete": payload.get("conditions_complete"),
        "notes": payload.get("notes") or [],
        "review_state": _review_state(assertion),
        "revision_review_state": _review_state(revision),
    }


def _acceptance(
    payload: Mapping[str, Any], evidence: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """What verifies the requirement: its method, conditions and criteria."""
    test = _metadata(payload.get("test"))
    methods: list[str] = []
    if isinstance(test.get("method"), str) and test["method"]:
        methods.append(test["method"])
    for view in evidence:
        method = view.get("method_edition")
        if isinstance(method, str) and method and method not in methods:
            methods.append(method)
    comparator = _metadata(payload.get("comparator"))
    value = _metadata(payload.get("value"))
    criteria: dict[str, Any] = {}
    if value:
        criteria = {
            "raw": value.get("raw"),
            "number": value.get("number"),
            "unit": value.get("unit"),
            "dimension": value.get("dimension"),
            "normalized": value.get("normalized"),
            "normalized_unit": value.get("normalized_unit"),
            "comparable": value.get("comparable"),
        }
    return {
        "acceptance_method": methods[0] if methods else None,
        "acceptance_methods": methods,
        "method_edition": test.get("edition") or test.get("method_edition"),
        "comparator": (
            {"kind": comparator.get("kind"), "raw": comparator.get("raw")}
            if comparator.get("known")
            else {"kind": "unclear", "known": False}
        ),
        "criteria": criteria,
        "test_conditions": [
            dict(item) if isinstance(item, Mapping) else item
            for item in test.get("conditions") or []
        ],
        "test_footnote": test.get("footnote"),
    }


def _unique_locators(items: Iterable[Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping) or not item:
            continue
        value = dict(item)
        if value not in found:
            found.append(value)
    return found


def _dedupe(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in items:
        if item not in found:
            found.append(item)
    return found


#: Reasons that leave a row undetermined whatever else holds.
_UNDETERMINED_CODES: frozenset[str] = frozenset(
    {
        "candidate_assertion",
        "candidate_revision",
        "no_revision",
        "revision_superseded",
        "condition_not_resolved",
        "unresolved_condition_parameter",
        "unresolved_condition_kind",
        "condition_unknown",
        "dimension_field_missing",
        "precedence_unresolved",
        "profile_missing",
        "profile_unknown",
        "profile_undetermined",
        "referenced_edition_missing",
        "referenced_edition_not_invoked",
        "requirement_edition_not_invoked",
        "requirement_edition_ambiguous",
        "edition_ambiguous",
        "evidence_missing",
        "evidence_unreadable",
        "method_edition_missing",
        "method_edition_not_held",
        "method_edition_not_invoked",
        "not_comparable",
        "conditions_incomplete",
        "locator_missing",
    }
)


def _decide(
    reasons: Sequence[Mapping[str, Any]],
    conditions: Sequence[Comparison],
    triggers: Sequence[Mapping[str, Any]],
) -> str:
    """A row's outcome from its reasons, its comparisons and its triggers.

    The order is the one a reviewer reasons in. A **reason** that leaves the
    row undecidable comes first: an unreviewed requirement, an unreadable
    condition, a governing edition nobody invoked, an unreadable unit. Then a
    **condition shown false** excludes, because nothing found later makes a
    false condition true. Then the part's **unsettled range**, which is a known
    contingency: the requirement's own conditions hold for the part as far as
    it is described, and settling the range either keeps the row or excludes
    every requirement it bounds. Then a condition that holds only for the
    range's known extent, which is the same contingency at a finer grain. Every
    remaining row applies.
    """
    del triggers
    if any(str(reason.get("code")) in _UNDETERMINED_CODES for reason in reasons):
        return UNDETERMINED
    if any(item.state == "false" for item in conditions):
        return EXCLUDED
    if any(
        str(reason.get("code")) == "profile_range_unsettled" for reason in reasons
    ) or any(item.state == "pending" for item in conditions):
        return CONDITIONAL
    return APPLIES


__all__ = (
    "ABSENCE_STATES",
    "APPLIES",
    "CONDITIONAL",
    "CONDITION_PARAMETERS",
    "DIMENSION_FIELD",
    "EXCLUDED",
    "GOVERNING_REVIEW_STATES",
    "LIMIT_PARAMETERS",
    "MATRIX_FORMAT",
    "OUTCOMES",
    "OUTCOME_ORDER",
    "PROFILE_FORMAT",
    "PROFILE_PARAMETERS",
    "RANGE_PARAMETERS",
    "UNDETERMINED",
    "UNDETERMINED_VALUE",
    "UNKNOWN",
    "UNRESOLVED",
    "ApplicabilityProfile",
    "Comparison",
    "EditionInvocation",
    "MatrixRow",
    "RequirementCondition",
    "Typed",
    "compare_condition",
    "conditions_from_claim",
    "evaluate_applicability",
    "test_conditions",
    "normalise_kind",
    "normalise_term",
    "parameter_of",
    "parse_profile",
    "resolve_editions",
    "typed_number",
)
