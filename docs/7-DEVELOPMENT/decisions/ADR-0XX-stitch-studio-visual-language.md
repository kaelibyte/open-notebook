# ADR-0XX: The visual world is "Stitch Studio" — a dark-first adaptation of stitch.google.com

- **Status**: Accepted
- **Date**: 2026-11
- **Supersedes**: the visual world of [ADR-011](ADR-011-design-token-system.md)
  ("Quiet Green"); the token architecture from ADR-011 still stands.
- **Related**: issue #11 (frontend redesign request)

## Context

ADR-011 established that visual identity is a token contract in
`frontend/src/app/globals.css`, reviewed through `/dev/design`. It also fixed a
specific world: Quiet Green — muted fern, squared 4–6px geometry, hairlines
instead of shadows, a near-white reading surface.

Issue #11 asks for a frontend in the style of **stitch.google.com** (Google Labs'
Stitch), with the design skills applied. Stitch's visual language is the
opposite of Quiet Green: near-black layered surfaces, an atmospheric
violet/blue gradient, electric blue for action, violet for the AI voice, pill
controls, 16px cards, generous rounding, and one soft offset shadow per surface.
A palette tweak inside Quiet Green would not be a redesign; the brief asks to
replace the world.

## Decision

**Replace the visual world, keep the token architecture.**

- **World**: Stitch Studio. Dark is the signature theme
  (`#0f1014` canvas, `#191a1f` surface), with a porcelain light counterpart.
  Both themes resolve the same semantic tokens; no component carries a `dark:`
  colour twin.
- **Laws**: action blue acts · violet speaks (AI/system) · coral destroys, and
  only destroys · amber warns, never the action hue · colour never washes a
  reading surface · one soft shadow and a hairline of light · pills for
  controls, 16px cards, 12px inputs · gradient is atmosphere, never text · one
  aurora field per view.
- **Type**: one family, Figtree, self-hosted through `next/font`; Spline Sans
  Mono for code and data. The two-family Bricolage/Instrument pairing is gone:
  a task surface benefits from one coherent voice.
- **Shape**: `--radius-sm/md/lg/xl/2xl/3xl` = 8/12/16/20/24/24px. Buttons and
  badges are full pills.
- **Product vocabulary stays semantic**: `type-*`, `cite-*`, `ctx-*` classes
  remain the contract for citations and content types. The raw hue names changed
  to purpose names — `fern → action`, `teal → ai`, `sage → web`, `gold → note`,
  `plum → video`, `mauve → audio`, `slate → paper`, `violet → insight` — and all
  consumers were migrated in the same change, with no aliases left behind.
- **Shell**: the sidebar becomes an inset, floating 16px panel with a gradient
  brand mark and pill navigation. Page headers use a 32px Figtree display size;
  the notebook list gives each notebook a deterministic gradient cover band.
- **Verification**: `/dev/design` is updated to document the new tokens,
  atmosphere, radii, and components, and remains the acceptance reference.
  `DESIGN.md` records the world; `PRODUCT.md` records product truth.

## Alternatives considered

- **Keep Quiet Green and restyle a few screens** — rejected: the brief asks for
  a different world, and a half-migrated world is the worst outcome for a
  token-contract codebase.
- **Copy Stitch exactly (dark only)** — rejected: Open Notebook is used for long
  reading sessions and must keep a first-class light theme. The light theme is
  derived from the same laws, not a separate design.
- **Keep the old hue names and only change values** — rejected: `text-teal`
  rendering violet is a permanent comprehension tax. The migration touched 28
  files and ~80 class occurrences; doing it once is cheaper than explaining it
  forever.

## Consequences

- Contributors must use the new semantic utilities (`text-action`, `text-ai`,
  `bg-surface-recessed`, …) and never raw palette classes. A PR that reintroduces
  `text-red-600` is a review reject.
- The contrast floor is enforced: dark primary buttons use `#2f6fed` (white label
  clears 4.5:1); text on tints is checked in both themes.
- `frontend/AGENTS.md`, `DESIGN.md`, `PRODUCT.md`, the changelog and `/dev/design`
  carry the new world. `ADR-011` remains the record of the token-contract
  decision and is marked superseded only for the visual world.
- The Stitch reference is a craft bar, not a brand to impersonate: no Google
  wordmark, product name, or proprietary asset is used. The brand mark is an
  original four-point spark on a gradient tile.
