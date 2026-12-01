"""Typed engineering claims normalized from extracted statements (issue #20).

An extracted clause or table row is text. Turning it into something an
applicability matrix can reason about needs a small, explicit model, and that
model has to refuse to invent what the text does not say:

* **Values** — :func:`parse_value` reads a number and its unit and keeps a
  dash, an unknown, ``TBD``, ``N/A`` and zero as five different values. It
  converts only between units of one dimension (pressure, temperature,
  length, torque, time, mass flow, force); anything else is left as written
  with its own unit and flagged ``comparable: false``, never guessed.
* **Comparators** — :func:`parse_comparator` reads ``shall`` (a minimum, as
  engineering conventions use it), ``maximum``, ``min.``, ``not less than``,
  ``≤``, a range and the bare forms, and leaves what it cannot read as
  ``unclear``. A bare maximum without a comparator is never assumed.
* **Tests** — :func:`parse_test` reads the method designation and the test
  condition printed with a value (``at 120 °C for 1000 h``), and which
  footnote qualifies it. A value without a printed condition has none, and
  says so.
* **Applicability** — :func:`parse_applicability` reads a printed condition
  (``for DN16``, ``when the ambient temperature exceeds 40 °C``) and keeps
  what could not be parsed as an explicit unknown instead of dropping it.
* **Kinds** — a *requirement* states an obligation ("shall"); a *supplier
  claim* describes what a supplier says of its product; a *lab observation*
  records a measurement made; a *departure* records an approved deviation; an
  *engineering resolution* records the decision that settles one. The four
  latter kinds are evidence and never engineering obligations, and a claim
  about the document's own file is not a citation of another document.
* **Review** — a parsed claim is a candidate (:func:`candidate_assertion`),
  with ``review_state: unreviewed``, however confident the parse is. Nothing
  here approves an assertion.

:func:`normalize_claim` returns the position of every table cell together with
the whole row, so a reviewer can read the value in its row, its column, its
test condition, its unit and its footnote (issue #20 acceptance).

:func:`assertion_items` and :func:`evidence_item` stage the records a claim
produces. A claim's identity hashes the requirement text
only, so reformatting a Source keeps it; its revision identity hashes the
claim's semantic content and its evidence, so a changed limit, unit, test
condition, footnote, edition or quote becomes a new revision that a reviewer
must not mistake for the approved one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology import catalog
from open_notebook.ontology.models import (
    ASSERTION_KINDS,
    canonical_json,
    make_key,
    sha256_text,
)

#: A value as written: exactly one of these five shapes.
VALUE_KINDS: tuple[str, ...] = (
    "number",
    "dash",
    "unknown",
    "tbd",
    "not_applicable",
    "text",
)

_ZERO = re.compile(r"^[-+\u2212]?\s*0(?:[.,]0+)?$")
_TBD = re.compile(
    r"^(?:tbd|t\.b\.d\.?|to be (?:defined|determined|decided)|待定)$", re.I
)
_UNKNOWN = re.compile(r"^(?:unknown|unk\.|n/k|not known|不确定|未知|\?\?*)$", re.I)
_DASH = re.compile(r"^(?:[-\u2013\u2014\u2212]{1,3}|n/?a|not applicable|不适用)$", re.I)

#: Written units, by dimension, with the factor into the dimension's base
#: unit. Only units listed here convert; every spelling of one unit shares a
#: single entry, so ``Nm`` is never read as nanometres.
_UNITS: dict[str, dict[str, float]] = {
    "pressure": {
        "pa": 1.0,
        "kpa": 1e3,
        "mpa": 1e6,
        "hpa": 100.0,
        "bar": 1e5,
        "mbar": 100.0,
        "psi": 6894.757,
        "psia": 6894.757,
        "psig": 6894.757,
        "kpsi": 6.894757e6,
        "kgf/cm2": 98066.5,
        "kg/cm2": 98066.5,
        "n/mm2": 1e6,
    },
    "temperature": {
        "°c": 1.0,
        "c": 1.0,
        "degc": 1.0,
        "deg c": 1.0,
        "°f": 1.0,
        "f": 1.0,
        "degf": 1.0,
        "k": 1.0,
    },
    "length": {
        "nm": 1e-6,
        "µm": 1e-3,
        "um": 1e-3,
        "mm": 1.0,
        "cm": 10.0,
        "m": 1000.0,
        "in": 25.4,
        "inch": 25.4,
        '"': 25.4,
        "ft": 304.8,
    },
    "torque": {
        "n\u00b7m": 1.0,
        "n.m": 1.0,
        "n*m": 1.0,
        "kgfm": 9.80665,
        "kgf·m": 9.80665,
        "kgf.m": 9.80665,
        "lbfft": 1.35581795,
        "lbf·ft": 1.35581795,
        "lbf-ft": 1.35581795,
        "lbf in": 0.112984829,
        "lbf·in": 0.112984829,
    },
    "time": {
        "h": 1.0,
        "hr": 1.0,
        "hrs": 1.0,
        "hour": 1.0,
        "hours": 1.0,
        "min": 1.0 / 60.0,
        "mins": 1.0 / 60.0,
        "minute": 1.0 / 60.0,
        "minutes": 1.0 / 60.0,
        "s": 1.0 / 3600.0,
        "sec": 1.0 / 3600.0,
        "second": 1.0 / 3600.0,
        "seconds": 1.0 / 3600.0,
    },
    "mass_flow": {
        "g/min": 1.0,
        "g/h": 1.0 / 60.0,
        "kg/h": 1000.0 / 60.0,
        "kg/min": 1000.0,
        "l/min": 1.0,
        "l/h": 1.0 / 60.0,
        "ml/min": 1e-3,
        "cm3/min": 1e-3,
        "cc/min": 1e-3,
    },
    "force": {"n": 1.0, "kn": 1000.0, "mn": 1e6, "lbf": 4.4482216, "kgf": 9.80665},
    "ratio": {"%": 1.0, "percent": 100.0, "‰": 1.0},
    "volume": {
        "ml": 1.0,
        "l": 1000.0,
        "cm3": 1.0,
        "cc": 1.0,
        "m3": 1e6,
        "gal": 3785.41,
    },
    "speed": {"m/s": 1.0, "mm/s": 1.0, "km/h": 1.0, "rpm": 60.0},
    "angle": {"°": 1.0, "deg": 1.0, "rad": 57.2958},
}

#: The canonical unit a dimension converts into.
_BASE_UNIT: dict[str, str] = {
    "pressure": "kPa",
    "temperature": "°C",
    "length": "mm",
    "torque": "N·m",
    "time": "h",
    "mass_flow": "g/min",
    "force": "N",
    "ratio": "ratio",
    "volume": "mL",
    "speed": "m/s",
    "angle": "°",
}

_COMPARATORS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("range", re.compile(r"\bfrom\s+\S+\s+to\s+\S+|\bbetween\s+\S+\s+and\s+\S+", re.I)),
    (
        "max",
        re.compile(
            r"≤|⩽|<=|\bmaximum\b|\bmax\.?(?!\s*of\s*min)|\bnot\s+(?:more|greater)\s+than\b|\bat\s+most\b|\bup\s+to\b|\bshall\s+not\s+exceed\b|\bno\s+(?:more|greater)\s+than\b|\b(?:shall|must|may)\s+not\s+(?:leak|exceed)\s+(?:above|over|more\s+than)\b|\bnot\s+leak\s+(?:above|over)\b|\b不超过\b|\b不大于\b",
            re.I,
        ),
    ),
    (
        "min",
        re.compile(
            r"≥|⩾|>=|\bminimum\b|\bmin\.?(?!\s*/\s*max)|\bnot\s+(?:less|lower)\s+than\b|\bat\s+least\b|\bno\s+less\s+than\b|\bshall\s+(?:be\s+)?(?:withstand|resist|withstands|resists|tolerate|tolerates|handle|handles)\b|\b(?:must|shall)\s+(?:be\s+)?(?:capable\s+of|survive|sustain)\b|\b不低于\b|\b不小于\b|\b≥\b",
            re.I,
        ),
    ),
    (
        "target",
        re.compile(
            r"±|\btarget\b|\bnominal\b|\btypical\b|\btyp\.?(?![a-z])|\bapproximately\b|\bapprox\.?(?![a-z])",
            re.I,
        ),
    ),
    (
        "eq",
        re.compile(r"=|==|\bequal\s+to\b|\bexactly\b|\bshall\s+be\s+set\s+to\b", re.I),
    ),
)


def normalise_unit(unit: str | None) -> str:
    """The written unit, lowercased and compacted, for comparison."""
    if not unit:
        return ""
    text = " ".join(str(unit).strip().lower().split())
    # Only a space is not part of a unit: ``N·m`` keeps its middle dot, which
    # is what tells it from ``N`` and from the nanometre ``nm``.
    return text.replace("\u00a0", " ")


@lru_cache(maxsize=1)
def unit_alternation() -> str:
    """The written units as a regex, longest first so ``MPa`` beats ``Pa``."""
    units = {
        normalise_unit(unit) for units in _UNITS.values() for unit in units if unit
    }
    return "|".join(
        re.escape(unit) for unit in sorted(units, key=lambda item: (-len(item), item))
    )


_NUMBER = re.compile(
    r"(?P<sign>[-+\u2212])?"
    r"(?P<value>[0-9]+(?:[.,][0-9]+)?)"
    r"(?:\s*(?:±|\+/-)\s*(?P<tolerance>[0-9]+(?:[.,][0-9]+)?))?"
    r"(?P<unit>(?:\s*(?:" + unit_alternation() + r")))?"
    r"(?![/A-Za-z0-9])",
    re.I,
)


def _clean_number(text: str) -> str:
    return text.replace(",", ".").replace("\u2212", "-")


def _unit_for_dimension(unit: str | None, dimension: str) -> str | None:
    """The spelled unit a property's dimension confirms (``Torque (Nm)``).

    The same letters can name two units -- ``Nm`` is written for the
    nanometre and for the newton metre -- and only the property decides
    which one a table means. The unit is returned as its dimension spells it
    when the dimension lists it, and unchanged otherwise.
    """
    cleaned = normalise_unit(unit)
    # ``Nm`` is the written form of the newton metre; the nanometre writes
    # ``nm``, and only the property's dimension says which one a table means.
    spellings = {normalise_unit(name): name for name in _UNITS.get(dimension, {})}
    if cleaned in spellings:
        return spellings[cleaned]
    if cleaned == "nm" and dimension == "torque":
        return "n\u00b7m"
    return cleaned


def _dimension_unit(value: str | None) -> str:
    """The unit a column label (``Torque (Nm)``) or a bare unit names.

    Only a column label's bracket is read: the label's words describe the
    property, and must never become a unit.
    """
    if not value:
        return ""
    text = str(value)
    if "(" in text or "[" in text:
        # A column label's words describe the property ("Torque") and must
        # never become a unit; only its bracket names one.
        return normalise_unit(_column_unit(text) or "")
    return normalise_unit(text)


def _dimension_of(unit: str) -> str | None:
    cleaned = normalise_unit(unit)
    for dimension, units in _UNITS.items():
        if cleaned in {normalise_unit(item) for item in units}:
            return dimension
    return None


def _canonical_unit(unit: str) -> str | None:
    """The unit as a reader writes it (``°C``, ``N·m``), from the written form."""
    cleaned = normalise_unit(unit)
    for accepted in _ACCEPTED_SPELLINGS:
        if normalise_unit(accepted[0]) == cleaned:
            return accepted[1]
    return None


_ACCEPTED_SPELLINGS: tuple[tuple[str, str], ...] = (
    ("°c", "°C"),
    ("degc", "°C"),
    ("deg c", "°C"),
    ("c", "°C"),
    ("°f", "°F"),
    ("degf", "°F"),
    ("f", "°F"),
    ("k", "K"),
    ("mpa", "MPa"),
    ("kpa", "kPa"),
    ("pa", "Pa"),
    ("hpa", "hPa"),
    ("bar", "bar"),
    ("mbar", "mbar"),
    ("psi", "psi"),
    ("psia", "psia"),
    ("psig", "psig"),
    ("kgf/cm2", "kgf/cm²"),
    ("kg/cm2", "kg/cm²"),
    ("n/mm2", "N/mm²"),
    ("mm", "mm"),
    ("cm", "cm"),
    ("m", "m"),
    ("µm", "µm"),
    ("um", "µm"),
    ("nm", "nm"),
    ("in", "in"),
    ("inch", "in"),
    ('"', "in"),
    ("ft", "ft"),
    ("nm", "N·m"),
    ("n\u00b7m", "N\u00b7m"),
    ("n.m", "N·m"),
    ("n*m", "N·m"),
    ("kgf·m", "kgf·m"),
    ("kgf.m", "kgf·m"),
    ("lbf·ft", "lbf·ft"),
    ("lbf-ft", "lbf·ft"),
    ("lbf in", "lbf·in"),
    ("lbf·in", "lbf·in"),
    ("h", "h"),
    ("hr", "h"),
    ("hrs", "h"),
    ("hour", "h"),
    ("hours", "h"),
    ("min", "min"),
    ("mins", "min"),
    ("minute", "min"),
    ("minutes", "min"),
    ("s", "s"),
    ("sec", "s"),
    ("second", "s"),
    ("seconds", "s"),
    ("g/min", "g/min"),
    ("g/h", "g/h"),
    ("kg/h", "kg/h"),
    ("kg/min", "kg/min"),
    ("l/min", "L/min"),
    ("l/h", "L/h"),
    ("ml/min", "mL/min"),
    ("cm3/min", "cm³/min"),
    ("cc/min", "cm³/min"),
    ("n", "N"),
    ("kn", "kN"),
    ("mn", "MN"),
    ("lbf", "lbf"),
    ("kgf", "kgf"),
    ("%", "%"),
    ("percent", "%"),
    ("‰", "‰"),
    ("ml", "mL"),
    ("l", "L"),
    ("cm3", "cm³"),
    ("cc", "cm³"),
    ("m3", "m³"),
    ("gal", "gal"),
    ("m/s", "m/s"),
    ("mm/s", "mm/s"),
    ("km/h", "km/h"),
    ("rpm", "rpm"),
    ("°", "°"),
    ("deg", "°"),
    ("rad", "rad"),
    ("", ""),
    ("pcs", "pcs"),
    ("pc", "pcs"),
    ("x", "×"),
    ("cycles", "cycles"),
    ("cycle", "cycles"),
    ("times", "times"),
    ("turns", "turns"),
    ("个", "pcs"),
    ("次", "times"),
    ("件", "pcs"),
)


@dataclass(frozen=True)
class Value:
    """One value as written, and what it converts to when it can convert."""

    kind: str
    raw: str
    number: float | None = None
    unit: str | None = None
    dimension: str | None = None
    #: The value in the dimension's base unit, and that unit's name.
    normalized: float | None = None
    normalized_unit: str | None = None
    comparable: bool = False
    note: str | None = None
    #: A printed tolerance (``23 ± 2 °C``), kept as a number of the same unit.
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
            "comparable": self.comparable,
            "note": self.note,
            "tolerance": self.tolerance,
        }


def _special(text: str) -> Value | None:
    stripped = " ".join(str(text or "").split())
    if not stripped:
        return None
    if _TBD.match(stripped):
        return Value(kind="tbd", raw=stripped)
    if _UNKNOWN.match(stripped):
        return Value(kind="unknown", raw=stripped)
    if _DASH.match(stripped):
        return Value(kind="dash", raw=stripped)
    if _ZERO.match(stripped):
        return Value(kind="number", raw=stripped, number=0.0)
    return None


def parse_value(
    text: Any, *, unit: str | None = None, dimension: str | None = None
) -> Value | None:
    """The value one cell or phrase writes, or ``None`` when it writes none.

    A dash, ``unknown``, ``TBD``/``to be defined``, ``N/A`` and zero are five
    different results. ``unit`` supplies the unit of a table column when the
    cell writes only a number (``18`` under ``Torque (Nm)``). A written unit
    wins over the column's. A number converts into its dimension's base unit
    only when the dimension has one; otherwise it keeps its unit and is marked
    ``comparable: false``.
    """
    written = " ".join(str(text or "").split())
    if not written:
        return None
    special = _special(written)
    if special is not None:
        if special.number == 0.0 and unit:
            return _numeric(special.raw, 0.0, unit, dimension=dimension)
        return special
    match = _NUMBER.search(written.replace("\u00a0", " "))
    if not match:
        return None
    number_text = _clean_number(match.group("value"))
    if match.group("sign") in ("-", "\u2212"):
        number_text = "-" + number_text
    written_unit = normalise_unit(match.group("unit"))
    effective = written_unit or _dimension_unit(unit)
    value = _numeric(
        match.group(0).strip(),
        float(number_text),
        effective,
        written_unit=written_unit,
        dimension=dimension,
    )
    if match.group("tolerance"):
        tolerance = float(_clean_number(match.group("tolerance")))
        return replace(value, tolerance=tolerance)
    return value


def _numeric(
    raw: str,
    number: float,
    unit: str,
    *,
    written_unit: str | None = None,
    dimension: str | None = None,
) -> Value:
    """A number with its unit, converted when its dimension has a base unit.

    ``unit`` here is the effective unit: the one written beside the number,
    or the one its property supplied. ``dimension`` is what the property says
    the number is about; it disambiguates a unit like ``Nm`` that another
    dimension spells the same way, and never overrides a unit written beside
    the number.
    """
    effective: str = (
        normalise_unit(written_unit) if written_unit else normalise_unit(unit)
    )
    if dimension is not None and not written_unit:
        # The property decides the dimension its own unit is in, and the
        # spelling is then read through it (``Torque (Nm)`` is torque).
        effective = _unit_for_dimension(effective, dimension) or effective
    found = _dimension_of(effective)
    if found is None and dimension is not None:
        found = dimension
    if found is None:
        return Value(
            kind="number",
            raw=raw,
            number=number,
            unit=" ".join(effective.split()) or None,
            dimension=None,
            comparable=False,
        )
    canonical = _canonical_unit(effective) or effective
    if found == "dimensionless":
        return Value(
            kind="number",
            raw=raw,
            number=number,
            unit=None if canonical in ("×", "") else canonical,
            dimension=None,
            comparable=False,
        )
    converted = _convert(number, effective, found)
    return Value(
        kind="number",
        raw=raw,
        number=number,
        unit=canonical,
        dimension=found,
        normalized=None if converted is None else round(converted, 6),
        normalized_unit=_BASE_UNIT.get(found) if converted is not None else None,
        comparable=converted is not None,
        note=None if converted is not None else "unit not convertible",
    )


def _same_unit_text(raw: str, unit: str) -> bool:
    return normalise_unit(raw).endswith(unit)


def _convert(number: float, unit: str, dimension: str) -> float | None:
    cleaned = normalise_unit(unit)
    if dimension == "temperature":
        return _convert_temperature(number, cleaned)
    factors = {normalise_unit(key): value for key, value in _UNITS[dimension].items()}
    factor = factors.get(cleaned)
    if factor is None:
        return None
    return number * factor


def _convert_temperature(number: float, unit: str) -> float:
    if unit in ("°f", "f", "degf"):
        return (number - 32.0) * 5.0 / 9.0
    if unit == "k":
        return number - 273.15
    return number


@dataclass(frozen=True)
class Comparator:
    """The comparison a statement states, or that it states none."""

    kind: str
    raw: str | None = None

    @property
    def known(self) -> bool:
        return self.kind != "unclear"

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "raw": self.raw, "known": self.known}


def parse_comparator(text: Any) -> Comparator:
    """The comparator a statement prints.

    ``shall`` with a bare limit reads as a minimum, which is how engineering
    requirements use it (``shall withstand 120 °C``). A statement that only
    says ``shall be`` (``shall be 18 N·m``) states no comparator, and neither
    does a bare limit; both read ``unclear`` rather than assuming one.
    """
    sentence = " ".join(str(text or "").split())
    if not sentence:
        return Comparator("unclear")
    if re.search(r"\bbetween\b|\bfrom\s+\S+\s+to\s+\S+", sentence, re.I):
        return Comparator("range", "between")
    for kind, pattern in _COMPARATORS:
        if kind == "range":
            continue
        match = pattern.search(sentence)
        if match:
            return Comparator(kind, match.group(0))
    return Comparator("unclear")


#: A test condition printed with a value: ``at 120 °C``, ``for 1000 h``,
#: ``at 23 ± 2 °C and 50 % RH``, ``under 2 bar``.
_CONDITION = re.compile(
    r"\b(?P<kind>at|for|under|after|during|within|at\s+a\s+rate\s+of|"
    r"with|in|of)\s+"
    r"(?P<value>[-+\u2212]?[0-9]+(?:[.,][0-9]+)?(?:\s*(?:±|\+/-|/)\s*[0-9]+(?:[.,][0-9]+)?)?"
    r"(?:\s*(?:" + unit_alternation() + r"))?)",
    re.I,
)

_METHOD = re.compile(
    r"\b(?P<method>"
    r"(?:per|in accordance with|according to|as per|to)\s+"
    r"[A-Z][A-Za-z/]*(?:\s+J)?\s*[0-9]{2,5}[A-Za-z0-9\-:]*"
    r"|(?:test(?:ed)?\s+(?:method|per|to)):?\s*[A-Z][A-Za-z/]*\s*[0-9]{2,5}[A-Za-z0-9\-:]*"
    r")",
    re.I,
)

#: The qualifying phrases a table's footnotes use in this corpus.
_QUALIFIER = re.compile(
    r"(?P<kind>(?:^|[.;:]\s*)(?:only\s+)?for|\bwhen|\bonly when|\bunless|\bif|"
    r"\bapplicable (?:only )?to|\bnot applicable (?:to|for)|\bexcept (?:for|when))"
    r"(?P<rest>[^.;]{0,80})",
    re.I,
)

_FOOTNOTE_MARKER = re.compile(
    r"(?:(?<=\S)\^|(?<=[0-9\u00b0C%\)])(?P<sup>[¹²³⁴⁵⁶⁷⁸⁹]))(?P<n>[0-9]{0,2})"
)


def _superscripts(text: str) -> tuple[str, list[str]]:
    mapping = str.maketrans("¹²³⁴⁵⁶⁷⁸⁹", "123456789")
    found = [match.group(0).strip() for match in _FOOTNOTE_MARKER.finditer(text)]
    markers = [re.sub(r"[\^¹²³⁴⁵⁶⁷⁸⁹]", "", item).translate(mapping) for item in found]
    return text.translate(mapping), [item for item in markers if item]


@dataclass(frozen=True)
class TestCondition:
    """One printed condition of a value, and the footnote that qualifies it."""

    kind: str
    value: Value
    footnote: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "value": self.value.as_dict(),
            "footnote": self.footnote,
        }


@dataclass(frozen=True)
class TestMethod:
    """The method a statement names, and the conditions it prints with it."""

    method: str | None
    conditions: tuple[TestCondition, ...] = ()
    footnote: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "conditions": [item.as_dict() for item in self.conditions],
            "footnote": self.footnote,
        }


def parse_test(text: Any) -> TestMethod:
    """Read the test method and test conditions one statement prints.

    One condition requires two things: the statement names a method, or the
    condition is introduced by an explicit preposition (``at``, ``for``,
    ``under`` …). Running prose that happens to hold ``in 3 h`` is not a test
    condition. The marked footnote of the sentence is attached to the test,
    because a footnote is what qualifies a limit in a real table.
    """
    plain, markers = _superscripts(" ".join(str(text or "").split()))
    method_match = _METHOD.search(plain)
    method = method_match.group("method") if method_match else None
    conditions: list[TestCondition] = []
    for match in _CONDITION.finditer(plain):
        value = parse_value(match.group("value"))
        if value is None or value.kind != "number":
            continue
        kind = " ".join(match.group("kind").lower().split())
        if method is None and kind not in ("at", "for", "under", "during"):
            continue
        # ``of 120 °C`` describes the property, not a test condition: a
        # condition is a setting the test was run at (``at``, ``for``, …).
        if match.group("kind").lower() == "of":
            continue
        conditions.append(
            TestCondition(
                kind=kind, value=value, footnote=markers[0] if markers else None
            )
        )
    if method is None and not conditions:
        return TestMethod(method=None)
    return TestMethod(
        method=method,
        conditions=tuple(conditions),
        footnote=markers[0] if markers else None,
    )


# --------------------------------------------------------------------------
# Applicability


@dataclass(frozen=True)
class ApplicabilityCondition:
    """One printed applicability condition, or one that could not be read."""

    parameter: str
    operator: str
    value: Value | None = None
    raw: str | None = None
    resolved: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "parameter": self.parameter,
            "operator": self.operator,
            "value": self.value.as_dict() if self.value else None,
            "raw": self.raw,
            "resolved": self.resolved,
        }


_PARAMETERS: dict[str, tuple[str, ...]] = {
    "nominal_size": (
        "dn",
        "dn16",
        "size",
        "diameter",
        "nominal size",
        "公称通径",
        "管径",
    ),
    "ambient_temperature": ("ambient temperature", "ambient", "环境温度"),
    "material": ("material", "compound", "材料", "材质"),
    "application": ("application", "platform", "vehicle", "应用", "车型", "平台"),
    "construction": ("construction", "类型", "结构"),
    "fluid": ("fluid", "medium", "service fluid", "工质", "介质"),
    "part": ("part", "part number", "part no.", "零件号", "零件"),
    "pressure": ("pressure", "压力"),
    "temperature": ("temperature", "temp", "耐温", "温度"),
}

_APPLICABILITY = re.compile(
    r"\b(?P<kind>for|when|where|in cases where|unless|if|except for|except|only for|"
    r"applies to|applicable to)\b(?P<rest>[^,;.]{0,120})",
    re.I,
)
_DN = re.compile(r"\bDN\s*(?P<size>[0-9]{1,3})\b", re.I)
_OPERATORS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("range", re.compile(r"\bbetween\s+\S+\s+and\s+\S+|\bfrom\s+\S+\s+to\s+\S+", re.I)),
    (
        "max",
        re.compile(
            r"≤|<=|\bbelow\b|\bunder\b|\bless than\b|\bmaximum\b|\bmax\b|\bup to\b|\bnot more than\b|\bno greater than\b",
            re.I,
        ),
    ),
    (
        "min",
        re.compile(
            r"≥|>=|\babove\b|\bbeyond\b|\bgreater than\b|\bexceed(?:s|ing)?\b|\bminimum\b|\bmin\b|\bat least\b|\bnot less than\b|\bno less than\b",
            re.I,
        ),
    ),
    ("eq", re.compile(r"\b(?:is|of|=|equals?)\b", re.I)),
)


def _parameter_of(text: str) -> str | None:
    lowered = text.lower()
    for parameter in sorted(
        _PARAMETERS, key=lambda name: -max(len(word) for word in _PARAMETERS[name])
    ):
        for word in _PARAMETERS[parameter]:
            if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", lowered):
                return parameter
    return None


def parse_applicability(text: Any) -> tuple[ApplicabilityCondition, ...]:
    """Read the applicability conditions one statement prints.

    ``DN16`` in the scope of a row, ``when the ambient temperature exceeds
    40 °C`` and ``for DN8 and DN16`` (two conditions) are read. Phrases that
    open like a condition but state no parameter (``for example``, ``for
    reference``) are not conditions. A condition that names a parameter and an
    operator but whose value cannot be read is kept with ``resolved: false``,
    so a reviewer sees it instead of losing it.
    """
    source = " ".join(str(text or "").split())
    conditions: list[ApplicabilityCondition] = []
    for match in _APPLICABILITY.finditer(source):
        kind = match.group("kind").lower()
        rest = match.group("rest").strip()
        if not rest:
            continue
        for part in re.split(r"\s+and\s+(?=for\s+DN|DN\s*[0-9])", rest):
            segment = part.strip().rstrip(".")
            if not segment:
                continue
            lowered = f"{kind} {segment}".lower()
            if lowered.startswith(
                ("for example", "for reference", "for guidance", "for information")
            ):
                continue
            dn_match = _DN.search(segment)
            if dn_match and _parameter_of(segment) in (None, "nominal_size"):
                conditions.append(
                    ApplicabilityCondition(
                        parameter="nominal_size",
                        operator="eq",
                        value=Value(
                            kind="number",
                            raw=dn_match.group(0),
                            number=float(dn_match.group("size")),
                            unit="DN",
                            dimension=None,
                            comparable=False,
                            note="nominal size, not a unit",
                        ),
                        raw=dn_match.group(0),
                    )
                )
                continue
            operator = "unclear"
            for name, pattern in _OPERATORS:
                if pattern.search(segment):
                    operator = name
                    break
            parameter = _parameter_of(segment)
            if parameter == "nominal_size" or parameter is None:
                if parameter is None and re.search(
                    r"\b(?:example|reference|guidance|information|instance)\b",
                    segment,
                    re.I,
                ):
                    continue
            value = _condition_value(segment)
            conditions.append(
                ApplicabilityCondition(
                    parameter=parameter or "unknown",
                    operator=operator,
                    value=value,
                    raw=segment,
                    resolved=bool(
                        parameter and operator != "unclear" and value is not None
                    ),
                )
            )
    return tuple(conditions)


def _condition_value(segment: str) -> Value | None:
    return _first_value(segment, None)


# --------------------------------------------------------------------------
# Claims


@dataclass(frozen=True)
class Field:
    """One position of a table, a line or a label: a value and where it is."""

    name: str
    label: str | None
    value: str
    page: int | None = None
    table: str | None = None
    row: int | None = None
    column: str | None = None
    ordinal: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "value": self.value,
            "page": self.page,
            "table": self.table,
            "row": self.row,
            "column": self.column,
            "ordinal": self.ordinal,
        }


@dataclass(frozen=True)
class Claim:
    """One normalized statement: what it says, about what, under what evidence."""

    text: str
    kind: str
    knowledge_type: str
    subject: str
    predicate: str
    value: Value | None
    comparator: Comparator
    unit: str | None
    test: TestMethod
    conditions: tuple[ApplicabilityCondition, ...]
    fields: tuple[Field, ...]
    locator: dict[str, Any] = field(default_factory=dict)
    edition_designation: str | None = None
    conditions_complete: bool = True
    notes: tuple[str, ...] = ()

    @property
    def candidate(self) -> bool:
        """A parsed claim is a candidate: it never governs until reviewed."""
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "kind": self.kind,
            "knowledge_type": self.knowledge_type,
            "subject": self.subject,
            "predicate": self.predicate,
            "value": self.value.as_dict() if self.value else None,
            "comparator": self.comparator.as_dict(),
            "unit": self.unit,
            "test": self.test.as_dict(),
            "conditions": [item.as_dict() for item in self.conditions],
            "conditions_complete": self.conditions_complete,
            "fields": [item.as_dict() for item in self.fields],
            "locator": dict(self.locator),
            "edition_designation": self.edition_designation,
            "candidate": self.candidate,
            "notes": list(self.notes),
        }

    def semantic_content(self) -> dict[str, Any]:
        """What the claim asserts, apart from its wording and its position.

        A revision changes when this changes: a limit, a unit, a comparator,
        a test condition, a footnote, an applicability condition or an
        edition. The requirement text is kept as written, so a reworded
        requirement is a different claim.
        """
        return {
            "kind": self.kind,
            "knowledge_type": self.knowledge_type,
            "subject": self.subject,
            "predicate": self.predicate,
            "value": self.value.as_dict() if self.value else None,
            "comparator": self.comparator.as_dict(),
            "test": self.test.as_dict(),
            "conditions": [item.as_dict() for item in self.conditions],
            "conditions_complete": self.conditions_complete,
            "edition_designation": self.edition_designation,
        }


_KIND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "departure",
        re.compile(r"\b(?:deviation|departure|derogation)\b|\bwaiv(?:ed|er)\b", re.I),
    ),
    (
        "engineering_resolution",
        re.compile(
            r"\b(?:resolution|decided|decision|approved deviation|disposition)\b", re.I
        ),
    ),
    (
        "lab_observation",
        re.compile(r"\b(?:measured|observed|test result|reading|recorded)\b", re.I),
    ),
    (
        "supplier_property_claim",
        re.compile(
            r"\b(?:supplier|manufacturer|vendor|declares|declared|specifies? (?:its|a) "
            r"(?:product|hose)|data sheet|datasheet)\b",
            re.I,
        ),
    ),
)


def classify_claim_kind(text: str, *, kind: str | None = None) -> str:
    """A claim's kind: an obligation, a supplier claim, an observation, a resolution.

    Only a requirement states an engineering obligation. Everything else is
    evidence of some other kind, and an explicitly stated kind always wins
    over the wording.
    """
    if kind is not None:
        if kind not in ASSERTION_KINDS:
            raise InvalidInputError(f"Unknown assertion kind: {kind!r}")
        return kind
    for name, pattern in _KIND_PATTERNS:
        if pattern.search(text):
            return name
    return "requirement"


def knowledge_type_for(kind: str, *, explicit: str | None = None) -> str:
    if explicit is not None:
        return explicit
    return "requirement" if kind == "requirement" else "material"


def _field_lookup(fields: Sequence[Field], *names: str) -> Field | None:
    for name in names:
        for item in fields:
            if item.name == name or (item.label or "").lower() == name.lower():
                return item
    return None


def _position_of(locator: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: locator[key]
        for key in (
            "page",
            "printed_label",
            "clause",
            "table",
            "row",
            "row_label",
            "columns",
        )
        if locator.get(key) is not None
    }


def _predicate_for(fields: Sequence[Field], text: str) -> str:
    for name in ("property", "parameter", "requirement", "property_name"):
        found = _field_lookup(fields, name)
        if found and found.label:
            return _property_slug(found.label)
    columns = []
    for item in fields:
        if item.name == "cell" and item.label:
            columns.append(item.label)
    if len(columns) >= 2:
        return _property_slug(columns[1])
    words = re.findall(r"[A-Za-z][A-Za-z \-]{2,40}", " ".join(columns) or text)
    for word in words:
        lowered = word.lower()
        if any(
            token in lowered
            for token in (
                "torque",
                "pressure",
                "temperature",
                "burst",
                "tensile",
                "elongation",
                "flow",
                "leak",
                "hardness",
                "dimension",
            )
        ):
            return _property_slug(word)
    return "requirement"


def _property_slug(text: str) -> str:
    """A property name from a label: "Torque (Nm)" is ``torque``.

    Articles and most of a sentence describe nothing a property can be named
    after, so only the content words are kept (at most four, the last of
    them), and a leading variable ("The hose") is not the property.
    """
    cleaned = re.sub(r"\([^)]*\)", "", str(text)).strip().lower()
    words = [
        word
        for word in re.findall(r"[a-z0-9][a-z0-9\-]*", cleaned)
        if word not in _STOPWORDS
    ]
    if not words:
        return "requirement"
    slug = re.sub(r"[^a-z0-9]+", "_", "-".join(words[-4:])).strip("_")
    return slug or "requirement"


#: Words that start a sentence but describe no property of their own.
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "for",
        "per",
        "as",
        "in",
        "on",
        "at",
        "of",
        "and",
        "or",
        "when",
        "where",
        "if",
        "then",
        "all",
        "any",
        "each",
    }
)


def _subject_for(
    fields: Sequence[Field], text: str, *, subject: str | None, edition: str | None
) -> str:
    """What the claim is about: the edition, a catalogue record or the row.

    A row states its own subject (its label). A clause names the property it
    constrains ("temperature resistance"), taken from the words before the
    obligation rather than from the sentence's articles.
    """
    if subject:
        return subject
    row_label = _field_lookup(fields, "row_label")
    if row_label and row_label.value:
        stem = edition or "specification"
        return f"{stem}/row/{_property_slug(row_label.value)}"
    head = re.split(r"\b(?:shall|must|should|is|are|will|can|may)\b", text, maxsplit=1)[
        0
    ]
    slug = _property_slug(head)
    if slug == "requirement" and edition:
        # A statement that names no property (``… shall not leak above 2 bar``)
        # is about the document that states it, not a thing it never named.
        return edition
    return slug


#: A clause number that opens an extracted clause (``4.2.1.1 The hose …``).
_CLAUSE_LEAD = re.compile(
    r"^\s*(?P<clause>[0-9]{1,2}(?:\.[0-9]{1,3}){0,3})\s+(?=[A-Z\"])"
)


def strip_clause_lead(text: str) -> str:
    """A clause's statement without the clause number that opens it.

    The number stays in the locator; leaving it in the statement would make
    ``4.2`` its value and ``t`` its subject.
    """
    return _CLAUSE_LEAD.sub("", str(text or ""), count=1)


def normalize_claim(
    *,
    text: str,
    fields: Iterable[Any] | None = None,
    locator: Mapping[str, Any] | None = None,
    kind: str | None = None,
    knowledge_type: str | None = None,
    subject: str | None = None,
    edition_designation: str | None = None,
    unit: str | None = None,
    terminology: Mapping[str, str] | None = None,
    defaults: Mapping[str, Any] | None = None,
    conditions: Mapping[str, Any] | None = None,
    grade: str | None = None,
) -> Claim:
    """Normalize one extracted statement into a typed, located claim.

    ``fields`` are the table cells (:class:`Field`) or ``(label, value)``
    pairs that hold this statement; without cells for a column, the value's
    unit comes from ``unit`` or the column label (``Torque (Nm)``). A row
    whose column headers are ``<anything> (Nm)`` supplies the unit for every
    numeric cell under it. ``terminology`` maps a written label to a property
    name a reviewer agreed (``{"Torque (Nm)": "torque"}``, ``{"最高压力":
    "maximum_pressure"}``), without which a label is slugged as written.
    ``defaults`` names the profile (``application``, ``part``) that every
    statement of one import applies to.

    Metrics that no row supplies stay visibly absent: a claim read from a
    line of prose has no row, no column and no test condition unless the line
    prints one, and says so through ``conditions_complete`` and ``notes``.
    """
    fields_list = [
        item
        if isinstance(item, Field)
        else Field(name=str(item[0]), label=str(item[0]), value=str(item[1]))
        for item in (fields or ())
    ]
    locator_dict = dict(locator or {})
    written = " ".join(strip_clause_lead(text).split())
    if not written and fields_list:
        written = "; ".join(
            f"{item.label}: {item.value}" for item in fields_list if item.value
        )
    if not written:
        raise InvalidInputError("a claim needs a statement")
    terms = {_normalise_label(key): value for key, value in (terminology or {}).items()}
    resolved_fields = []
    for item in fields_list:
        label = terms.get(_normalise_label(item.label or ""), item.label)
        resolved_fields.append(
            Field(
                name=item.name,
                label=label,
                value=item.value,
                page=item.page or _page_of(locator_dict),
                table=item.table or locator_dict.get("table"),
                row=item.row if item.row is not None else locator_dict.get("row"),
                column=item.column,
                ordinal=item.ordinal,
            )
        )
    conditions_mapping = dict(conditions or {})
    claim_kind = classify_claim_kind(written, kind=kind)
    # The statement's own number is read first: it names the dimension the
    # claim is about, which is what disambiguates a column unit such as
    # ``Torque (Nm)`` against the nanometre ``nm``.
    stated = _first_value(_superscripts(written)[0], unit)
    value, value_field = _claim_value(resolved_fields, written, unit, claimed=stated)

    comparator = parse_comparator(written)
    if value_field is not None and value_field.label:
        column_comparator = parse_comparator(value_field.label)
        if not comparator.known and column_comparator.known:
            comparator = column_comparator
    test = parse_test(written)
    for item in resolved_fields:
        if item.label:
            footnote = re.search(
                r"(?:footnote|note)\s*:?\s*(?P<note>.+)$", item.label, re.I
            )
            if footnote and test.footnote is None:
                test = TestMethod(
                    method=test.method,
                    conditions=test.conditions,
                    footnote=footnote.group("note").strip(),
                )
    applicability = parse_applicability(written)
    applicability = (
        *applicability,
        *_stated_conditions(conditions_mapping, grade=grade),
    )
    # A bound ("not leak above 2 bar") is the requirement's own limit, not a
    # condition some other value applies under: only a stated test condition
    # (``at``, ``for``, …) carries a superlative.
    if not any(item.kind != "of" for item in test.conditions):
        applicability = tuple(
            item for item in applicability if "exceed" not in item.operator
        )
    if test.footnote:
        applicability = (*applicability, *_footnote_conditions(test.footnote))
    for item in resolved_fields:
        if item.label:
            applicability = (
                *applicability,
                *parse_applicability(f"{item.label} {item.value}"),
            )
    claim_conditions = _without_duplicate_conditions(applicability)

    predicate = _predicate_for(resolved_fields, written)
    terms_predicate = terms.get(_normalise_label(predicate))
    if terms_predicate:
        predicate = terms_predicate
    claim_subject = _subject_for(
        resolved_fields, written, subject=subject, edition=edition_designation
    )
    notes: list[str] = []
    conditions_complete = True
    if value is not None and value.kind == "number" and value.unit:
        if not any(
            item.kind == "for" for item in test.conditions
        ) and not _has_condition_value(written, value):
            conditions_complete = False
            notes.append("test_condition_not_printed")
        if not test.conditions:
            notes.append("no_test_condition")
    if test.footnote is None and re.search(r"[\^¹²³⁴⁵⁶⁷⁸⁹]", str(text or "")):
        notes.append("footnote_marker_without_note")
    if _field_lookup(resolved_fields, "row_label") is not None:
        column = _field_lookup(resolved_fields, "cell")
        if column is not None and column.label is None:
            notes.append("table_column_unlabelled")
    if (
        value is not None
        and value.kind == "number"
        and not value.comparable
        and value.unit
    ):
        notes.append("value_not_convertible")
    return Claim(
        text=written,
        kind=claim_kind,
        knowledge_type=knowledge_type_for(claim_kind, explicit=knowledge_type),
        subject=claim_subject,
        predicate=predicate,
        value=value,
        comparator=comparator,
        unit=(value.unit if value is not None else None) or unit,
        test=test,
        conditions=claim_conditions,
        fields=tuple(resolved_fields),
        locator=locator_dict,
        edition_designation=edition_designation,
        conditions_complete=conditions_complete,
        notes=tuple(dict.fromkeys(notes)),
    )


def _normalise_label(text: str) -> str:
    return " ".join(str(text or "").lower().replace("·", " ").replace(".", " ").split())


def _page_of(locator: Mapping[str, Any]) -> int | None:
    page = locator.get("page")
    return int(page) if isinstance(page, int) else None


def _stated_conditions(
    stated: Mapping[str, Any], *, grade: str | None = None
) -> tuple[ApplicabilityCondition, ...]:
    """The applicability a caller states about a claim it already knows.

    A supplier datasheet, a lab report or a legacy seed knows its grade,
    application or test setup before the text is read; those conditions take
    part in the claim's semantic content, so two grades of one product never
    collapse into one claim.
    """
    conditions: list[ApplicabilityCondition] = []
    if grade:
        conditions.append(
            ApplicabilityCondition(
                parameter="grade",
                operator="eq",
                value=Value(kind="text", raw=" ".join(str(grade).split())),
                raw=str(grade),
            )
        )
    for name in sorted(stated):
        if name == "grade" and grade:
            continue
        raw = stated[name]
        value = parse_value(raw) if isinstance(raw, (int, float)) else None
        if value is None and raw not in (None, ""):
            value = Value(kind="text", raw=" ".join(str(raw).split()))
        conditions.append(
            ApplicabilityCondition(
                parameter=str(name),
                operator="eq",
                value=value,
                raw=None if value is None else str(raw),
            )
        )
    return tuple(conditions)


def _footnote_conditions(note: str) -> tuple[ApplicabilityCondition, ...]:
    """What a footnote says qualifies the value it marks, as a condition.

    ``2  Only for DN16.`` is an applicability condition printed away from the
    value; keeping it with the value is what lets a reviewer see that the
    limit beside the marker applies to one size. A footnote is never
    dropped, and one whose phrase is neither a qualifier nor a test method
    stays as a note.
    """
    found: list[ApplicabilityCondition] = []
    for match in _QUALIFIER.finditer(note):
        kind = match.group("kind").strip().lstrip(".;:")
        phrase = f"{kind} {match.group('rest')}".strip()
        conditions = parse_applicability(phrase)
        if conditions:
            found.extend(conditions)
        else:
            found.append(
                ApplicabilityCondition(
                    parameter="unknown",
                    operator="unclear",
                    value=None,
                    raw=phrase,
                    resolved=False,
                )
            )
    test = parse_test(note)
    if test.method:
        found.append(
            ApplicabilityCondition(
                parameter="test_method",
                operator="eq",
                value=Value(kind="text", raw=test.method),
                raw=test.method,
            )
        )
    return tuple(found)


def _without_duplicate_conditions(
    conditions: Sequence[ApplicabilityCondition],
) -> tuple[ApplicabilityCondition, ...]:
    seen: set[str] = set()
    unique: list[ApplicabilityCondition] = []
    for item in conditions:
        key = canonical_json(item.as_dict())
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return tuple(unique)


def _has_condition_value(text: str, value: Value) -> bool:
    if value.raw and value.raw in text:
        return True
    return False


def _column_unit(label: str | None) -> str | None:
    if not label:
        return None
    match = re.search(
        r"[\(\[]\s*(?P<unit>" + unit_alternation() + r")\s*[\)\]]", label, re.I
    )
    return match.group("unit") if match else None


def _first_value(text: str, unit: str | None) -> Value | None:
    """The first value a phrase states, preferring the reading with a unit.

    "0.8 mm" is 0.8 millimetres; a reading that stops at "0.8" and treats the
    unit as the column's would lose the dimension. A unit-bearing reading is
    therefore used wherever one exists at the same position.
    """
    for match in _NUMBER.finditer(text):
        parsed = parse_value(match.group(0).strip(), unit=unit)
        if parsed is not None and parsed.kind == "number":
            return parsed
    special = _special(text)
    return special


#: A column label that names a physical quantity states which dimension its
#: unit is in: ``Torque (Nm)`` is torque, and ``Friction (N)`` is force.
_QUANTITY_DIMENSIONS: dict[re.Pattern[str], str] = {
    re.compile(r"\btorques?\b", re.I): "torque",
    re.compile(r"\b(?:pressure|pressures|stress|burst)\b", re.I): "pressure",
    re.compile(r"\b(?:temperature|temp)\b", re.I): "temperature",
    re.compile(r"\b(?:flow|flow\s*rate|leakage|leak\s*rate)\b", re.I): "mass_flow",
    re.compile(r"\b(?:force|load|tension|compression)\b", re.I): "force",
    re.compile(r"\b(?:time|duration)\b", re.I): "time",
    re.compile(r"\b(?:length|dimension|diameter|bore|width|height)\b", re.I): "length",
    re.compile(r"\b(?:speed|velocity)\b", re.I): "speed",
}


def _measurement_dimension(table_label: str | None) -> str | None:
    """The dimension a measurement column names (``Torque (Nm)``).

    A column that names a physical quantity states the dimension its unit is
    in, so a value read from it is read in that dimension rather than in
    whichever dimension spells the same letters first (``Nm`` is torque in
    ``Torque (Nm)`` and a nanometre elsewhere).
    """
    if not table_label:
        return None
    for pattern, dimension in _QUANTITY_DIMENSIONS.items():
        if pattern.search(table_label):
            return dimension
    return None


def _inside_spans(text: str, spans: Sequence[tuple[int, int]], source: str) -> bool:
    """True when ``text`` is stated only inside one of the statement's spans.

    A value read from a cell that repeats a test condition (``at 23 C`` in a
    "Test condition" column) is the condition, not the measurement, so it is
    not offered as the claim's own value.
    """
    needle = " ".join(str(text or "").split())
    if not needle:
        return False
    positions = [match.start() for match in re.finditer(re.escape(needle), source)]
    if not positions:
        return False
    return all(
        any(start <= position < end for start, end in spans) for position in positions
    )


def _claim_value(
    fields: Sequence[Field],
    text: str,
    unit: str | None,
    *,
    claimed: Value | None = None,
) -> tuple[Value | None, Field | None]:
    """The value a claim states, and the cell that states it."""
    explicit = _field_lookup(fields, "value", "limit", "requirement_value")
    if explicit is not None:
        return parse_value(
            explicit.value, unit=_column_unit(explicit.column) or unit
        ), explicit
    plain_written, _ = _superscripts(" ".join(str(text or "").split()))
    # A value inside a citation ("tested to ISO 1402:2019") is part of the
    # designation: it is read as a mention, never as this claim's limit.
    designation_spans = [
        match.span() for match in catalog.INLINE_DESIGNATION.finditer(plain_written)
    ]
    condition_spans = [
        match.span() for match in _CONDITION.finditer(plain_written)
    ] + designation_spans
    cell_fields = [
        item
        for item in fields
        if item.name == "cell"
        and not _inside_spans(item.value, condition_spans, plain_written)
    ]
    row_label_field = _field_lookup(fields, "row_label")
    if row_label_field is not None:
        cell_fields = [
            item
            for item in cell_fields
            if (item.label, item.value)
            != (row_label_field.label, row_label_field.value)
        ]
    candidates: list[tuple[Value, Field]] = []
    for item in cell_fields:
        column_unit = _column_unit(item.label)
        dimension = _measurement_dimension(item.label) if column_unit else None
        parsed = parse_value(item.value, unit=column_unit or unit, dimension=dimension)
        if parsed is not None and parsed.kind == "number":
            candidates.append((parsed, item))
    if candidates:
        # A row states its measurement in one column; when it states more,
        # the last one carries the limit in the corpus' tables.
        return candidates[-1]
    for match in _NUMBER.finditer(plain_written):
        if match.span() in [span for span in condition_spans]:
            continue
        if any(
            start <= match.start() and match.end() <= end
            for start, end in designation_spans
        ):
            continue
        parsed = parse_value(match.group(0).strip(), unit=unit)
        if parsed is not None and parsed.kind == "number":
            return parsed, None
    return _special(plain_written), None


# --------------------------------------------------------------------------
# Table rows


def fields_from_row(
    *,
    text: str,
    locator: Mapping[str, Any],
    columns: Sequence[str] | None = None,
    row_label: str | None = None,
    terminology: Mapping[str, str] | None = None,
) -> tuple[Field, ...]:
    """A table row as its cells, parsed from the extracted row text.

    The extractor writes a row as ``Size: DN8; Torque (Nm): 18``. Each cell
    carries the row's page, table, row number and a fresh column through every
    cell, so a value can be read without losing where it sat.
    """
    terms = {_normalise_label(key): value for key, value in (terminology or {}).items()}
    page = locator.get("page")
    table = locator.get("table")
    row = locator.get("row")
    labels = list(columns or locator.get("columns") or [])
    pairs: list[tuple[str, str]] = []
    for part in re.split(r";\s*", str(text or "")):
        if ":" not in part:
            continue
        label, _, value = part.partition(":")
        pairs.append((label.strip(), value.strip()))
    ordinal_base = int(locator.get("ordinal") or 0) * 100
    fields: list[Field] = []
    if row_label:
        fields.append(
            Field(
                name="row_label",
                label=labels[0] if labels else "row",
                value=row_label,
                page=page if isinstance(page, int) else None,
                table=table,
                row=row if isinstance(row, int) else None,
                ordinal=ordinal_base + 1 if ordinal_base else None,
            )
        )
    for index, (label, value) in enumerate(pairs):
        resolved = terms.get(_normalise_label(label), label)
        if (
            row_label
            and label.strip() == (labels[0] if labels else "")
            and value.strip() == row_label
        ):
            # The first column of a table labels the row; it is that row's
            # label, not a cell that measures something.
            continue
        fields.append(
            Field(
                name="cell",
                label=resolved,
                value=value,
                page=page if isinstance(page, int) else None,
                table=table,
                row=row if isinstance(row, int) else None,
                column=resolved,
                ordinal=(ordinal_base + index + 2) if ordinal_base else None,
            )
        )
    return tuple(fields)


# --------------------------------------------------------------------------
# Staged records


def claim_identity(*, corpus: str, edition_designation: str | None, text: str) -> str:
    """A claim's assertion key: its requirement text, independent of format.

    The identity deliberately excludes the value and the evidence, so a
    changed limit becomes a new revision of the same requirement rather than
    a new requirement, and reformatting the Source changes nothing.
    """
    return str(
        make_key(
            "ontology_assertion",
            corpus,
            edition_designation or "",
            " ".join(strip_clause_lead(text).split()),
        )
    )


#: A revision's identity carries the evidence an approval rests on.
EVIDENCE_REVISION = "evidence"
#: A revision's identity carries the citation instead, for a pipeline whose
#: evidence records are content-addressed already.
REPLICATION_REVISION = "replication"


def revision_key(
    *,
    corpus: str,
    assertion: str,
    revision: int,
    claim: Claim,
    evidence: Sequence[Mapping[str, Any]] = (),
    previous_revision_key: str | None = None,
    citation: str | None = None,
    revision_mode: str = EVIDENCE_REVISION,
) -> str:
    """A revision's key: the claim's semantic content and its evidence.

    Anything that could change what the requirement means or how it is proven
    takes part (payload, text and the evidence an approval rests on), so an
    approval cannot silently carry over to changed content. A caller whose
    evidence is content-addressed itself (its record's own key already covers
    the evidence) uses ``REPLICATION_REVISION`` and passes ``citation``, the
    one thing that tells two readings of the same text apart.
    """
    if revision_mode not in (EVIDENCE_REVISION, REPLICATION_REVISION):
        raise InvalidInputError(f"Unknown revision mode: {revision_mode!r}")
    payload = {
        "content": claim.semantic_content(),
        "text": claim.text,
        "evidence": sorted(
            (dict(item.get("locator") or {}), item.get("quote_sha256"))
            for item in evidence
        ),
        "supersedes": previous_revision_key,
        "citation": citation if revision_mode == REPLICATION_REVISION else None,
    }
    return str(
        make_key(
            "ontology_assertion_revision",
            corpus,
            assertion,
            int(revision),
            sha256_text(canonical_json(payload)),
        )
    )


def claim_payload(claim: Claim) -> dict[str, Any]:
    """The claim's typed content, as an assertion's and revision's metadata."""
    return {
        "value": claim.value.as_dict() if claim.value else None,
        "comparator": claim.comparator.as_dict(),
        "unit": claim.unit,
        "test": claim.test.as_dict(),
        "conditions": [item.as_dict() for item in claim.conditions],
        "conditions_complete": claim.conditions_complete,
        "fields": [item.as_dict() for item in claim.fields],
        "position": _position_of(claim.locator),
        "edition": claim.edition_designation,
        "kind": claim.kind,
        "candidate": True,
        "notes": list(claim.notes),
    }


def candidate_assertion(
    *,
    corpus: str,
    claim: Claim,
    review_state: str = "unreviewed",
) -> dict[str, Any]:
    """The ``ontology_assertion`` record for a claim.

    A parsed claim is always a candidate: it keeps ``review_state``
    ``unreviewed`` unless a caller records a decided state, and its metadata
    says it is a candidate, so nothing downstream can mistake a parse for a
    reviewed obligation.
    """
    if review_state == "approved":  # pragma: no cover - guarded by callers
        raise InvalidInputError("a parsed claim is a candidate; it cannot be approved")
    assertion = claim_identity(
        corpus=corpus,
        edition_designation=claim.edition_designation,
        text=claim.text,
    )
    return {
        "corpus": corpus,
        "assertion_key": assertion,
        "subject": claim.subject,
        "predicate": claim.predicate,
        "object_literal": claim.value.raw if claim.value is not None else claim.text,
        "knowledge_type": claim.knowledge_type,
        "label": claim.text[:200],
        "assertion_kind": claim.kind,
        "review_state": review_state,
        "metadata": claim_payload(claim),
    }


def assertion_items(
    *,
    corpus: str,
    claim: Claim,
    revision: int = 1,
    review_state: str = "unreviewed",
    evidence: Sequence[Mapping[str, Any]] = (),
    previous_revision_key: str | None = None,
    citation: str | None = None,
    revision_mode: str = EVIDENCE_REVISION,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """The assertion and revision records for a claim, and the revision key.

    ``evidence`` is the evidence records the claim will cite (their locators
    and quote digests), so the revision key covers what an approval rests
    on. When the claim's content changed, its revision goes back to review:
    a caller passes ``review_state`` ``unreviewed`` (the default) and no
    earlier approval is carried over.
    """
    assertion = candidate_assertion(
        corpus=corpus, claim=claim, review_state=_assertion_state(review_state)
    )
    assertion_key = assertion["assertion_key"]
    revision_id = revision_key(
        corpus=corpus,
        assertion=assertion_key,
        revision=revision,
        claim=claim,
        evidence=evidence,
        previous_revision_key=previous_revision_key,
        citation=citation,
        revision_mode=revision_mode,
    )
    revision_record: dict[str, Any] = {
        "corpus": corpus,
        "revision_key": revision_id,
        "assertion": assertion_key,
        "assertion_key": assertion_key,
        "revision": int(revision),
        "content_sha256": sha256_text(canonical_json(claim.semantic_content())),
        "statement": claim.text,
        "review_state": review_state,
        "review_state_source": "normalized",
        "metadata": claim_payload(claim),
    }
    if previous_revision_key:
        revision_record["supersedes"] = previous_revision_key
    return assertion, revision_record, revision_id


def _assertion_state(revision_state: str) -> str:
    return (
        "unreviewed"
        if revision_state not in ("in_review", "rejected")
        else revision_state
    )


def evidence_item(
    *,
    corpus: str,
    revision: str,
    claim: Claim,
    source: str | None = None,
    asset: str | None = None,
    segment: str | None = None,
    role: str = "supports",
) -> dict[str, Any]:
    """The ``ontology_evidence`` record a claim cites for its source position.

    The locator is the claim's own: the page, clause, table, row and footnote
    the value was read from, so the evidence opens exactly that place. The
    quote digest covers the statement text, so changed wording is a changed
    evidence record.
    """
    if not source:
        raise InvalidInputError("evidence needs the Source it was read from")
    locator = dict(claim.locator)
    evidence_id = make_key(
        "ontology_evidence",
        corpus,
        revision,
        source,
        locator,
        sha256_text(claim.text),
        role,
    )
    record: dict[str, Any] = {
        "corpus": corpus,
        "evidence_key": evidence_id,
        "revision": revision,
        "revision_key": revision,
        "source": source,
        "locator": locator,
        "quote_sha256": sha256_text(claim.text),
        "role": role,
    }
    if asset:
        record["asset"] = asset
    if segment:
        record["segment"] = segment
    return record


__all__ = (
    "EVIDENCE_REVISION",
    "REPLICATION_REVISION",
    "ApplicabilityCondition",
    "Claim",
    "Comparator",
    "Field",
    "TestMethod",
    "TestCondition",
    "VALUE_KINDS",
    "Value",
    "assertion_items",
    "candidate_assertion",
    "claim_identity",
    "claim_payload",
    "classify_claim_kind",
    "evidence_item",
    "fields_from_row",
    "knowledge_type_for",
    "normalise_unit",
    "normalize_claim",
    "parse_applicability",
    "parse_comparator",
    "parse_test",
    "parse_value",
    "revision_key",
)
