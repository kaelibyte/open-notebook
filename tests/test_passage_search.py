from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import pytest_asyncio
from surrealdb import AsyncSurreal

from open_notebook.database import repository
from open_notebook.domain.notebook import text_search

MIGRATIONS = Path("open_notebook/database/migrations")


@pytest_asyncio.fixture
async def corpus(monkeypatch):
    async with AsyncSurreal("mem://") as db:
        await db.use("retrieval_test", "search")
        for migration in (1, 24, 25):
            await db.query((MIGRATIONS / f"{migration}.surrealql").read_text())
        await db.query(
            """
            CREATE notebook:chosen SET name = 'Chosen';
            CREATE notebook:empty SET name = 'Empty';
            CREATE source:current SET title = 'CES 12345 Rev. 002.pdf';
            CREATE source:old SET title = 'CES 12345 Rev. 001.pdf';
            CREATE source:other SET title = 'CES 98765 Rev. 001.pdf';
            CREATE source:unembedded SET title = 'helium', full_text = 'helium';
            CREATE note:helium SET title = 'helium', content = 'helium notes', embedding = [];
            RELATE source:current->reference->notebook:chosen;
            RELATE source:old->reference->notebook:chosen;
            RELATE source:unembedded->reference->notebook:chosen;
            RELATE note:helium->artifact->notebook:chosen;
            """
        )
        chunks = [
            ("current", 0, "4.3.5. Leakage...................... 4"),
            ("current", 1, "4.3.50. Transport\nUse a padded tray."),
            ("current", 2, "4.3.5. Leakage\nInspect for helium bubbles."),
            ("current", 3, "4.3.5. Leakage\nInspect for helium bubbles."),
            ("old", 0, "4.3.5. Leakage\nUse a liquid bath."),
            ("other", 0, "4.3.5. Leakage\nMeasure at the outlet."),
        ]
        for source, order, content in chunks:
            await db.query(
                "CREATE source_embedding SET source = type::thing('source', $source),"
                " order = $order, content = $content, embedding = [1.0, 0.0]",
                {"source": source, "order": order, "content": content},
            )

        @asynccontextmanager
        async def connection():
            yield db

        monkeypatch.setattr(repository, "db_connection", connection)
        yield


@pytest.mark.asyncio
async def test_text_search_finds_exact_heading_in_named_revision(corpus):
    hits = await text_search(
        "What does CES12345 Rev 002 clause 4.3.5 require?",
        2,
        notebook_ids=["notebook:chosen"],
    )
    assert hits[0]["id"] == "source:current"
    assert hits[0]["matches"][0] == "4.3.5. Leakage\nInspect for helium bubbles."
    assert hits[0]["matches"].count(hits[0]["matches"][0]) == 1
    assert "source:other" not in {hit["id"] for hit in hits}
    assert hits == sorted(hits, key=lambda hit: hit["relevance"], reverse=True)


@pytest.mark.asyncio
async def test_text_search_returns_source_passages_for_natural_language(corpus):
    hits = await text_search(
        "How can I inspect for helium bubbles?", 5, notebook_ids=["notebook:chosen"]
    )
    by_id = {hit["id"]: hit for hit in hits}
    assert by_id["source:current"]["matches"][0].endswith("Inspect for helium bubbles.")


@pytest.mark.asyncio
async def test_text_search_preserves_notes_unembedded_sources_and_empty_scope(corpus):
    hits = await text_search("helium", 5, notebook_ids=["notebook:chosen"])
    assert {hit["id"] for hit in hits} >= {
        "source:current",
        "source:unembedded",
        "note:helium",
    }
    notes = await text_search(
        "helium", 5, source=False, notebook_ids=["notebook:chosen"]
    )
    assert [hit["id"] for hit in notes] == ["note:helium"]
    assert await text_search("clause 4.3.5", 5, notebook_ids=["notebook:empty"]) == []


@pytest.mark.asyncio
async def test_untitled_sources_do_not_break_clause_search(corpus):
    await repository.repo_query(
        "CREATE source:untitled; RELATE source:untitled->reference->notebook:chosen;"
    )
    hits = await text_search("clause 4.3.5", 5, notebook_ids=["notebook:chosen"])
    assert "source:current" in {hit["id"] for hit in hits}


@pytest.mark.asyncio
async def test_named_standard_outside_scope_does_not_boost_other_standards(corpus):
    from open_notebook.domain.passage_search import find_passages

    results = await find_passages(
        "CES 98765 clause 4.3.5", 5, [repository.ensure_record_id("notebook:chosen")]
    )
    assert results
    assert all(not hit.heading_priority for hit in results)
    assert all(hit.source_id != "source:other" for hit in results)


@pytest.mark.asyncio
async def test_malformed_clause_does_not_boost_a_valid_numeric_prefix(corpus):
    from open_notebook.domain.passage_search import find_passages

    results = await find_passages(
        "leakage clause 4.3.5..1", 5, [repository.ensure_record_id("notebook:chosen")]
    )
    assert results
    assert all(not hit.heading_priority for hit in results)


@pytest.mark.asyncio
async def test_named_document_section_ranks_a_heading_above_a_table_row(corpus):
    await repository.repo_query(
        """
        CREATE source:manual SET title = 'Hydraulic hose specification.pdf';
        RELATE source:manual->reference->notebook:chosen;
        CREATE source_embedding SET source = source:manual, order = 0,
            content = '4.3.5 Leakage control', embedding = [];
        CREATE source_embedding SET source = source:manual, order = 1,
            content = '| 4.3.5. | Harmonic mode |', embedding = [];
        """
    )
    hits = await text_search(
        "Hydraulic hose specification section 4.3.5",
        1,
        notebook_ids=["notebook:chosen"],
    )
    assert hits[0]["id"] == "source:manual"
    assert hits[0]["matches"][0] == "4.3.5 Leakage control"
