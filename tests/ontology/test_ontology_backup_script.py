"""Tests for the backup command's handling of the database dump skeleton.

A failing dump command can leave a partial export behind. If that file were
archived as the database component, the backup would verify while holding an
incomplete database, so a failed dump must leave nothing to archive.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ontology" / "backup.py"


def _layout(root: Path) -> dict[str, Path]:
    paths = {
        "import": root / "import-root",
        "data": root / "data",
        "verifier": root / "verifier",
        "config": root / "config",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    (paths["import"] / "a.pdf").write_text("%PDF-1.4 a")
    (paths["data"] / "x.sqlite").write_text("x")
    (paths["verifier"] / "oo").write_text("bin")
    (paths["config"] / ".env").write_text("APP=1\n")
    return paths


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_failed_dump_leaves_no_partial_database(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    output = tmp_path / "backup"
    completed = _run(
        [
            "create",
            "--output",
            str(output),
            "--import-root",
            str(paths["import"]),
            "--data-volume",
            str(paths["data"]),
            "--configuration",
            str(paths["config"] / ".env"),
            "--verifier-assets",
            str(paths["verifier"]),
            "--dump-command",
            'sh -c "echo partial > {output}/p.jsonl; exit 3"',
        ]
    )
    assert completed.returncode != 0
    assert '"ok": false' in completed.stdout
    # Nothing partial was archived as the database component.
    assert not (output / "database").exists() or not any(
        (output / "database").iterdir()
    )
    verified = _run(["verify", str(output)])
    assert verified.returncode != 0
    assert '"ok": false' in verified.stdout


def test_a_successful_dump_is_archived_and_verifies(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    output = tmp_path / "backup"
    completed = _run(
        [
            "create",
            "--output",
            str(output),
            "--import-root",
            str(paths["import"]),
            "--data-volume",
            str(paths["data"]),
            "--configuration",
            str(paths["config"] / ".env"),
            "--verifier-assets",
            str(paths["verifier"]),
            "--dump-command",
            "touch {output}/export.jsonl",
        ]
    )
    assert completed.returncode == 0, completed.stdout
    assert (output / "database" / "export.jsonl").is_file()
    verified = _run(["verify", str(output)])
    assert verified.returncode == 0, verified.stdout
