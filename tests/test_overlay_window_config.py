# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Dictation is confined to the trusted main composer, not a second window."""

from __future__ import annotations

import json
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
NATIVE = DESKTOP / "src-tauri"


def test_only_the_main_window_is_declared():
    config = json.loads((NATIVE / "tauri.conf.json").read_text(encoding="utf-8"))
    assert [window["label"] for window in config["app"]["windows"]] == ["main"]
    for path in (NATIVE / "capabilities").glob("*.json"):
        capability = json.loads(path.read_text(encoding="utf-8"))
        assert capability["windows"] == ["main"]


def test_no_overlay_build_entry_remains():
    assert not (DESKTOP / "overlay.html").exists()
    assert not (DESKTOP / "src" / "overlay.tsx").exists()
    assert "overlay.html" not in (DESKTOP / "vite.config.ts").read_text(encoding="utf-8")


def test_native_shortcut_only_activates_the_main_composer():
    source = (NATIVE / "src" / "voice.rs").read_text(encoding="utf-8")
    assert 'get_webview_window("main")' in source
    assert ".set_focus()" in source
    assert ".emit(HOTKEY_EVENT" in source
    for removed in (
        "SendInput",
        "Clipboard",
        "GetForegroundWindow",
        "ForegroundTarget",
        "type_text",
        "set_overlay",
    ):
        assert removed not in source


def test_microphone_permission_is_scoped_to_main():
    source = (NATIVE / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "kind == PermissionKind::Microphone && webview.label() == MAIN_LABEL" in source
    assert "PermissionResponse::Default" in source
    assert "voice::type_text" not in source
    assert "voice::set_overlay" not in source


def test_native_startup_does_not_override_a_persisted_disabled_shortcut():
    source = (NATIVE / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "voice::register(" not in source
