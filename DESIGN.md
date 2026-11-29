# Design System — Stitch Studio

Open Notebook's interface language: a dark-first research studio built on the
visual grammar of [stitch.google.com](https://stitch.google.com) — near-black
layered surfaces, one atmospheric gradient field, electric blue for action,
violet for the AI voice, and soft, pill-shaped controls.

The product is an **Operate** surface: people come to read, ask, and organize.
The world earns attention in the atmosphere and the details, never at the cost
of scanability. Canonical tokens live in `frontend/src/app/globals.css`; the
living reference is `/dev/design` (dev-only).

## Overview

- **Reference**: Google Labs' Stitch (dark futuristic minimalism, blue + violet,
  soft gradient overlays, rounded geometry).
- **Mode**: Operate — familiar task patterns, one family, fixed type scale.
- **Themes**: dark is the signature; light is a first-class porcelain counterpart.
  Both use the same semantic tokens, so no component carries a `dark:` colour twin.
- **Voice**: calm, direct, technical without jargon. Controls name their action.

## Colors

Dark is the signature layer. Light mirrors it with porcelain surfaces.

| Role | Dark | Light | Use |
|---|---|---|---|
| Canvas | `#0f1014` | `#f6f7fb` | app background |
| Surface | `#191a1f` | `#ffffff` | cards, panels |
| Raised | `#1d1f26` | `#ffffff` | popovers, menus |
| Recessed | `#15161b` | `#f1f3f9` | inputs, wells |
| Sunken | `#282a31` | `#e7eaf3` | segmented controls, kbd |
| Ink | `#f7f8fa` | `#171923` | primary text |
| Ink soft | `#c4c7c8` | `#4a4f5d` | secondary text |
| Ink faint | `#9aa0a6` | `#6e7485` | metadata |
| Action | `#2f6fed` | `#1a63d8` | primary CTA, focus, selection |
| AI | `#b69cff` | `#6d28d9` | AI/system voice, insights |
| Danger | `#ff8f8f` | `#c02b3e` | destructive only |

Supporting hues are product vocabulary, not decoration: `web` (collected web
sources), `note` (notes and PDFs), `video`, `audio`, `paper` (external/paper),
`insight` (derived), `warn` (amber, never action), `success`.

**Laws**

1. Blue acts; violet speaks; coral destroys, and only destroys; amber warns.
2. Colour never washes a reading surface. Tints are for chips, badges, and small
   states, not behind prose.
3. Gradient is atmosphere, never text. One aurora field per view, never per card.
4. Every text/background pair meets WCAG AA in both themes. Dark primary buttons
   use `#2f6fed` so white label text clears 4.5:1.

## Typography

- **One family**: Figtree (display and body), self-hosted through `next/font`.
  Spline Sans Mono for code, tokens, counts, and identifiers only.
- Display: 700, tracking `-0.03em` at page titles; `-0.02em` for section heads.
- Body: 400/500 at 13–16px, 1.5 line height. Prose measure 65–75ch.
- Labels: 11–12px, 600, uppercase only for table headers and section labels.
- Fixed rem scale, no fluid headings: users view a task surface at consistent DPI.
- Numerals in data use the mono family or `font-mono` so counts align.

## Layout

- Floating sidebar rail (260px, collapsible to 72px) inset 12px from the window,
  rounded 16px, with a soft shadow — the one "framed panel" in the app.
- Main content: centered `max-w-[1440px]` for work surfaces, `max-w-4xl` for
  forms/settings, `max-w-4xl` for Ask/Search.
- Page rhythm: 28px top/side padding, 24–36px between major blocks, 16px card
  gaps. Tight groups, generous separation, more space above a heading than below.
- Notebook detail keeps three independently scrollable panels with a 20px gap;
  the chat column takes the remaining width.
- Responsive behaviour is structural: columns collapse into tabs, the sidebar
  collapses, tables scroll horizontally, cards go single-column.

## Elevation & Depth

Depth is one soft, offset shadow plus a hairline of light. No colored halos
without an offset.

| Token | Use |
|---|---|
| `--shadow-soft` | cards and panels at rest |
| `--shadow-lift` | hovered cards, raised rows |
| `--shadow-pop` | menus, selects, popovers |
| `--shadow-overlay` | dialogs and sheets |
| `--shadow-action` | primary CTA only |

Dark cards sit on `#0f1014` with `#191a1f`; a 1px `--line` border defines the
edge. Hover adds `translateY(-1px)` and `--shadow-lift` — state, not decoration.

## Shapes

- Buttons, badges, chips, segmented controls: full pill radius.
- Inputs and selects: 12px.
- Cards and panels: 16px.
- Menus and popovers: 20px.
- Dialogs: 24px.
- Never exceed 24px on a container; rounding is soft-technical, not bubbly.

## Components

- **Button**: pill, 40px default height, 600 weight. Primary = action blue with
  `--shadow-action`; ghost = hover tint only; destructive = coral tint. Every
  variant ships default/hover/focus/active/disabled.
- **Card**: 16px, 1px line, `--shadow-soft`, 24px padding. Cards are containers,
  not the page structure; never nest a card inside a card.
- **Input / Textarea**: 12px, recessed surface, 1px line, focus ring in action
  blue at 30% opacity; placeholder uses `ink-faint`.
- **Sidebar**: floating 16px panel; gradient brand mark; pill nav items with a
  blue tint for the active route, no side stripes.
- **Tabs**: underline for content sections; a pill segmented control for mode
  switches (Ask/Search, Episodes/Profiles, Transformations/Playground).
- **Table**: 54px rows, uppercase 11px header, hover/selection tint, horizontal
  scroll inside the rounded container.
- **Empty state**: a 56px recessed icon tile, a short teaching line, one action.
- **Dialog**: 24px, overlay at 60% black with a small backdrop blur, one real
  shadow.
- **Brand mark**: gradient tile + white four-point spark; decorative only. The
  visible product name always carries meaning.

## Motion

- 150–250ms, `cubic-bezier(0.2, 0, 0.2, 1)`.
- Use motion for state (hover lift, focus ring, dialog enter), never for page
  choreography.
- All non-essential motion is disabled under `prefers-reduced-motion`.

## Do's and Don'ts

**Do**

- Use `text-ai` for AI/system voice and `text-action` only for interactive
  affordances.
- Keep prose on neutral surfaces; use tints in chips and small states.
- Let one aurora field carry the page's atmosphere; keep cards neutral.
- Use semantic tokens from `globals.css`; never raw Tailwind palette classes.
- Verify both themes in `/dev/design` and on the changed screen at 1440px and
  390px before shipping.

**Don't**

- Don't put gradient text, neon glows, or a colored halo around controls.
- Don't use a bar down one side of a rounded box, or nest cards.
- Don't invent a section eyebrow ("STEP 01") above a heading.
- Don't add motion on page load or animate more than the state change.
- Don't change product copy to fit the design; copy is product truth.
