# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Closing the main window ends the process, asserted rather than photographed.

The same evidence situation as `test_overlay_window_config.py`, and for the
same reason: the observable is a process that is *gone*, which no screenshot
shows and which looks identical whether the fix is present or a stale binary
exited for its own reasons.

So the two files that between them decide the behaviour are parsed **together**
and checked against each other. `lib.rs` names the label whose closing exits;
`tauri.conf.json` declares which labels exist. Each file is individually
plausible while the pair is wrong -- rename `main` in the config and the
handler compiles, runs, and never fires, because `window.label()` simply never
equals a string nothing produces. That is the failure this file exists to
catch, and it is the one a Rust unit test cannot see: testing the exit label
alone still passes after the config renames a window, because it never reads
the config.

The registration is asserted separately from the predicate for a blunter
reason: a handler that is written but never chained onto the builder compiles,
satisfies every type, passes clippy, and does nothing at all.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
LIB_RS = DESKTOP / "src-tauri" / "src" / "lib.rs"
TAURI_CONF = DESKTOP / "src-tauri" / "tauri.conf.json"


@pytest.fixture(scope="module")
def source() -> str:
    return LIB_RS.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def labels() -> set[str]:
    conf: dict[str, Any] = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    return {w["label"] for w in conf["app"]["windows"]}


@pytest.fixture(scope="module")
def exit_label(source: str) -> str:
    """The label `lib.rs` actually exits on, read out of the const itself."""
    match = re.search(r'const\s+MAIN_LABEL\s*:\s*&str\s*=\s*"([^"]+)"', source)
    assert match, "`MAIN_LABEL` is gone; nothing names the window that ends the app"
    return match.group(1)


class TestTheHandlerIsWired:
    def test_a_window_event_handler_is_registered(self, source):
        """The single thing no other test can catch. `closing_should_exit` can
        be perfectly correct and perfectly unreachable -- an unregistered
        handler is not a compile error, not a clippy warning, and not visible
        in any unit test of the predicate."""
        assert ".on_window_event(" in source

    def test_it_reacts_to_a_close_request(self, source):
        """`CloseRequested` is the event `win.close()` emits and the one
        `WM_CLOSE` from Alt+F4 or the taskbar emits too. Matching `Destroyed`
        instead would be too late -- by then the runtime has already decided
        whether to keep the process alive."""
        assert "WindowEvent::CloseRequested" in source

    def test_it_exits_the_application(self, source):
        """`exit(0)` rather than `prevent_close()`: preventing the close first
        only creates a state where the window is still up and the app is
        exiting."""
        assert "exit(0)" in source


class TestTheExitLabelIsARealWindow:
    def test_the_exit_label_is_a_declared_window(self, exit_label, labels):
        """Cross-file, and the reason this test is Python rather than Rust.
        A config rename leaves `MAIN_LABEL` pointing at a window that no longer
        exists; the handler then fires for nothing and the zombie process
        comes back, silently."""
        assert exit_label in labels, (
            f"`MAIN_LABEL` is {exit_label!r}, which `tauri.conf.json` does not "
            f"declare; it declares {sorted(labels)}"
        )

    def test_the_only_window_is_the_main_exit_window(self, exit_label, labels):
        """Composer dictation must not reintroduce a hidden window that keeps
        the desktop host alive after the user closes its main window."""
        assert exit_label == "main"
        assert labels == {exit_label}


class TestTheLabelIsNamedOnce:
    def test_no_bare_main_literal_survives(self, source, exit_label):
        """Introducing the const and leaving a second literal for the same
        window re-creates the drift the const exists to prevent --
        `size_main_window` would keep looking up a window by a name the
        handler no longer uses."""
        bare = re.findall(rf'"{re.escape(exit_label)}"', source)
        assert len(bare) == 1, (
            f"{exit_label!r} appears as a literal {len(bare)} times in lib.rs; "
            "every other use should be `MAIN_LABEL`"
        )
