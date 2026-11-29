#!/usr/bin/env python3
"""Point community/support links at this fork's GitHub Discussions.

The docs inherited upstream's Discord invite (discord.gg/37XJPXfz2w), which is
someone else's community server. After a rebrand, sending users there routes
support to a channel this project does not control, so each mention is replaced
with the fork's Discussions URL.

Replacement is line-oriented and handles the phrasings actually present
(including translated readmes); a line that mentions Discord in a shape this
script does not recognise is reported rather than silently left behind.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

INCLUDE_SUFFIXES = {".md", ".yml", ".yaml"}
EXCLUDE_DIRS = {"node_modules", ".git", ".venv", ".next", "coverage"}
EXCLUDE_FILES = {"CHANGELOG.md"}

DISCORD_URL = "discord.gg/37XJPXfz2w"
DISCUSSIONS_URL = "https://github.com/kaelibyte/open-notebook/discussions"

# Ordered: most specific rewrites first. Each entry is (regex, replacement).
REWRITES = [
    # A dedicated "Discord:" bullet becomes a Discussions bullet.
    (
        re.compile(r"^- \*\*Discord:?\*\*:? .*$"),
        f"- **Discussions**: {DISCUSSIONS_URL}",
    ),
    # Bilingual community-support bullet lines.
    (
        re.compile(r"^- \*\*💬 Community Support\*\*: .*$"),
        f"- **💬 Support**: [GitHub Discussions]({DISCUSSIONS_URL})",
    ),
    (
        re.compile(r"^- \*\*💬 Topluluk Desteği\*\*: .*$"),
        f"- **💬 Destek**: [GitHub Discussions]({DISCUSSIONS_URL})",
    ),
    (
        re.compile(r"^- \*\*💬 دعم المجتمع\*\*: .*$"),
        f"- **💬 الدعم**: [GitHub Discussions]({DISCUSSIONS_URL})",
    ),
    # "Need help? Join our Discord" one-liners.
    (
        re.compile(
            r"\*\*Need help\?\*\* Join (?:our|the) \[Discord community\]\([^)]*\)\."
        ),
        f"**Need help?** Ask in [GitHub Discussions]({DISCUSSIONS_URL}).",
    ),
    (
        re.compile(r"\*\*Need help\?\*\* Join the \[Discord community\]\([^)]*\)\."),
        f"**Need help?** Ask in [GitHub Discussions]({DISCUSSIONS_URL}).",
    ),
    # Bare community mentions.
    (
        re.compile(r"\*\*\[Discord community\]\([^)]*\)\*\*\."),
        f"**[GitHub Discussions]({DISCUSSIONS_URL})**.",
    ),
    # Any remaining link text referencing Discord.
    (
        re.compile(
            r"\[(?:Join our Discord server|Join the server|Join our community|Discord server|Discord community|Discord Server|Discord Sunucusu|خادم Discord|Discord)\]\([^)]*discord\.gg[^)]*\)"
        ),
        f"[GitHub Discussions]({DISCUSSIONS_URL})",
    ),
    (
        re.compile(r"\[Discord\]\([^)]*discord\.gg[^)]*\)"),
        f"[GitHub Discussions]({DISCUSSIONS_URL})",
    ),
]


def iter_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if str(rel) in EXCLUDE_FILES:
            continue
        if path.suffix not in INCLUDE_SUFFIXES:
            continue
        yield path, str(rel)


def main() -> int:
    changed = 0
    leftover = []

    for path, rel in iter_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if DISCORD_URL not in text:
            continue

        out = []
        touched = 0
        for line in text.splitlines(keepends=True):
            if DISCORD_URL not in line:
                out.append(line)
                continue
            new_line = line
            for pattern, repl in REWRITES:
                new_line = pattern.sub(repl, new_line)
            if DISCORD_URL in new_line:
                leftover.append(f"{rel}: {line.strip()[:110]}")
            if new_line != line:
                touched += 1
            out.append(new_line)

        if touched:
            path.write_text("".join(out), encoding="utf-8")
            changed += 1
            print(f"{rel}: {touched} line(s)")

    print(f"\n{changed} file(s) updated")
    if leftover:
        print("\nUNRECOGNISED (left untouched, needs a manual look):")
        for item in leftover:
            print(f"  {item}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
