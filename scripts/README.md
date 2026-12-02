# Scripts Documentation

## ontology/

Operator scripts for a protected ontology deployment (#25). They are not
imported by the API or the worker. The full procedure is in
[the release and recovery runbook](../docs/7-DEVELOPMENT/ontology-release-runbook.md).

| Script | What it does |
|---|---|
| `backup.py` | `create` writes a complete backup of the database, import collection, data volume, configuration and verifier assets; `verify` re-hashes a restored one |
| `recovery.py` | `feature-off` and `rollback` print their plans; `migrations` rehearses one schema down/up on a disposable database |
| `archive.py` | `archive` writes the immutable verification archive of a release; `verify` re-hashes it and checks the installed verifier |
| `replay.py` | Replays the archived semantic checks offline and verifies the certificate with `oo-cert` |
| `rollout.py` | Reconciles held files against the manifest and reports review coverage per stage |
| `validate_compose.py` | Validates the resolved protected or hosted Compose model |

## export_docs.py

Consolidates markdown documentation files for use with ChatGPT or other platforms with file upload limits.

### What It Does

- Scans all subdirectories in the `docs/` folder
- For each subdirectory, combines all `.md` files (excluding `index.md` files)
- Creates one consolidated markdown file per subdirectory
- Saves all exported files to `doc_exports/` in the project root

### Usage

```bash
# Using Makefile (recommended)
make export-docs

# Or run directly with uv
uv run python scripts/export_docs.py

# Or run with standard Python
python scripts/export_docs.py
```

### Output

The script creates `doc_exports/` directory with consolidated files like:

- `getting-started.md` - All getting-started documentation
- `user-guide.md` - All user guide content
- `features.md` - All feature documentation
- `development.md` - All development documentation
- etc.

Each exported file includes:
- A main header with the folder name
- Section headers for each source file
- Source file attribution
- The complete content from each markdown file
- Visual separators between sections

### Example Output Structure

```markdown
# Getting Started

This document consolidates all content from the getting-started documentation folder.

---

## Installation

*Source: installation.md*

[Full content of installation.md]

---

## Quick Start

*Source: quick-start.md*

[Full content of quick-start.md]

---
```

### Notes

- The `doc_exports/` directory is gitignored and safe to regenerate anytime
- Index files (`index.md`) are automatically excluded
- Files are sorted alphabetically for consistent output
- The script handles subdirectories only (ignores files in the root `docs/` folder)
