# Stitch Studio — visual evidence

Before/after captures for the frontend redesign. Every pair uses the same
scenario, viewport, theme and demo data (one notebook with four text sources and
two notes, created through the API on a disposable local instance).

- **Before:** commit `4ec3a5e` (the branch point before this change)
- **After:** the head commit of the redesign PR
- **Capture:** headless Chrome via `impeccable shot` / Puppeteer, 1440×900
  desktop and 390×844 mobile, dark theme; `08-*` is the light-theme check.
- **Login:** the password gate was enabled with a local mock auth API so the
  screen could be captured; no real credentials are present.

Files:

| Pair | Scenario |
|---|---|
| `01-notebooks-*` | Notebook list, dark, 1440×900 |
| `02-notebook-*` | Notebook workspace, dark, 1440×900 |
| `03-sources-*` | Sources table, dark, 1440×900 |
| `04-search-*` | Ask and Search, dark, 1440×900 |
| `05-login-*` | Password gate, dark, 1440×900 |
| `06-mobile-*` | Notebook list, dark, 390×844 |
| `07-mobile-navigation-after` | Mobile navigation drawer (new) |
| `08-notebooks-light-*` | Notebook list, light, 1440×900 |
