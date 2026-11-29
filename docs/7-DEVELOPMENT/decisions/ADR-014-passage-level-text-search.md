# ADR-014: Rank source passages in Text Search

- **Date**: 2026-11-29
- **Status**: Accepted
- **Related**: [ADR-008](ADR-008-notebook-scoped-search.md)

Text Search uses a full-query BM25 search over titles, notes, insights and sources. An engineering question expressed as a sentence can miss indexed passages if every word must match, and grouping by source omits the supporting passage. Clause numbers also require checking literal headings because the analyzer splits punctuation.

Text Search now looks up bounded term candidates in the existing passage index and ranks exact clause headings within the requested notebook scope. It keeps passage identity until grouping, merges source groups and the legacy list by rank, and attaches up to five distinct passages per source. The merged score preserves the order through the existing frontend sort.

This approach reuses the text in the current index and its source and notebook relations. It adds database work to Text Search, especially for exact heading and revision queries. Passage relevance, scope and API-visible ordering should be verified independently from the embedding model.
