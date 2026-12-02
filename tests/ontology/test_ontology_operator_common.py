"""Tests for the shared operator-script helpers.

The drill guard is the safety boundary between a rehearsal and an outage: it
has to recognise the live database however the operator spelled its address.
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "ontology"
sys.path.insert(0, str(SCRIPTS))

import operator_common  # noqa: E402


def test_loopback_aliases_have_one_identity() -> None:
    assert operator_common.database_identity(
        "ws://localhost:8000/rpc"
    ) == operator_common.database_identity("ws://127.0.0.1:8000/rpc")
    assert operator_common.database_identity(
        "ws://[::1]:8000/rpc"
    ) == operator_common.database_identity("ws://127.0.0.1:8000/rpc")


def test_a_different_port_is_a_different_database() -> None:
    assert operator_common.database_identity(
        "ws://127.0.0.1:18001/rpc"
    ) != operator_common.database_identity("ws://127.0.0.1:8000/rpc")


def test_a_different_database_path_is_different() -> None:
    assert operator_common.database_identity(
        "ws://localhost:8000/other"
    ) != operator_common.database_identity("ws://localhost:8000/rpc")


def test_the_guard_refuses_the_live_database_through_a_loopback_alias() -> None:
    problems = operator_common.guarded_live_drill(
        "ws://127.0.0.1:8000/rpc", "ws://localhost:8000/rpc", False
    )
    assert problems


def test_the_guard_allows_a_disposable_copy() -> None:
    assert (
        operator_common.guarded_live_drill(
            "ws://127.0.0.1:18001/rpc", "ws://localhost:8000/rpc", False
        )
        == []
    )


def test_the_guard_allows_explicit_live_consent() -> None:
    assert (
        operator_common.guarded_live_drill(
            "ws://localhost:8000/rpc", "ws://localhost:8000/rpc", True
        )
        == []
    )


def test_a_quoted_dump_command_keeps_its_arguments() -> None:
    """A quoted path is one argument, not several fragments."""
    command = operator_common.surreal_dump_command(
        command='python "dump writer.py" --out {output}',
        namespace="n",
        database="d",
    )
    assert command[:3] == ["python", "dump writer.py", "--out"]
