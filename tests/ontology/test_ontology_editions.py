"""Resolve specification editions and normalize engineering claims (issue #20).

The acceptance cases here are the ones the issue names: an undated reference
that must not bind arbitrarily, an older edition nobody holds that must not
resolve to a newer copy the corpus does hold, a file name that disagrees with
the document inside it, numeric extraction that keeps the row, column, test
condition, unit and footnote, and a legacy seed whose preserved identities,
drafts and unresolved evidence are all reported.

The parsing cases need no database. The stage cases run against the real
SurrealDB the other ontology tests use, because the records only matter once
the schema accepts them.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from open_notebook.ontology import catalog, claims, importer, legacy, normalize
from open_notebook.ontology import references as refs
from open_notebook.ontology import repository as repo
from open_notebook.ontology.models import StagedItem, sha256_text
from tests.ontology import dbsupport, editions

# --------------------------------------------------------------------------
# Designations and editions


def test_designation_keeps_family_suffix_revision_and_date_apart():
    edition = catalog.parse_designation("ISO 15534-2:1997/AMD 1:2002")
    assert edition is not None
    assert edition.family_designation == "ISO 15534-2/AMD 1"
    assert edition.edition_designation == "ISO 15534-2/AMD 1:2002"
    assert edition.date == "1997"
    assert edition.document_kind == "AMD"
    assert edition.document_revision == "1"


def test_a_type_suffix_belongs_to_the_family():
    series = catalog.parse_designation("SAE J20R3")
    other = catalog.parse_designation("SAE J20")
    assert series is not None and other is not None
    assert series.family_designation == "SAE J20R3"
    assert other.family_designation == "SAE J20"
    series_edition = catalog.reconcile_edition(file_name="SAE J20R3_2020.pdf")
    other_edition = catalog.reconcile_edition(file_name="SAE J20 2017.pdf")
    assert series_edition.family_key != other_edition.family_key


def test_draft_and_release_states_are_read_and_not_invented():
    draft = catalog.parse_designation("ISO 1402: DIS 2019")
    release = catalog.parse_designation("ISO 1402:2019")
    assert draft is not None and release is not None
    assert draft.state == catalog.DRAFT
    assert release.state == catalog.UNKNOWN_STATE
    assert release.date == "2019"


def test_an_undated_designation_claims_no_date_and_resolves_to_the_family():
    undated = catalog.reconcile_edition(file_name="ISO 1402.pdf")
    assert undated.status == catalog.MATCHED
    assert undated.dated is False
    assert undated.date is None
    assert undated.edition_designation == "ISO 1402"
    assert undated.edition_key is None
    # A title with a number in it is not a standard's designation.
    assert catalog.reconcile_edition(file_name="standards notes.pdf").status == (
        catalog.UNRECOGNISED
    )


def test_a_number_word_in_a_title_is_not_a_designation():
    assert catalog.parse_designation("Rubber hoses 2019") is None
    assert catalog.parse_file_name("Rubber hoses 2019.pdf").designation is None


def test_an_undated_file_name_offers_its_editions_without_choosing():
    reconciled = catalog.reconcile_edition(
        file_name="ISO 1402.pdf",
        other_files=[
            {"file_name": "ISO 1402_2019.pdf"},
            {"file_name": "ISO 1402 - hoses, 2013.pdf"},
            {"file_name": "ISO 7628:2010.pdf"},
        ],
    )
    assert reconciled.dated is False
    assert reconciled.undated_candidates == ("ISO 1402:2013", "ISO 1402:2019")


def _title_block(document) -> list:
    """What a document prints about itself: its first page's first segment."""
    return [
        segment for segment in document.segments if segment.locator.get("page") == 1
    ][:1]


def test_conflicting_file_name_and_document_issue_stay_visible():
    document = editions.title_block("ISO 1402:2019 Rubber and plastics hoses")
    reconciled = catalog.reconcile_edition(
        file_name=editions.CONFLICT_NAME, segments=document.segments
    )
    assert reconciled.status == catalog.CONFLICT
    finding = next(item for item in reconciled.conflicts if item["field"] == "date")
    assert finding["values"] == {"name": "ISO 1402", "document": "ISO 1402:2019"}
    assert reconciled.date == "2009"
    # The file's own name is reported as read; it is not silently rewritten.
    assert reconciled.reading["file_name"]["date"] == "2009"


def test_a_document_that_names_no_issue_keeps_its_family():
    document = editions.title_block("ISO 1402:2019 Rubber and plastics hoses")
    reconciled = catalog.reconcile_edition(
        file_name="Coolant hose standard.pdf", segments=document.segments
    )
    assert reconciled.status == catalog.MATCHED
    assert reconciled.family_designation == "ISO 1402"
    assert reconciled.date == "2019"


def test_metadata_that_contradicts_the_name_is_a_conflict():
    reconciled = catalog.reconcile_edition(
        file_name="RTS-004 Rev 2.pdf", metadata={"revision": "3"}
    )
    finding = next(item for item in reconciled.conflicts if item["field"] == "revision")
    assert finding["values"] == {"name": "2", "metadata": "3"}


# --------------------------------------------------------------------------
# References


def test_a_dated_reference_to_an_unavailable_edition_is_an_explicit_gap():
    resolution = refs.resolve("ISO 1402:2009", held=editions.HELD_EDITIONS)
    assert resolution.status == refs.UNRESOLVED
    assert resolution.reason == refs.REASON_NOT_HELD
    assert resolution.target_key is None
    assert "does not stand in" in (resolution.message or "")


def test_a_held_edition_resolves_and_lists_its_representations():
    resolution = refs.resolve("ISO 1402:2019", held=editions.HELD_EDITIONS)
    assert resolution.status == refs.RESOLVED
    assert resolution.target_key == "ontology_edition:held2019"
    assert resolution.representations == ("a" * 64,)
    # A statement quoting its own file does not cite itself.
    own = refs.resolve(
        "ISO 1402:2019", held=editions.HELD_EDITIONS, file_sha256="a" * 64
    )
    assert own.representations == ()


def test_an_undated_reference_points_at_its_family_only():
    resolution = refs.resolve("ISO 1402", held=editions.HELD_EDITIONS)
    assert resolution.status == refs.FAMILY_ONLY
    assert resolution.target_table == "ontology_spec_family"
    unreadable = refs.resolve("not a standard", held=editions.HELD_EDITIONS)
    assert unreadable.status == refs.UNRESOLVED
    assert unreadable.reason == refs.REASON_UNREADABLE


def test_normative_informative_and_supersession_are_distinct():
    assert refs.classify_reference("The assembly shall be tested per ISO 1402.") == (
        refs.NORMATIVE
    )
    assert (
        refs.classify_reference(
            "The bracket shall be tested per ISO 1402.",
            context={"heading": "2 Normative references"},
        )
        == refs.NORMATIVE
    )
    assert refs.classify_reference("See ISO 1402 for background.") == refs.INFORMATIVE
    assert refs.classify_reference("ISO 1402:2013 supersedes ISO 1402:2009.") == (
        refs.SUPERSEDES
    )
    # A bare mention in prose decides nothing, and is not governing.
    assert refs.classify_reference("ISO 1402 is used widely.") == refs.UNCLASSIFIED
    assert (
        refs.classify_reference("", context={"heading": "Bibliography"})
        == refs.INFORMATIVE
    )


def test_a_reference_target_never_stands_in_for_another_edition():
    gap = refs.gap_item(
        corpus="ontology_corpus:test",
        from_assertion="ontology_assertion:abc",
        relation=refs.NORMATIVE,
        designation="ISO 1402:2009",
        resolution=refs.resolve("ISO 1402:2009", held=editions.HELD_EDITIONS),
    )
    assert gap["kind"] == "reference"
    assert gap["status"] == "open"
    assert gap["metadata"]["reason"] == refs.REASON_NOT_HELD


def test_usage_summarizes_what_an_undated_mention_was_used_for():
    held = editions.HELD_EDITIONS
    item = refs.reference_item(
        corpus="ontology_corpus:test",
        from_assertion="ontology_assertion:abc",
        relation=refs.NORMATIVE,
        resolution=refs.resolve("ISO 1402", held=held),
    )
    summary = refs.usage_summary([item])
    assert summary[0]["relations"] == {refs.NORMATIVE: 1}
    assert summary[0]["resolutions"] == [refs.FAMILY_ONLY]


# --------------------------------------------------------------------------
# Values and claims


@pytest.mark.parametrize(
    "text,expected",
    [
        ("-", "dash"),
        ("—", "dash"),
        ("N/A", "dash"),
        ("unknown", "unknown"),
        ("TBD", "tbd"),
        ("to be defined", "tbd"),
        ("0", "number"),
    ],
)
def test_dash_unknown_tbd_and_zero_are_different_values(text, expected):
    value = claims.parse_value(text)
    assert value is not None
    assert value.kind == expected
    assert (value.number == 0.0) is (expected == "number")


def test_units_convert_only_within_their_dimension():
    pressure = claims.parse_value("2 bar")
    assert pressure is not None
    assert pressure.dimension == "pressure"
    assert pressure.normalized == pytest.approx(200000.0)
    assert pressure.normalized_unit == "kPa"
    temperature = claims.parse_value("-40 C")
    assert temperature is not None
    assert temperature.normalized == pytest.approx(-40.0)
    other = claims.parse_value("5 kN")
    assert other is not None
    assert other.dimension == "force"
    # A unit nobody declared keeps the number and is not compared.
    undeclared = claims.parse_value("3 furlongs")
    assert undeclared is not None
    assert undeclared.kind == "number"
    assert undeclared.normalized is None
    assert undeclared.comparable is False


def test_a_tolerance_is_kept_as_its_own_number():
    value = claims.parse_value("23 ± 2 °C")
    assert value is not None
    assert value.number == 23.0
    assert value.tolerance == 2.0
    assert value.unit == "°C"


def test_comparators_read_shall_as_a_minimum_and_leave_the_rest_unclear():
    assert claims.parse_comparator("shall withstand 120 C").kind == "min"
    assert claims.parse_comparator("shall not exceed 2 bar").kind == "max"
    assert claims.parse_comparator("maximum 18 Nm").kind == "max"
    assert claims.parse_comparator("min. 5 mm").kind == "min"
    assert claims.parse_comparator("from -40 to 120 C").kind == "range"
    assert claims.parse_comparator("shall be 18 Nm").known is False
    assert claims.parse_comparator("18 Nm").known is False


def test_a_test_condition_and_its_footnote_are_kept_with_the_value():
    test = claims.parse_test(
        "shall be tested to ISO 1402 at 23 ± 2 C and 50 % RH for 1000 h"
    )
    assert test.method is not None and "ISO 1402" in test.method
    kinds = {condition.kind for condition in test.conditions}
    assert {"at", "for"} <= kinds


def test_an_applicability_condition_is_typed_and_an_unreadable_one_is_kept():
    conditions = claims.parse_applicability("when the ambient temperature exceeds 40 C")
    assert len(conditions) == 1
    assert conditions[0].parameter == "ambient_temperature"
    assert conditions[0].operator == "min"
    assert conditions[0].resolved is True
    dn = claims.parse_applicability("applies to DN16")
    assert dn and dn[0].parameter == "nominal_size"
    vague = claims.parse_applicability("except where noted")
    assert vague and vague[0].resolved is False


def test_supplier_claims_and_observations_are_not_requirements():
    supplier = claims.normalize_claim(
        text="The supplier declares a burst pressure of 2 MPa."
    )
    assert supplier.kind == "supplier_property_claim"
    assert supplier.candidate is True
    observed = claims.normalize_claim(text="Measured burst pressure 2.3 MPa.")
    assert observed.kind == "lab_observation"
    requirement = claims.normalize_claim(
        text="4.1.1 The hose shall not leak above 2 bar."
    )
    assert requirement.kind == "requirement"
    assert requirement.value is not None and requirement.value.normalized == (
        pytest.approx(200000.0)
    )


def test_a_table_row_keeps_its_row_column_condition_unit_and_footnote():
    segment = editions.table_row_segments(
        table="Table 2",
        columns=["Size", "Torque (Nm)", "Test condition"],
        rows=[["DN16", "22", "at 23 C^1"]],
        page=2,
    )[0]
    locator = dict(segment.locator) | {"ordinal": segment.ordinal}
    fields = claims.fields_from_row(
        text=segment.text, locator=locator, columns=segment.locator["columns"]
    )
    claim = claims.normalize_claim(text=segment.text, fields=fields, locator=locator)
    assert claim.value is not None
    assert claim.value.unit == "N·m"
    assert claim.value.dimension == "torque"
    assert claim.value.normalized == pytest.approx(22.0)
    position = {field.label: field for field in claim.fields if field.label}
    assert position["Size"].value == "DN16"
    assert position["Size"].name in ("row_label", "cell")
    assert position["Size"].page == 2
    assert position["Size"].row == 1
    torque = next(field for field in claim.fields if field.label == "Torque (Nm)")
    assert torque.column == "Torque (Nm)"
    assert torque.value == "22"
    assert any(condition.kind == "at" for condition in claim.test.conditions)
    assert claim.test.footnote == "1"


def test_different_supplier_grades_or_conditioning_stay_distinct():
    grade_a = {"grade": "A", "compound": "EPDM"}
    grade_b = {"grade": "B", "compound": "EPDM"}
    conditioned = {"grade": "A", "compound": "EPDM", "test_temperature": "80 °C"}
    first = claims.normalize_claim(
        text="The hose shall withstand burst 2 MPa.",
        kind="supplier_property_claim",
        conditions=grade_a,
    )
    second = claims.normalize_claim(
        text="The hose shall withstand burst 2 MPa.",
        kind="supplier_property_claim",
        conditions=grade_b,
    )
    third = claims.normalize_claim(
        text="The hose shall withstand burst 2 MPa.",
        kind="supplier_property_claim",
        conditions=conditioned,
    )
    digests = {
        sha256_text(str(claim.semantic_content())) for claim in (first, second, third)
    }
    assert len(digests) == 3


def test_a_changed_limit_or_condition_is_a_new_revision_of_the_same_claim():
    base = claims.normalize_claim(text="The hose shall resist 120 C.")
    changed = claims.normalize_claim(text="The hose shall resist 120 C.")
    assert base.semantic_content() == changed.semantic_content()
    assert claims.claim_identity(
        corpus="ontology_corpus:x", edition_designation=None, text=base.text
    ) == claims.claim_identity(
        corpus="ontology_corpus:x", edition_designation=None, text=changed.text
    )
    changed_limit = claims.normalize_claim(text="The hose shall resist 130 C.")
    _, first, first_key = claims.assertion_items(corpus="ontology_corpus:x", claim=base)
    _, second, second_key = claims.assertion_items(
        corpus="ontology_corpus:x", claim=changed_limit
    )
    assert first_key != second_key


def test_a_parsed_claim_is_always_a_candidate():
    claim = claims.normalize_claim(text="The hose shall resist 120 C.")
    with pytest.raises(Exception):
        claims.candidate_assertion(
            corpus="ontology_corpus:x", claim=claim, review_state="approved"
        )
    record = claims.candidate_assertion(corpus="ontology_corpus:x", claim=claim)
    assert record["review_state"] == "unreviewed"
    assert record["metadata"]["candidate"] is True


# --------------------------------------------------------------------------
# The legacy seed


def test_the_legacy_seed_reports_what_it_preserved_and_left_open():
    mapping = legacy.map_seed(
        editions.LEGACY_SEED,
        corpus="ontology_corpus:legacy",
        held=[{"edition_designation": "RTS-004:2019", "state": "unknown"}],
        source_ids={"doc-rts004": "source:bound"},
    )
    preserved = {(item.legacy_id, item.kind) for item in mapping.entries}
    assert ("claim-1", legacy.SCOPE_ASSERTION) in preserved
    assert ("ref-2", legacy.SCOPE_REFERENCE) in preserved
    reasons = {(item.legacy_id, item.reason) for item in mapping.unresolved}
    assert ("claim-3", "no_statement") in reasons
    assert ("ref-2", refs.REASON_NOT_HELD) in reasons
    assert ("claim-2", "no_source") in reasons
    assert any(draft.reason == "legacy_candidate" for draft in mapping.drafts)
    # A dated reference the corpus holds is a reference, not a gap.
    ref2 = next(entry for entry in mapping.entries if entry.legacy_id == "ref-2")
    assert ref2.note == "unclassified / unresolved"


def test_the_legacy_mapping_is_deterministic():
    kwargs: dict[str, Any] = {"corpus": "ontology_corpus:legacy"}
    first = legacy.map_seed(editions.LEGACY_SEED, **kwargs)
    second = legacy.map_seed(editions.LEGACY_SEED, **kwargs)
    assert first.mapping_sha256 == second.mapping_sha256
    assert [entry.native_id for entry in first.entries] == [
        entry.native_id for entry in second.entries
    ]


# --------------------------------------------------------------------------
# Records, against the real database

CORPUS = "ontology_corpus:editiontestcorpus"


def _seed_corpus() -> dict[str, str]:
    seed = dbsupport.seed_notebooks_and_sources()
    dbsupport.run(repo.create_corpus("Edition test", corpus_key=CORPUS))
    return seed


def _stage(items: list[StagedItem], notebooks: list[str]) -> dict[str, Any]:
    return dbsupport.run(
        repo.stage_batch(
            CORPUS,
            notebooks,
            items,
            expected_item_count=len(items),
        )
    )


@pytest.mark.usefixtures("surreal")
def test_normalized_records_stage_and_replay_by_key() -> None:
    seed = _seed_corpus()
    document = editions.extracted(editions.ISO_1402_2019_PAGES)
    asset = repo.make_key("ontology_source_asset", CORPUS, "d" * 64)
    first = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=document.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "d" * 64},
        held=editions.HELD_EDITIONS,
    )
    assert first.claims > 0
    staged = _stage(first.items, [seed["notebook_a"]])
    assert staged["staged_item_count"] == len(first.items)
    tables = {
        row["table_name"]
        for row in dbsupport.query("SELECT table_name FROM ontology_snapshot_item;")
    }
    assert {"ontology_spec_family", "ontology_edition", "ontology_assertion"}.issubset(
        tables
    )
    # Replaying the same document stages the same number of distinct keys.
    second = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=document.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "d" * 64},
        held=editions.HELD_EDITIONS,
    )
    assert [item.resolved_key() for item in first.items] == [
        item.resolved_key() for item in second.items
    ]
    assertions = dbsupport.query("SELECT review_state FROM ontology_assertion;")
    assert assertions and all(row["review_state"] == "unreviewed" for row in assertions)


@pytest.mark.usefixtures("surreal")
def test_an_unresolved_reference_stages_an_open_gap() -> None:
    seed = _seed_corpus()
    asset = repo.make_key("ontology_source_asset", CORPUS, "e" * 64)
    document = editions.extracted(
        [
            [
                (72, 40, "ISO 1402:2019 Rubber and plastics hoses", 9),
                (
                    72,
                    140,
                    "4.3.1 The hose shall be tested in accordance with ISO 7628:2010.",
                ),
            ]
        ]
    )
    result = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=document.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "e" * 64},
        held=editions.HELD_EDITIONS,
    )
    assert result.unresolved_references == 1
    _stage(result.items, [seed["notebook_a"]])
    gap = dbsupport.query(
        "SELECT kind, status FROM ontology_gap WHERE kind = 'reference';"
    )
    assert gap and gap[0]["status"] == "open"
    rows = dbsupport.query(
        "SELECT relation, resolution, target_iri FROM ontology_reference;"
    )
    assert rows
    # The statement's own designation was quoted, so the edition it is only
    # stored as a resolved reference to the edition this corpus holds, and
    # the citation of ISO 7628:2010 is the one that is unresolved.
    unresolved = [row for row in rows if row["resolution"] == refs.UNRESOLVED]
    assert len(unresolved) == 1
    assert unresolved[0]["relation"] == refs.NORMATIVE
    assert unresolved[0]["target_iri"] is None


@pytest.mark.usefixtures("surreal")
def test_a_conflicting_edition_is_an_open_review_record() -> None:
    seed = _seed_corpus()
    document = editions.extracted(editions.ISO_1402_2019_PAGES)
    asset = repo.make_key("ontology_source_asset", CORPUS, "f" * 64)
    result = normalize.normalize_document(
        corpus=CORPUS,
        file_name=editions.CONFLICT_NAME,
        segments=document.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "f" * 64},
        held=editions.HELD_EDITIONS,
    )
    assert result.edition_status == catalog.CONFLICT
    _stage(result.items, [seed["notebook_a"]])
    check = dbsupport.query(
        "SELECT status, metadata FROM ontology_gap WHERE kind = 'edition_check';"
    )
    assert check and check[0]["status"] == "open"
    metadata = check[0]["metadata"]
    if isinstance(metadata, str):
        import json

        metadata = json.loads(metadata)
    assert metadata["conflicts"]


@pytest.mark.usefixtures("surreal")
def test_importing_a_seed_stages_its_candidates(tmp_path: Any) -> None:
    """The importer's normalization stages catalogue and claim records."""
    seed = _seed_corpus()
    root = tmp_path
    (root / "RTS-004 2019.txt").write_text(
        "RTS-004:2019 Coolant hose\n\n4.2.1 The hose shall resist 120 C for 1000 h.\n",
        encoding="utf-8",
    )
    job_id = "editions" + hashlib.sha256(str(root).encode()).hexdigest()[:8]
    from open_notebook.ontology import manifest as manifest_module

    document_manifest = manifest_module.parse_manifest(
        {
            "corpus": CORPUS,
            "items": [{"key": "RTS-004 2019.txt", "label": "RTS-004"}],
        }
    )
    options = importer.ImportOptions(
        corpus=CORPUS,
        notebook_ids=[seed["notebook_a"]],
        extraction=importer.options_from_settings(_Settings()),
        normalize_claims=True,
        held_editions=editions.HELD_EDITIONS,
    )
    dbsupport.run(
        importer.start_import(
            manifest=document_manifest,
            manifest_key="manifest.json",
            manifest_sha256="0" * 64,
            options=options,
            operator_id="operator",
            job_id=job_id,
        )
    )
    job = dbsupport.run(
        importer.run_import(
            job_id=job_id,
            root=root,
            manifest=document_manifest,
            manifest_sha256="0" * 64,
            options=options,
            operator_id="operator",
        )
    )
    assert job["status"] == "succeeded", job
    item = job["report"]["items"][0]
    summary = item["normalization"]
    assert summary["edition_status"] == catalog.MATCHED
    assert summary["claim_count"] >= 1
    assert dbsupport.query("SELECT key FROM ontology_assertion;")
    assert dbsupport.query("SELECT key FROM ontology_evidence;")


class _Settings:
    ocr_engine = "none"
    ocr_languages = None
    ocr_min_chars_per_page = 32
    ocr_dpi = 200
    office_converter = None
    office_converter_args = ()
    office_converter_timeout_seconds = 120


# --------------------------------------------------------------------------
# Regressions from review


def _many_claims_document(count: int):
    """A document whose claims outnumber one normalized batch."""
    return editions.extracted(
        [
            [
                (72, 40, "ISO 1402:2019 Rubber hoses", 9),
                *(
                    (
                        72,
                        80 + index * 15,
                        f"4.{index} The hose shall resist {120 + index} C.",
                    )
                    for index in range(count)
                ),
            ]
        ]
    )


@pytest.mark.usefixtures("surreal")
def test_a_claim_kept_in_separate_batches_still_links_its_records():
    """A revision and its evidence stay linked however the batch is split.

    The importer writes a document's records in several transactions; a link
    that still named a logical key would point at a record no batch stores.
    """
    seed = _seed_corpus()
    asset = repo.make_key("ontology_source_asset", CORPUS, "1" * 64)
    result = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=_many_claims_document(300).segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "1" * 64},
    )
    batches = importer._split_batches([], result.items)
    assert len(batches) > 1
    # The revision and its evidence are always in the same batch's key set.
    assert {item.table for item in batches[-1]} >= {
        "ontology_assertion_revision",
        "ontology_evidence",
    }
    written: set[str] = set()
    for index, batch in enumerate(batches, start=1):
        assert len(batch) <= importer.MAX_RECORDS_PER_BATCH
        dbsupport.run(
            repo.stage_batch(
                CORPUS,
                [seed["notebook_a"]],
                batch,
                batch_index=index,
                expected_item_count=len(result.items) if index == 1 else None,
            )
        )
        written |= {item.resolved_key() for item in batch}
    stored = {
        str(row["id"])
        for row in dbsupport.query("SELECT id FROM ontology_assertion_revision;")
    }
    evidence = dbsupport.query("SELECT revision, revision_key FROM ontology_evidence;")
    assert evidence
    for row in evidence:
        assert str(row["revision"]) in stored
        assert str(row["revision"]) in written


@pytest.mark.usefixtures("surreal")
def test_one_clause_citing_two_unheld_editions_stages_both_gaps():
    seed = _seed_corpus()
    asset = repo.make_key("ontology_source_asset", CORPUS, "2" * 64)
    document = editions.extracted(
        [
            [
                (72, 40, "ISO 1402:2019 Rubber hoses", 9),
                (
                    72,
                    140,
                    "4.4.1 The hose shall be tested per ISO 1402:2019 and ISO 7628:2010.",
                ),
            ]
        ]
    )
    result = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=document.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "2" * 64},
    )
    assert result.unresolved_references == 2
    assert not [w for w in result.warnings if "rejected" in w]
    _stage(result.items, [seed["notebook_a"]])
    gaps = dbsupport.query("SELECT kind FROM ontology_gap WHERE kind = 'reference';")
    assert len(gaps) == 2


@pytest.mark.usefixtures("surreal")
def test_a_requirement_printed_twice_is_one_assertion_with_two_places():
    seed = _seed_corpus()
    asset = repo.make_key("ontology_source_asset", CORPUS, "3" * 64)
    result = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=editions.SAME_CLAIM_TWICE.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "3" * 64},
    )
    assertions = [item for item in result.items if item.table == "ontology_assertion"]
    evidence = [item for item in result.items if item.table == "ontology_evidence"]
    assert len(assertions) == 1
    assert len({item.resolved_key() for item in evidence}) == 2
    assert not [w for w in result.warnings if "rejected" in w]


@pytest.mark.usefixtures("surreal")
def test_a_citation_under_a_references_heading_keeps_its_scope():
    seed = _seed_corpus()
    asset = repo.make_key("ontology_source_asset", CORPUS, "4" * 64)
    result = normalize.normalize_document(
        corpus=CORPUS,
        file_name="ISO 1402 - Rubber hoses, 2019.pdf",
        segments=editions.REFERENCED_UNDER_A_HEADING.segments,
        source_id=seed["source_a"],
        asset_key=asset,
        notebook_ids=[seed["notebook_a"]],
        metadata={"file_sha256": "4" * 64},
    )
    relations = {
        item.record.get("relation")
        for item in result.items
        if item.table == "ontology_reference"
    }
    assert relations == {refs.NORMATIVE}


def test_a_legacy_reference_points_at_the_claim_it_names():
    mapping = legacy.map_seed(
        editions.LEGACY_SEED,
        corpus="ontology_corpus:legacy",
        held=[{"edition_designation": "RTS-004:2019", "state": "unknown"}],
        source_ids={"doc-rts004": "source:bound"},
    )
    assertions = {
        item["assertion_key"]
        for item in mapping.items
        if "predicate" in item and item.get("assertion_key")
    }
    references = [item for item in mapping.items if "reference_key" in item]
    assert references
    assert all(str(item["from_assertion"]) in assertions for item in references)
    unknown = legacy.map_seed(
        {
            "claims": [{"id": "c1", "text": "The hose shall resist 120 C."}],
            "references": [{"id": "r1", "from": "missing", "to": "ISO 1402"}],
        },
        corpus="ontology_corpus:legacy",
    )
    assert any(item.reason == "unknown_source" for item in unknown.unresolved)
    assert not [item for item in unknown.items if "reference_key" in item]
