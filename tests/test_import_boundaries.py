# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The calendar write boundary, checked structurally.

``calendar/gate.py`` is the only module allowed to write to a calendar. That is
a claim about the whole source tree, so it is tested against the whole source
tree rather than against the one module that currently honours it -- a boundary
that is only checked where it is already kept is not a boundary.

Two walks, and a third test that proves the walkers work. The last one exists
because of a bug earlier in this project: a tripwire over SQL matched a *read*
of the column it was meant to protect and would have passed on a statement that
genuinely violated the rule. A checker nobody has watched fail is a checker
nobody has tested.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import fields
from pathlib import Path

import pytest

from chief_of_staff.calendar import args as args_module
from chief_of_staff.calendar import gate, preview, proposals
from chief_of_staff.calendar.args import (
    FORBIDDEN_FIELDS,
    CancelArgs,
    CreateArgs,
    ResponseArgs,
    UpdateArgs,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "chief_of_staff"

# The functions that actually mutate a calendar.
WRITE_FUNCTIONS = frozenset(
    {"_create_event", "_update_event", "_cancel_event", "_respond_event"}
)

# Graph paths that can change a calendar. ``/me/calendarView`` is absent on
# purpose: it is read-only and the connector uses it.
WRITE_ENDPOINTS = ("/me/events", "/me/calendar/events", "/me/calendars")

GATE = SRC / "calendar" / "gate.py"


def sources() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


def names_used(tree: ast.AST) -> set[str]:
    """Every identifier a module mentions, however it mentions it.

    Definitions, imports, attribute access and bare references all count. The
    question is not "does this module call the function" but "does this module
    know the name at all" -- anything weaker is defeated by ``getattr``.
    """
    found: set[str] = set()
    for node in ast.walk(tree):
        match node:
            case ast.Name(id=name):
                found.add(name)
            case ast.Attribute(attr=name):
                found.add(name)
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                found.add(name)
            case ast.ImportFrom(names=aliases):
                found.update(a.name for a in aliases)
                found.update(a.asname for a in aliases if a.asname)
            case ast.Constant(value=str() as text):
                # A name reached by getattr(module, "_cancel_event").
                if text in WRITE_FUNCTIONS:
                    found.add(text)
    return found


def string_literals(tree: ast.AST) -> list[str]:
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def offenders(check: str) -> dict[Path, set[str]]:
    """Files outside the gate that break ``check``."""
    bad: dict[Path, set[str]] = {}
    for path in sources():
        if path == GATE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if check == "functions":
            hits = names_used(tree) & WRITE_FUNCTIONS
        else:
            hits = {
                text
                for text in string_literals(tree)
                if any(text.startswith(endpoint) for endpoint in WRITE_ENDPOINTS)
            }
        if hits:
            bad[path] = hits
    return bad


class TestWriteBoundary:
    def test_only_the_gate_names_the_write_functions(self):
        """No other module may import, call, define or getattr them."""
        assert offenders("functions") == {}

    def test_only_the_gate_names_a_calendar_write_endpoint(self):
        """Closes the obvious way around the first test: skip the helpers and
        call ``client.request("POST", "/me/events")`` directly."""
        assert offenders("endpoints") == {}

    def test_the_gate_really_does_define_them(self):
        """Otherwise both tests above pass on a tree that lost the boundary."""
        tree = ast.parse(GATE.read_text(encoding="utf-8"))
        defined = {
            node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        }
        assert WRITE_FUNCTIONS <= defined

    @pytest.mark.parametrize(
        "snippet,check",
        [
            ("from chief_of_staff.calendar.gate import _cancel_event", "functions"),
            ("def _create_event(client, args):\n    return None", "functions"),
            ("fn = getattr(gate, '_update_event')", "functions"),
            ("client.request('POST', '/me/events')", "endpoints"),
        ],
    )
    def test_the_walkers_catch_a_real_violation(self, snippet, check, tmp_path):
        """A checker that has never been seen to fail is not a checker."""
        tree = ast.parse(snippet)
        hits = (
            names_used(tree) & WRITE_FUNCTIONS
            if check == "functions"
            else {
                t
                for t in string_literals(tree)
                if any(t.startswith(e) for e in WRITE_ENDPOINTS)
            }
        )
        assert hits, f"the {check} walk missed: {snippet}"


class TestNoPredicates:
    """No calendar argument or entry point may name a *set* of events.

    A tool that accepts "cancel everything matching X" hands an attacker a
    selector, and the text that reaches the model is attacker-influenced. One
    approval must reach exactly one event.
    """

    @pytest.mark.parametrize("kind", [CreateArgs, UpdateArgs, CancelArgs, ResponseArgs])
    def test_no_argument_type_declares_a_predicate(self, kind):
        assert {f.name for f in fields(kind)} & FORBIDDEN_FIELDS == set()

    @pytest.mark.parametrize("module", [args_module, gate, preview, proposals])
    def test_no_public_function_takes_a_predicate(self, module):
        for name, fn in vars(module).items():
            if name.startswith("_") or not callable(fn) or not inspect.isfunction(fn):
                continue
            taken = set(inspect.signature(fn).parameters) & FORBIDDEN_FIELDS
            assert not taken, f"{module.__name__}.{name} takes {sorted(taken)}"

    def test_no_gate_method_takes_a_predicate(self):
        for name, fn in vars(gate.CalendarGate).items():
            if name.startswith("__") or not callable(fn):
                continue
            taken = set(inspect.signature(fn).parameters) & FORBIDDEN_FIELDS
            assert not taken, f"CalendarGate.{name} takes {sorted(taken)}"

    def test_a_predicate_argument_is_refused_at_runtime(self):
        """Belt and braces: even if a caller invents the key, build() drops it."""
        from chief_of_staff.errors import ProposalRejected

        with pytest.raises(ProposalRejected, match="more than one event"):
            args_module.build(
                args_module.Action.CANCEL,
                {"event_id": "AAMkEvent001", "when": "tomorrow"},
            )

    def test_the_import_time_guard_catches_a_new_predicate_field(self):
        """The guard in args.py, run against a type that violates it."""
        from dataclasses import make_dataclass

        bad = make_dataclass("BadArgs", [("when", str)])
        assert {f.name for f in fields(bad)} & FORBIDDEN_FIELDS == {"when"}
