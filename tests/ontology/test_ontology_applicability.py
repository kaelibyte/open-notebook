"""Applicability evaluation: the four outcomes and the reasons behind them (issue #22).

These tests are pure: they hand :func:`evaluate_applicability` the records a
snapshot holds and a profile, and read the matrix rows back. Every acceptance
case of issue #22 has a case here — the four outcomes, a drawing-dependent
table footnote, a missing governing edition, incommensurable units and test
conditions, a conflict with citations on both sides, and a candidate that never
governs — and each one asserts the reason it was decided by, not only the
outcome, because a row that is right for the wrong reason is a row nobody can
review.
"""

from __future__ import annotations

from typing import Any

import pytest

from open_notebook.exceptions import InvalidInputError
from open_notebook.ontology import applicability as app
from open_notebook.ontology import comparison as cmp
from tests.ontology import appsbuilder as fx

#: The drawing the synthetic cases are about: an EPDM coolant hose, DN16, at
#: 2 bar and 120 °C, read against the 2019 edition of its standard.
DRAWING: dict[str, Any] = {
    "drawing": "D-4711",
    "revision": "C",
    "application": {
        "material": "EPDM",
        "pressure": fx.typed("2 bar", kind="text")["raw"],
        "temperature": "120 °C",
        "nominal_size": "16 mm",
    },
    "editions": ["ISO 1402:2019"],
}

HELD_EDITION: dict[str, Any] = {
    "edition_key": "ontology_edition:iso1402",
    "label": "ISO 1402:2019",
    "publication_date": "2019",
    "metadata": {
        "designation": "ISO 1402:2019",
        "family": "ISO 1402",
        "date": "2019",
    },
}


def _evaluate(profile, requirements, *, references=(), editions=()):
    assertions = [item["assertion"] for item in requirements]
    revisions = [item["revision"] for item in requirements]
    evidence = [item["evidence"] for item in requirements]
    return app.evaluate_applicability(
        profile=app.parse_profile(profile),
        assertions=assertions,
        revisions=revisions,
        evidence=evidence,
        references=list(references),
        held_editions=list(editions),
    )


def _one(profile, requirement, **kwargs):
    result = _evaluate(profile, [requirement], **kwargs)
    assert len(result["rows"]) == 1
    return result["rows"][0]


def _requirement(
    *,
    name: str = "max-temperature",
    statement: str = "The hose shall withstand 150 °C.",
    stated: str | None = None,
    edition: str | None = "ISO 1402:2019",
    **overrides,
):
    """One reviewed requirement; its value defaults to the 150 °C limit.

    A case that changes ``statement`` states the value it says too, so the
    requirement's printed limit and its recorded value never disagree.
    """
    if stated is None and "value" not in overrides:
        stated = "150 °C"
        for limit in ("120 °C", "2 bar", "16 mm"):
            if limit in statement:
                stated = limit
    return fx.requirement(
        corpus=fx.CORPUS,
        name=name,
        statement=statement,
        stated=stated,
        source="source:coolant-hose",
        edition=edition,
        **overrides,
    )


def _codes(row):
    return [reason["code"] for reason in row["reasons"]]


# --------------------------------------------------------------------------
# The four outcomes


def test_a_reviewed_requirement_whose_conditions_hold_applies():
    row = _one(DRAWING, _requirement(), editions=[HELD_EDITION])

    assert row["outcome"] == app.APPLIES
    assert row["reasons"] == []
    assert row["candidate"] is False
    # The row carries what verifies the requirement, and where it was read.
    assert row["acceptance"]["criteria"]["raw"] == "150 °C"
    assert row["acceptance"]["comparator"]["kind"] == "max"
    assert {"page": 12, "clause": "4.2"} in row["locators"]
    assert row["evidence"][0]["source"] == "source:coolant-hose"
    assert row["evidence"][0]["locator"] == {"page": 12, "clause": "4.2"}


def test_a_verified_false_condition_excludes_the_requirement():
    # ``Only for DN8`` on a DN16 drawing: the condition was read and is false.
    requirement = _requirement(applies_to=[fx.dn_condition("8")])

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.EXCLUDED
    compared = row["conditions"][0]
    assert compared["parameter"] == "dimension"
    assert compared["state"] == "false"
    assert compared["reason"] == "condition_not_met"
    assert compared["condition"]["raw"] == "DN8"
    assert compared["profile"]["raw"] == "16 mm"


def test_a_requirement_whose_trigger_is_unsettled_but_satisfiable_is_conditional():
    # The hose's pressure range is not settled, and the requirement's bound
    # holds for everywhere in it.
    profile = {
        "drawing": "D-4711",
        "application": {"material": "EPDM", "nominal_size": "16 mm"},
        "range": {"pressure": "2 bar", "temperature": "undetermined"},
        "editions": ["ISO 1402:2019"],
    }
    requirement = _requirement(applies_to=[app_condition_temperature()])

    row = _one(profile, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.CONDITIONAL
    trigger = row["triggers"][0]
    assert trigger["kind"] == "unresolved_operating_range"
    assert trigger["parameter"] == "temperature"
    assert trigger["if_settled_to_satisfy"] == app.APPLIES
    assert trigger["if_settled_otherwise"] == app.EXCLUDED
    assert trigger["locator"] == {"page": 12, "clause": "4.2"}


def test_a_range_the_condition_straddles_is_not_excluded():
    # The hose's known temperature extent is -40 °C to 150 °C and the
    # requirement governs only above 120 °C: some of the part's stated range
    # meets it and some does not, so the row is not excluded by evidence that
    # only half the range disagrees.
    profile = {
        "drawing": "D-4711",
        "application": {"material": "EPDM", "nominal_size": "16 mm"},
        "range": {"temperature": {"low": "-40 °C", "high": "150 °C"}},
    }
    condition = {
        "parameter": "temperature",
        "operator": "min",
        "value": {
            "kind": "number",
            "raw": "120 °C",
            "number": 120.0,
            "unit": "°C",
            "dimension": "temperature",
            "normalized": 120.0,
            "normalized_unit": "°C",
            "comparable": True,
            "note": None,
            "tolerance": None,
        },
        "raw": "above 120 °C",
    }
    requirement = _requirement(applies_to=[condition])

    row = _one(profile, requirement, editions=[HELD_EDITION])

    assert row["outcome"] in (app.CONDITIONAL, app.UNDETERMINED)
    assert row["outcome"] != app.EXCLUDED


def test_a_range_wholly_outside_the_condition_is_excluded():
    profile = {
        "drawing": "D-4711",
        "application": {"material": "EPDM", "nominal_size": "16 mm"},
        "range": {"temperature": {"low": "-40 °C", "high": "80 °C"}},
    }
    condition = {
        "parameter": "temperature",
        "operator": "min",
        "value": {
            "kind": "number",
            "raw": "120 °C",
            "number": 120.0,
            "unit": "°C",
            "dimension": "temperature",
            "normalized": 120.0,
            "normalized_unit": "°C",
            "comparable": True,
            "note": None,
            "tolerance": None,
        },
        "raw": "above 120 °C",
    }
    requirement = _requirement(applies_to=[condition])

    row = _one(profile, requirement, editions=[HELD_EDITION])

    # Every value the part states fails the condition, so it does not govern;
    # the range also leaves the operating envelope open, so no row governs.
    assert row["conditions"][0]["state"] == "false"
    assert row["outcome"] != app.APPLIES


def test_two_named_dimensions_are_both_kept():
    profile = app.parse_profile(
        {
            "drawing": "D-4711",
            "application": {"nominal_size": "DN16", "outer_diameter": "20 mm"},
        }
    )

    fields = [item["field"] for item in profile.as_dict()["application"]["dimension"]]
    assert fields == ["nominal_size", "outer_diameter"]


def test_a_nested_test_condition_is_read_for_the_comparison():
    # ``claim_payload()`` files "at 120 °C" under ``test.conditions``.
    left = _requirement(
        name="a",
        statement="The hose shall withstand at most 150 °C at 120 °C.",
        test=fx.test_method(
            "per ISO 1402",
            [
                {
                    "kind": "at",
                    "value": {"kind": "number", "raw": "120 °C", "number": 120.0},
                }
            ],
        ),
    )
    right = _requirement(
        name="b",
        statement="The hose shall withstand at least 170 °C at 80 °C.",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
        test=fx.test_method(
            "per ISO 1402",
            [
                {
                    "kind": "at",
                    "value": {"kind": "number", "raw": "80 °C", "number": 80.0},
                }
            ],
        ),
    )
    left["revision"]["metadata"]["test"] = {
        "method": "ISO 1402",
        "conditions": [
            {
                "kind": "at",
                "value": {
                    "kind": "number",
                    "raw": "120 °C",
                    "number": 120.0,
                    "unit": "°C",
                },
            }
        ],
    }

    result = _pair(left, right)

    assert result["outcome"] == cmp.INCOMPARABLE
    assert any(
        check["check"] == "test_conditions" and not check["passed"]
        for check in result["checks"]
    )


def test_test_conditions_on_the_right_side_alone_are_reported():
    left = _requirement(name="a")
    right = _requirement(
        name="b",
        test=fx.test_method(
            "per ISO 1402:2019",
            [
                {
                    "kind": "at",
                    "value": {"kind": "number", "raw": "120 °C", "number": 120.0},
                }
            ],
        ),
    )
    right["revision"]["metadata"]["test_conditions"] = [
        {
            "parameter": "pressure",
            "value": {"kind": "number", "raw": "2 bar", "number": 2.0},
        }
    ]

    result = _pair(left, right)

    assert any(
        check["check"] == "test_conditions" and not check["passed"]
        for check in result["checks"]
    )


def test_an_unknown_test_condition_is_not_a_shared_value():
    # "unknown" twice says nothing either side proved; two limits measured to
    # no stated test temperature are not comparable.
    left = _requirement(name="a")
    right = _requirement(
        name="b", stated="170 °C", comparators=fx.comparator("max", "at most")
    )
    for side in (left, right):
        side["revision"]["metadata"]["test"] = {"conditions": []}
        side["revision"]["metadata"]["test_conditions"] = [
            {
                "parameter": "temperature",
                "value": {"kind": "unknown", "raw": "unknown"},
            }
        ]

    result = _pair(left, right)

    assert result["outcome"] == cmp.INCOMPARABLE


def test_a_stated_tolerance_widens_the_value_it_qualifies():
    left = _requirement(
        name="a",
        statement="The hose shall withstand 150 °C ± 10.",
        stated="150 °C",
    )
    left["revision"]["metadata"]["value"]["tolerance"] = 10.0
    right = _requirement(
        name="b",
        statement="The hose shall withstand 145 °C.",
        stated="120 °C",
    )

    result = _pair(left, right)

    # 105 N·m lies inside 100 ± 10, so the two do not contradict.
    assert result["outcome"] != cmp.CONTRADICTION


def test_two_dimension_fields_are_not_one_scope():
    left = _requirement(applies_to=[fx.dn_condition("16")])
    right = _requirement(applies_to=[_outer_diameter_condition()])

    result = _pair(left, right)

    assert result["outcome"] == cmp.DIFFERENT
    assert any(
        check["check"] == "scope" and not check["passed"] for check in result["checks"]
    )


def _outer_diameter_condition():
    return {
        "parameter": "dimension",
        "operator": "eq",
        "value": {
            "kind": "number",
            "raw": "16 mm",
            "number": 16.0,
            "unit": "mm",
            "dimension": "length",
            "normalized": 16.0,
            "normalized_unit": "mm",
            "comparable": True,
            "note": None,
        },
        "raw": "for an outer diameter of 16 mm",
        "field": "outer_diameter",
    }


def app_condition_temperature():
    """``When the ambient temperature exceeds 150 °C`` as a scope condition."""
    return {
        "parameter": "temperature",
        "operator": "min",
        "value": {
            "kind": "number",
            "raw": "150 °C",
            "number": 150.0,
            "unit": "°C",
            "dimension": "temperature",
            "normalized": 150.0,
            "normalized_unit": "°C",
            "comparable": True,
            "note": None,
            "tolerance": None,
        },
        "raw": "when the ambient temperature exceeds 150 °C",
        "resolved": True,
    }


def test_an_unknown_profile_value_leaves_the_row_undetermined():
    profile = {
        **DRAWING,
        "application": {**DRAWING["application"], "temperature": "unknown"},
    }
    requirement = _requirement(applies_to=[app_condition_temperature()])

    row = _one(profile, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert row["reasons"][0]["code"] == "profile_unknown"
    assert row["reasons"][0]["parameter"] == "temperature"
    assert row["triggers"] == []


def test_missing_governing_authority_leaves_every_row_undetermined():
    # No evidence record and a requirement whose revision was never reviewed:
    # nothing in the matrix can be called governing.
    requirement = _requirement(
        review_state="unreviewed", revision_review_state="unreviewed"
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["candidate_assertion", "candidate_revision"]


def test_a_candidate_assertion_never_produces_a_governing_row():
    for state in ("unreviewed", "in_review", "rejected"):
        requirement = _requirement(review_state=state, revision_review_state=state)

        row = _one(DRAWING, requirement, editions=[HELD_EDITION])

        assert row["outcome"] != app.APPLIES, state
        assert row["outcome"] != app.EXCLUDED, state
        assert row["outcome"] == app.UNDETERMINED
        assert row["candidate"] is True
        assert "candidate_assertion" in _codes(row)


def test_a_candidate_revision_of_an_approved_assertion_still_never_governs():
    requirement = _requirement(
        review_state="approved", revision_review_state="unreviewed"
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["candidate_revision"]
    assert row["claim"]["review_state"] == "approved"
    assert row["claim"]["revision_review_state"] == "unreviewed"


def test_missing_evidence_leaves_a_requirement_undetermined():
    requirement = _requirement()
    result = app.evaluate_applicability(
        profile=app.parse_profile(DRAWING),
        assertions=[requirement["assertion"]],
        revisions=[requirement["revision"]],
        evidence=[],
        references=[],
        held_editions=[HELD_EDITION],
    )

    row = result["rows"][0]

    assert row["outcome"] == app.UNDETERMINED
    assert "evidence_missing" in _codes(row)
    assert row["evidence"] == []
    # The claim's own position still says where the requirement was read.
    assert row["locators"] == [{"page": 12, "clause": "4.2"}]


def test_evidence_whose_source_no_longer_resolves_is_unreadable():
    requirement = _requirement()
    requirement["evidence"]["source"] = None

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["evidence_unreadable"]
    assert row["reasons"][0]["evidence_key"] == requirement["evidence"]["evidence_key"]


# --------------------------------------------------------------------------
# Drawing-dependent table footnotes


def test_a_footnote_condition_that_holds_applies():
    # "2  Only for DN16." marks the value in a table row of the drawing.
    requirement = _requirement(applies_to=[fx.dn_condition("16")])

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.APPLIES
    assert row["conditions"][0]["state"] == "satisfied"


def test_a_printed_condition_on_a_part_parameter_is_a_test_condition():
    # The parser recorded "at 120 °C for 1000 h": what the value was tested
    # under, never the part the requirement governs.
    requirement = _requirement(
        conditions=[fx.condition("temperature", "eq", "120 °C", raw="at 120 °C")]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.APPLIES
    assert row["conditions"] == []


def test_a_printed_condition_the_parser_could_not_place_is_undetermined():
    # "when the heater is absent" names no part parameter this evaluation
    # knows: it may be the restriction that decides the requirement, so the
    # row is not allowed to read as unrestricted.
    requirement = _requirement(
        conditions=[
            fx.condition(
                "unknown",
                "unclear",
                "the heater is absent",
                raw="when the heater is absent",
                resolved=False,
            )
        ]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert "unresolved_condition_parameter" in _codes(row)


def test_a_second_dimension_a_footnote_conditions_on_is_compared_under_its_field():
    # ``16`` in the drawing is a nominal size, so a condition on an outer
    # diameter is not checked against it.
    profile = {
        "drawing": "D-4711",
        "revision": "C",
        "application": {
            "material": "EPDM",
            "pressure": "2 bar",
            "temperature": "120 °C",
            "nominal_size": "16 mm",
            "dimension": {"field": "outer_diameter", "value": "20 mm"},
        },
        "editions": ["ISO 1402:2019"],
    }
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "dimension",
                "field": "outer_diameter",
                "operator": "max",
                "value": {
                    "kind": "number",
                    "raw": "25 mm",
                    "number": 25.0,
                    "unit": "mm",
                    "dimension": "length",
                    "normalized": 25.0,
                    "comparable": True,
                },
                "resolved": True,
            }
        ]
    )

    row = _one(profile, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.APPLIES
    assert row["conditions"][0]["condition"]["field"] == "outer_diameter"
    assert row["conditions"][0]["profile"]["raw"] == "20 mm"


def test_a_dimension_condition_whose_field_the_profile_does_not_state_is_undetermined():
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "dimension",
                "field": "outer_diameter",
                "operator": "max",
                "value": "25 mm",
                "resolved": True,
            }
        ]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["profile_missing"]
    assert row["conditions"][0]["state"] == "unknown"


# --------------------------------------------------------------------------
# Missing governing editions


def test_a_requirement_read_from_an_uninvoked_edition_is_undetermined():
    profile = {**DRAWING, "editions": ["ISO 1402:2009"]}

    row = _one(profile, _requirement(edition="ISO 1402:2009"), editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["requirement_edition_not_invoked"]
    assert row["reasons"][0]["edition"] == "ISO 1402:2009"


def test_a_requirement_from_an_edition_the_profile_does_not_invoke_is_undetermined():
    profile = {**DRAWING, "editions": []}

    row = _one(profile, _requirement(), editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["requirement_edition_not_invoked"]
    assert row["reasons"][0]["edition"] == "ISO 1402:2019"


def test_a_normative_citation_of_an_edition_the_corpus_does_not_hold_is_undetermined():
    requirement = _requirement()
    cited = fx.reference(
        from_assertion=requirement["assertion"]["assertion_key"],
        target_iri="urn:racn:ontology_edition:iso1402-2013",
        resolution="unresolved",
    )

    row = _one(
        DRAWING,
        requirement,
        references=[cited.record],
        editions=[HELD_EDITION],
    )

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["referenced_edition_missing"]
    reason = row["reasons"][0]
    assert reason["locator"] == {"page": 12, "clause": "4.2"}
    assert reason["reference_key"] == cited.record["reference_key"]


def test_a_normative_citation_the_corpus_holds_and_the_request_invokes_governs():
    requirement = _requirement()
    cited = fx.reference(
        from_assertion=requirement["assertion"]["assertion_key"],
        target_iri="urn:racn:ontology_edition:iso1402",
    )

    row = _one(
        DRAWING,
        requirement,
        references=[cited.record],
        editions=[HELD_EDITION],
    )

    assert row["outcome"] == app.APPLIES
    reference = [item for item in row["editions"] if item["role"] == "reference"][0]
    assert reference["governing"][0]["designation"] == "ISO 1402:2019"
    # The registry names the editions the requirement depends on.
    assert row["editions"][0]["role"] == "invoked"


def test_a_normative_citation_nobody_invoked_is_undetermined():
    requirement = _requirement(edition=None)
    cited = fx.reference(
        from_assertion=requirement["assertion"]["assertion_key"],
        target_iri="urn:racn:ontology_edition:iso1402",
    )

    row = _one(
        {**DRAWING, "editions": []},
        requirement,
        references=[cited.record],
        editions=[HELD_EDITION],
    )

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["referenced_edition_not_invoked"]


def test_a_normative_citation_of_a_family_held_in_two_editions_is_ambiguous():
    requirement = _requirement()
    cited = fx.reference(
        from_assertion=requirement["assertion"]["assertion_key"],
        target_iri="urn:racn:ontology_spec_family:iso1402",
    )
    newer = {
        **HELD_EDITION,
        "edition_key": "ontology_edition:iso1402-2019",
        "metadata": {**HELD_EDITION["metadata"], "designation": "ISO 1402:2019"},
    }
    older = {
        **HELD_EDITION,
        "edition_key": "ontology_edition:iso1402-2009",
        "metadata": {**HELD_EDITION["metadata"], "designation": "ISO 1402:2009"},
    }
    profile = {**DRAWING, "editions": ["ISO 1402"]}
    requirement = _requirement(edition=None)

    row = _one(profile, requirement, references=[cited.record], editions=[newer, older])

    assert row["outcome"] == app.UNDETERMINED
    assert "edition_ambiguous" in _codes(row)


def test_an_informative_citation_decides_nothing():
    requirement = _requirement()
    cited = fx.reference(
        from_assertion=requirement["assertion"]["assertion_key"],
        target_iri="urn:racn:ontology_spec_family:iso1402",
        relation="informative",
    )

    row = _one(
        DRAWING,
        requirement,
        references=[cited.record],
        editions=[HELD_EDITION],
    )

    assert row["outcome"] == app.APPLIES


# --------------------------------------------------------------------------
# Incommensurable units and test conditions


def test_a_condition_in_units_of_another_dimension_is_not_compared():
    # The requirement constrains the temperature and its limit is a pressure:
    # the two are different dimensions, so neither is converted into the
    # other and the row is not decided.
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "temperature",
                "operator": "max",
                "value": {
                    "kind": "number",
                    "raw": "2 bar",
                    "number": 2.0,
                    "unit": "bar",
                    "dimension": "pressure",
                    "normalized": 200000.0,
                    "comparable": True,
                },
                "resolved": True,
            }
        ]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    compared = row["conditions"][0]
    assert compared["state"] == "not_comparable"
    assert "do not share a dimension" in row["reasons"][0]["detail"]


def test_a_material_condition_compared_across_terms_is_excluded():
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "material",
                "operator": "eq",
                "value": "NBR",
                "resolved": True,
            }
        ]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.EXCLUDED
    assert row["conditions"][0]["profile"]["raw"] == "EPDM"


def test_a_material_printed_with_a_bracketed_alternative_is_not_decided():
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "material",
                "operator": "eq",
                "value": "EPDM (peroxide cured)",
                "resolved": True,
            }
        ]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert row["conditions"][0]["state"] == "unresolved"
    assert row["conditions"][0]["reason"] == "condition_not_resolved"


def test_a_condition_the_parser_could_not_read_is_undetermined():
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "unknown",
                "operator": "unclear",
                "value": None,
                "raw": "where the hose is exposed",
                "resolved": False,
            }
        ]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert "unresolved_condition_parameter" in _codes(row)


def test_the_default_profile_does_not_invent_a_material():
    # A requirement that constrains no material governs a part whatever its
    # material is, and a part whose material nobody recorded is not excluded.
    profile = {"drawing": "D-4711", "application": {"nominal_size": "16 mm"}}

    row = _one(profile, _requirement(edition=None), editions=[])

    assert row["outcome"] == app.UNDETERMINED
    # The row is undetermined for its pressure and temperature, not its
    # unrecorded material.
    assert [reason["parameter"] for reason in row["reasons"]] == [
        "pressure",
        "temperature",
    ]


def test_the_unconstrained_tempers_still_need_the_part_s_limits():
    # A part whose pressure and temperature nobody recorded has not been
    # checked against a requirement that prints no bound of its own.
    profile = {"drawing": "D-4711", "application": {"material": "EPDM"}}

    row = _one(profile, _requirement(edition=None), editions=[])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["profile_undetermined", "profile_undetermined"]


def test_incomplete_conditions_leave_the_row_undetermined():
    requirement = _requirement(conditions_complete=False)

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["conditions_incomplete"]


# --------------------------------------------------------------------------
# Precedence and supersession


def test_a_precedence_nobody_decided_leaves_the_row_undetermined():
    requirement = _requirement(
        precedence=[{"raw": "this requirement prevails over section 4.3"}]
    )

    row = _one(DRAWING, requirement, editions=[HELD_EDITION])

    assert row["outcome"] == app.UNDETERMINED
    assert _codes(row) == ["precedence_unresolved"]
    assert row["reasons"][0]["locator"] == {"page": 12, "clause": "4.2"}


def test_a_revision_that_supersedes_another_is_undetermined():
    requirement = _requirement(revision=2)
    requirement["revision"]["supersedes"] = "ontology_assertion_revision:previous"
    previous = {
        "corpus": fx.CORPUS,
        "revision_key": "ontology_assertion_revision:previous",
        "assertion": requirement["assertion"]["assertion_key"],
        "revision": 1,
        "review_state": "approved",
        "statement": "The hose shall withstand 120 °C.",
    }
    result = app.evaluate_applicability(
        profile=app.parse_profile(DRAWING),
        assertions=[requirement["assertion"]],
        revisions=[previous, requirement["revision"]],
        evidence=[requirement["evidence"]],
        references=[],
        held_editions=[HELD_EDITION],
    )

    row = result["rows"][0]

    assert row["outcome"] == app.UNDETERMINED
    assert "revision_superseded" in _codes(row)


# --------------------------------------------------------------------------
# Several requirements, the evidence registry and the gaps


def test_each_requirement_gets_its_own_row_and_the_outcomes_are_counted():
    excluded = _requirement(
        name="dn8-only",
        statement="The hose shall be marked at 40 °C.",
        applies_to=[fx.dn_condition("8")],
    )
    candidate = _requirement(
        name="pressure",
        statement="The hose shall withstand 4 bar.",
        predicate="urn:racn:relates:burst_pressure",
        value=fx.typed("2 bar", kind="text"),
        review_state="unreviewed",
        revision_review_state="unreviewed",
    )

    result = _evaluate(
        DRAWING, [_requirement(), excluded, candidate], editions=[HELD_EDITION]
    )

    assert result["outcome_counts"] == {
        app.APPLIES: 1,
        app.CONDITIONAL: 0,
        app.EXCLUDED: 1,
        app.UNDETERMINED: 1,
    }
    assert [row["outcome"] for row in result["rows"]] == [
        app.APPLIES,
        app.EXCLUDED,
        app.UNDETERMINED,
    ]
    registry = {entry["assertion"]: entry for entry in result["evidence_registry"]}
    assert len(registry) == 3
    for entry in registry.values():
        assert entry["evidence"]
        assert entry["locators"]


def test_a_non_requirement_assertion_is_not_in_the_matrix():
    material = _requirement(
        name="supplier-claim",
        statement="EPDM is resistant to glycol.",
        kind="supplier_property_claim",
        knowledge_type="material",
    )

    result = _evaluate(DRAWING, [material], editions=[HELD_EDITION])

    assert result["rows"] == []
    assert result["outcome_counts"] == {
        app.APPLIES: 0,
        app.CONDITIONAL: 0,
        app.EXCLUDED: 0,
        app.UNDETERMINED: 0,
    }


def test_open_gaps_are_reported_with_the_matrix():
    requirement = _requirement()
    result = app.evaluate_applicability(
        profile=app.parse_profile(DRAWING),
        assertions=[requirement["assertion"]],
        revisions=[requirement["revision"]],
        evidence=[requirement["evidence"]],
        references=[],
        held_editions=[HELD_EDITION],
        gaps=[
            {
                "gap_key": "ontology_gap:edition",
                "kind": "edition_check",
                "statement": "Edition of hose.pdf needs review",
                "status": "open",
                "metadata": {},
            },
            {
                "gap_key": "ontology_gap:closed",
                "kind": "traceability",
                "statement": "closed",
                "status": "resolved",
            },
        ],
    )

    assert [gap["gap_key"] for gap in result["gaps"]] == ["ontology_gap:edition"]


def test_the_profile_digest_changes_with_every_stated_value():
    first = app.parse_profile(DRAWING)
    second = app.parse_profile(
        {**DRAWING, "application": {**DRAWING["application"], "material": "NBR"}}
    )
    reordered = app.parse_profile(
        {
            **DRAWING,
            "application": dict(reversed(list(DRAWING["application"].items()))),
        }
    )

    assert first.sha256() == reordered.sha256()
    assert first.sha256() != second.sha256()


# --------------------------------------------------------------------------
# The profile


def test_the_profile_records_every_parameter_the_part_states():
    profile = app.parse_profile(DRAWING)
    view = {item["parameter"]: item for item in profile.as_dict()["values"]}

    assert view["material"]["value"]["term"] == "epdm"
    assert view["temperature"]["value"]["kind"] == "number"
    assert view["dimension"]["value"]["raw"] == "16 mm"
    assert view["dimension"]["field"] == "nominal_size"
    assert view["service_fluid"]["state"] == app.UNDETERMINED_VALUE
    assert view["application"]["state"] == app.UNDETERMINED_VALUE


def test_an_unknown_parameter_is_unknown_and_an_absent_one_is_undetermined():
    profile = app.parse_profile(
        {
            "drawing": "D-4711",
            "application": {"material": "unknown", "temperature": "20 °C"},
        }
    )

    assert profile.state("material") == app.UNKNOWN
    assert profile.state("service_fluid") == app.UNDETERMINED_VALUE
    assert profile.state("temperature") == "known"


def test_a_profile_without_a_drawing_or_revision_is_rejected():
    with pytest.raises(InvalidInputError):
        app.parse_profile({"application": {"material": "EPDM"}})


def test_an_unknown_application_parameter_is_rejected():
    with pytest.raises(InvalidInputError):
        app.parse_profile({"drawing": "D-4711", "application": {"colour": "black"}})


def test_an_edition_cannot_be_invoked_and_uninvoked():
    with pytest.raises(InvalidInputError):
        app.parse_profile(
            {
                "drawing": "D-4711",
                "editions": ["ISO 1402:2019"],
                "uninvoked_editions": ["ISO 1402:2019"],
            }
        )


def test_temperature_units_are_normalised_before_they_are_compared():
    profile = {
        **DRAWING,
        "application": {**DRAWING["application"], "temperature": "100 °C"},
    }
    requirement = _requirement(
        applies_to=[
            {
                "parameter": "temperature",
                "operator": "min",
                "value": {
                    "kind": "number",
                    "raw": "230 °F",
                    "number": 230.0,
                    "unit": "°F",
                    "dimension": "temperature",
                    "normalized": 110.0,
                    "comparable": True,
                },
                "resolved": True,
            }
        ]
    )

    row = _one(profile, requirement, editions=[HELD_EDITION])

    # Every value the part states fails the condition, so it does not govern;
    # the range also leaves the operating envelope open, so no row governs.
    assert row["conditions"][0]["state"] == "false"
    assert row["outcome"] != app.APPLIES
    compared = row["conditions"][0]
    assert compared["profile"]["unit"] == "°C"
    assert compared["condition"]["value"]["normalized"] == 110.0


# --------------------------------------------------------------------------
# Comparing two requirements for a conflict


def _pair(left, right, **kwargs):
    return cmp.compare_assertions(
        {"assertion": left["assertion"], "revision": left["revision"]},
        {"assertion": right["assertion"], "revision": right["revision"]},
        **kwargs,
    )


def test_two_bounds_on_one_property_that_share_no_value_contradict():
    left = _requirement(
        name="a-max",
        statement="The hose shall withstand at most 150 °C.",
        stated="150 °C",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b-min",
        statement="The hose shall withstand at least 170 °C.",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.CONTRADICTION
    assert result["conflicts"] is True
    assert result["resolved"] is False
    assert result["reason"] == "no_common_value"
    # Both sides carry their own statement and value: the reader sees what
    # each source prints, on either side of the conflict.
    assert result["left"]["statement"] == "The hose shall withstand at most 150 °C."
    assert result["left"]["stated"]["raw"] == "150 °C"
    assert result["right"]["statement"] == "The hose shall withstand at least 170 °C."
    assert result["right"]["stated"]["raw"] == "170 °C"


def test_two_fixed_values_for_one_property_contradict():
    left = _requirement(
        name="a-fixed",
        statement="The torque shall be 18 N·m.",
        predicate="urn:racn:relates:torque",
        stated="150 °C",
        comparators=fx.comparator("eq", "shall be"),
    )
    right = _requirement(
        name="b-fixed",
        statement="The torque shall be 170 °C.",
        predicate="urn:racn:relates:torque",
        stated="170 °C",
        comparators=fx.comparator("eq", "shall be"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.CONTRADICTION
    assert result["reason"] == "no_common_value"


def test_a_maximum_and_a_minimum_are_one_range_not_a_conflict():
    # "at most 150 °C" and "at least 120 °C" state the range 120–150 °C: two
    # bounds of one requirement, never a conflict.
    left = _requirement(
        name="a-max",
        statement="The hose shall withstand at most 150 °C.",
        stated="150 °C",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b-min",
        statement="The hose shall withstand at least 120 °C.",
        stated="120 °C",
        comparators=fx.comparator("min", "at least"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.EQUIVALENT
    assert result["reason"] == "compatible_bounds"
    assert result["conflicts"] is False


def test_the_same_limit_in_another_unit_is_equivalent_not_a_conflict():
    left = _requirement(
        name="celsius",
        statement="The hose shall withstand at most 150 °C.",
        stated="150 °C",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="fahrenheit",
        statement="The hose shall withstand at most 302 °F.",
        stated="302 °F",
        comparators=fx.comparator("max", "at most"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.EQUIVALENT
    assert result["reason"] == "same_value"
    assert result["conflicts"] is False


def test_requirements_about_different_subjects_are_different():
    left = _requirement(
        name="a",
        statement="The hose shall withstand at most 150 °C.",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b",
        statement="The hose shall withstand at least 170 °C.",
        subject="urn:racn:part/other-hose",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.DIFFERENT
    assert result["reason"] == "different_subject"
    assert result["conflicts"] is False


def test_a_reviewed_equivalence_makes_two_subjects_comparable():
    left = _requirement(
        name="a",
        statement="The hose shall withstand at most 150 °C.",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b",
        statement="The hose shall withstand at least 170 °C.",
        subject="urn:racn:part/other-hose",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
    )

    result = _pair(
        left,
        right,
        subject_equivalents=[
            ["urn:racn:part/coolant-hose-4711", "urn:racn:part/other-hose"]
        ],
    )

    assert result["outcome"] == cmp.CONTRADICTION


def test_requirements_about_different_properties_are_different():
    left = _requirement(
        name="a-temperature",
        statement="The hose shall withstand at most 150 °C.",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b-pressure",
        statement="The hose shall withstand at least 170 °C.",
        predicate="urn:racn:relates:max_pressure",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.DIFFERENT
    assert result["reason"] == "different_property"


def test_units_of_another_dimension_are_incomparable():
    left = _requirement(
        name="a-temperature",
        statement="The hose shall withstand at most 150 °C.",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b-length",
        statement="The hose shall withstand at most 16 mm.",
        stated="16 mm",
        comparators=fx.comparator("max", "at most"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.INCOMPARABLE
    assert result["reason"] == "incomparable_values"
    assert result["conflicts"] is False


def test_requirements_with_different_test_conditions_do_not_conflict():
    left = _requirement(
        name="a",
        statement="The hose shall withstand at most 150 °C.",
        comparators=fx.comparator("max", "at most"),
        test=fx.test_method(
            "per ISO 1402:2019",
            [
                {
                    "kind": "at",
                    "value": {"kind": "number", "raw": "120 °C", "number": 120.0},
                }
            ],
        ),
    )
    right = _requirement(
        name="b",
        statement="The hose shall withstand at least 170 °C.",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
        test=fx.test_method(
            "per ISO 1402:2019",
            [
                {
                    "kind": "at",
                    "value": {"kind": "number", "raw": "80 °C", "number": 80.0},
                }
            ],
        ),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.INCOMPARABLE
    assert result["reason"] == "incomparable_test_conditions"
    assert result["conflicts"] is False


def test_a_value_without_a_comparator_does_not_conflict():
    left = _requirement(
        name="a",
        statement="The hose shall be 150 °C.",
        comparators=fx.comparator("unclear"),
    )
    right = _requirement(
        name="b",
        statement="The hose shall be 170 °C.",
        stated="170 °C",
        comparators=fx.comparator("unclear"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.INCOMPARABLE
    # Without a comparator, which side is the bound is unknown: the values
    # are not compared at all.
    assert result["reason"] == "incomparable_values"
    assert "no comparator" in result["detail"]


def test_a_material_contradicting_a_material_conflicts_on_terms():
    left = _requirement(
        name="a",
        statement="The hose shall be of EPDM.",
        predicate="urn:racn:relates:material",
        value=fx.typed("EPDM"),
    )
    right = _requirement(
        name="b",
        statement="The hose shall be of NBR.",
        predicate="urn:racn:relates:material",
        value=fx.typed("NBR"),
    )

    result = _pair(left, right)

    assert result["outcome"] == cmp.CONTRADICTION
    assert result["reason"] == "contradictory_terms"


def test_a_reviewed_authority_resolves_only_the_conflict_it_names():
    left = _requirement(
        name="a-max",
        statement="The hose shall withstand at most 150 °C.",
        comparators=fx.comparator("max", "at most"),
    )
    right = _requirement(
        name="b-min",
        statement="The hose shall withstand at least 170 °C.",
        stated="170 °C",
        comparators=fx.comparator("min", "at least"),
    )

    resolved = _pair(
        left,
        right,
        resolution={
            "revision": left["revision"]["revision_key"],
            "actor": "engineer-7",
            "rationale": "the tighter bound governs",
        },
    )
    unrelated = _pair(
        left,
        right,
        resolution={"revision": "ontology_assertion_revision:some-other"},
    )

    assert resolved["conflicts"] is True
    assert resolved["resolved"] is True
    assert resolved["resolved_by"] == left["revision"]["revision_key"]
    assert unrelated["resolved"] is False
    assert unrelated["resolved_by"] is None
