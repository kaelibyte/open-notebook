# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Privacy-conscious researchers, students, writers, analysts and engineers who want a
NotebookLM-style research assistant they can run themselves. They usually work
alone, on a laptop, in long sessions that mix collecting sources, asking questions
across them, and writing notes. Secondary users are self-hosters who evaluate the
tool partly by whether it looks and feels cared for next to hosted products.

Inferred from `VISION.md`, `README.md` and the existing UI; not separately
confirmed by an interview.

## Product Purpose

Open Notebook turns collected sources — PDFs, web pages, videos, audio, pasted
text — into a private research workspace: chat with the collection, search across
it, take notes, and generate podcasts. Success is a user trusting the tool with
their real research because the data stays on their machine and the interface
makes the material easy to move through.

## Positioning

A self-hosted, provider-agnostic NotebookLM alternative: the same "sources into
understanding" loop, without giving up data ownership or the choice of AI model.
The frontend must make that promise legible — private, powerful, and pleasant
enough to choose over a hosted default.

## Operating Context

- Runs as three tiers — Next.js frontend, FastAPI, SurrealDB — usually via Docker
  Compose on localhost or a personal server.
- Single-user by default; password auth is optional.
- Long, reading-heavy sessions: PDFs, transcripts, notes, citations, chat.
- Both light and dark themes are first-class because users work at different times
  of day and environments.
- 14 locales; every visible string is translated.
- Keyboard-heavy usage: command palette, arrow-key source list, focus states.

## Capabilities and Constraints

- Sources, notebooks (source + notes + chat columns), search with streamed
  answers, notes, podcasts, transformations, model/provider settings, advanced
  maintenance.
- Next.js 16 App Router, Tailwind v4, shadcn-style Radix primitives, TanStack
  Query, Zustand, i18next.
- Visual identity is a token contract in `frontend/src/app/globals.css`
  (ADR-011); components use semantic tokens, never raw palette classes.
- `/dev/design` is the internal styleguide and visual acceptance surface.
- No fabricated product claims, customers, metrics or pricing in the UI.

## Brand Commitments

- Name: Open Notebook. Privacy-first, self-hosted, provider-agnostic.
- Calm, direct, technical-without-jargon voice. Controls name their action.
- The user explicitly asked for the visual language of **stitch.google.com**
  (Google Labs' Stitch): dark-first surfaces, electric blue actions, violet AI
  accent, soft radial gradients, pill controls, generous rounding. This reference
  is binding for the visual redesign; it does not change product truth.

## Evidence on Hand

- Before/after captures for this redesign live in
  `docs/7-DEVELOPMENT/design-evidence/stitch-studio/`, shot against a local demo
  instance with synthetic notebook data.
- No customer logos, testimonials, benchmarks or press assets exist; do not invent
  them.

## Product Principles

1. The research material is the hero; chrome recedes.
2. Privacy is visible as restraint: no telemetry-driven surfaces, no dark patterns.
3. One coherent visual vocabulary across every screen beats novelty per page.
4. Familiar task patterns first; delight lives in moments, not in invented controls.
5. The UI is a client of the API, never the only door.

## Accessibility & Inclusion

- WCAG AA contrast for body text and controls in both themes.
- Full keyboard access; visible focus rings; no color-only state.
- Respect `prefers-reduced-motion` for any non-essential motion.
