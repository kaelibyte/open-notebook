# Passage and Clause Retrieval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Improve evidence retrieval in Text Search for the local Docker deployment.

**Architecture:** Fetch scoped BM25 passage candidates by term. Look up exact dotted headings independently, then group and merge passage results with the legacy Text Search result list.

**Tech Stack:** Python, FastAPI, SurrealDB v2, Next.js, Docker.

**Spec:** `docs/superpowers/specs/2026-11-29-passage-and-clause-retrieval-design.md`

## Global Constraints

- Preserve the Text Search request contract, source and note toggles, notebook scope and the meaning of the result limit.
- Bind search input in SurrealQL. Reuse existing records and the current BM25 index. Keep benchmark labels and queries local.
- Return up to five distinct ordered passages per source. Evaluate the pilot and the cross-source set before deployment.

## Review Focus

- Exact clause headings outside the lexical shortlist belong ahead of boilerplate, tables of contents and adjacent clause numbers.
- A document or revision specified in a clause query limits the exact lookup within the current notebook scope.
- Note-only requests bypass passage search. A scoped notebook with no sources yields no global passage matches.
- The existing frontend re-sorts by `relevance`. A strict API order must survive that sort.
- Legacy text and fallback behavior remain available for title, note, insight and unembedded-source results.

### Task 1. Passage ranking and API wiring

**Files:** `open_notebook/domain/passage_search.py`, `open_notebook/domain/notebook.py`, `open_notebook/database/repository.py`, `tests/test_passage_search.py`, `tests/test_search_api.py`, `CHANGELOG.md`, `docs/7-DEVELOPMENT/decisions/ADR-014-passage-level-text-search.md`.

**Interfaces:** `find_passages(keyword: str, limit: int, notebook_ids: list[RecordID] | None) -> list[PassageHit]` ranks evidence. `merge_text_results(legacy: list[dict[str, Any]], passages: list[PassageHit], limit: int) -> list[dict[str, Any]]` supplies the API result. The shared `text_search()` function calls both when its source toggle is enabled.

- [x] Add failing tests for independently selected exact clauses, list order after the frontend sort, duplicate evidence, notebooks and revision ambiguity, and the note-only and fallback paths.
- [x] Run the focused test module and confirm it fails because passage retrieval is absent.
- [x] Implement the passage module and connect it to `text_search()`. Use stable ranking after exact lookup and reciprocal rank fusion when merging source groups with legacy hits.
- [x] Run the focused tests, search regressions, Ruff checks and targeted mypy. Record the retrieval behavior in the changelog and decision record.

### Task 2. Score and stage the Docker build

**Files:** `Dockerfile.overlay`. Store the evaluation fixtures and results outside the tracked repository.

- [x] Build a candidate image using the installed upstream base. Use the candidate server for read-only search verification before replacing the application container.
- [x] Replay the 16-question pilot with one-source scope. Require hit@5 of at least 14/16 and hit@1 of at least 13/16. Check the earlier two-passage question.
- [x] Compare both current API modes with the candidate on at least 24 answerable cases and six no-evidence cases across the 20-source notebook. Require better first-three-source evidence coverage than either current mode, at least 90% source correctness for explicit document and clause queries, and a warmed backend p95 under one second.
- [x] Deploy after the candidate API gates pass. Verify health and search in the running service, confirm the UI displays passages and opens the right source, and retain the previous image for rollback.
