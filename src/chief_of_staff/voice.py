# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Voice settings that outlive the process that changed them.

``PUT /voice/config`` is a settings change made while the service runs, which
is the same shape of problem ``models/assignments.py`` solves for a model
reassignment -- and three of its four failure modes apply here unchanged:

1. **The running process has to be told, without restarting.**
   ``get_settings`` is ``lru_cache``d and the obvious remedy -- clearing the
   cache -- is the wrong one. ``Scheduler`` and every live ``ModelRouter``
   captured the cached ``Settings`` object at startup; a fresh object would
   reach new callers only and strand those two on the old one forever. So the
   change is applied **in place**, by ``apply``, to the object already in the
   cache.

2. **It has to survive a restart.** Without ``hydrate``, ``PUT`` would write a
   row nobody ever reads: the next start would silently revert the hotkey
   while the database went on saying otherwise, and the UI would show the
   stored value until the user pressed the key and nothing happened. That is
   the failure this module's second half exists to prevent.

3. **Nothing is remembered that was not also applied.** The route applies
   first and stores second, so a stored value is always one that the process
   is already using.

The fourth -- installing a policy on Lemonade -- has no analogue: no router
rule is involved. Re-registering the global shortcut is this surface's
equivalent, and it lives on the Tauri side because that is where the
registration is.

**The whole object is stored, not just the changed fields.** This differs from
``ASSIGNMENTS_KEY`` on purpose. There, storing only overrides lets a later
release move a tag onto a better default for installs that never touched the
picker. Here the four fields are a user's deliberate configuration of their own
machine -- a hotkey the build changes out from under someone is a worse outcome
than a default they miss -- and the set is small and closed.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import Settings, VoiceSettings
from .events import emit
from .storage.settings_repo import VOICE_KEY, SettingsRepo


def apply(settings: Settings, voice: VoiceSettings) -> VoiceSettings:
    """Point ``settings`` at ``voice``, on the object already in use.

    Mutation in place is the point rather than an implementation detail; see
    this module's docstring. Returns the previous value so a caller can put it
    back if a later step fails.
    """
    previous = settings.voice
    for name, value in voice.model_dump().items():
        setattr(settings.voice, name, value)
    return previous.model_copy()


def merge(current: VoiceSettings, patch: dict[str, object]) -> VoiceSettings:
    """``current`` with ``patch`` applied, validated as a whole.

    The route accepts a partial object, so an absent field means "leave it"
    rather than "clear it" -- and validating the *result* rather than the patch
    is what keeps an untouched field from being dropped on the way through.
    """
    return VoiceSettings.model_validate({**current.model_dump(), **patch})


def store(conn: sqlite3.Connection, voice: VoiceSettings) -> None:
    SettingsRepo(conn).set(VOICE_KEY, voice.model_dump(mode="json"))


def hydrate(settings: Settings, conn: sqlite3.Connection) -> bool:
    """Apply the stored voice settings to ``settings``, in place.

    Returns whether anything moved. A stored document this build no longer
    understands is dropped rather than raised on, for the same reason
    ``SettingsRepo.get`` tolerates unparseable JSON: this runs during startup,
    and a settings row that cannot be read must not be why the service will
    not start. The user loses an override and gets the build's default, which
    is a working configuration.
    """
    stored = SettingsRepo(conn).get(VOICE_KEY)
    if not isinstance(stored, dict):
        return False
    try:
        voice = merge(settings.voice, dict(stored))
    except ValueError:
        emit("voice.settings_unreadable")
        return False
    if voice == settings.voice:
        return False
    apply(settings, voice)
    emit("voice.settings_applied", hotkey=voice.hotkey, enabled=str(voice.enabled))
    return True


# -- what we know about actually loading a speech model ---------------------
#
# **A model in the catalogue is not a model that runs.** Measured here, not
# feared: `Whisper-Base` reports `downloaded: true`, carries the
# `transcription` label and is listed by `GET /api/v1/models`, and loading it
# still fails --
#
#     whisper_vitisai_init: Exception during Vitis AI runner creation:
#       ERROR: Cannot open library flexmlrt.dll: The specified procedure
#       could not be found.
#
# -- because the only `whisper-server` build installed on this machine is the
# NPU one and its runtime is broken. So "present" and "usable" are different
# questions, and no catalogue field answers the second.
#
# The *only* honest way to answer it is to load the model, and loading is not
# free: `whispercpp` shares an NPU slot with `flm` and `ryzenai-llm` (hard
# constraint #23), so probing on every hotkey press would evict the embedding
# model and stop indexing. So nothing probes. The transcription path has to
# load the model anyway, and it reports what happened here; until it has run
# once, the answer is "not known", which is what `unverified` means and why it
# is not called `ready`.
#
# Process-local on purpose. A restart forgets, and forgetting degrades to
# `unverified` -- the state that promises nothing -- rather than to a stale
# `ready` that sends a user to dictate into a model that stopped loading when
# their driver changed.
_LOAD_OUTCOMES: dict[str, str | None] = {}


def remember_load(model: str, failure: str | None) -> None:
    """Record what happened the last time ``model`` was actually loaded.

    ``failure`` is ``None`` for a load that worked and the server's own
    message otherwise -- never a status code. "500" is not something a user
    can act on; "flexmlrt.dll: The specified procedure could not be found" is.
    """
    _LOAD_OUTCOMES[model] = failure


def load_state(model: str) -> tuple[str, str | None]:
    """``(state, detail)`` for ``model``, from what loading it has shown.

    One of ``"unverified"`` (never loaded in this process), ``"ready"`` or
    ``"unloadable"``. Returned as a pair rather than as two lookups so a
    caller cannot report a state without the detail that explains it.
    """
    if model not in _LOAD_OUTCOMES:
        return "unverified", None
    failure = _LOAD_OUTCOMES[model]
    return ("unloadable", failure) if failure else ("ready", None)


def forget_loads() -> None:
    """Drop every recorded outcome. For tests, and for a model reassignment."""
    _LOAD_OUTCOMES.clear()


def hydrate_from_disk(settings: Settings) -> bool:
    """``hydrate`` against this install's database, if there is one.

    A first run, a test process or anything pointed at a fresh data directory
    has no database yet, which is the normal case rather than an error -- the
    same contract ``models.assignments.hydrate_from_disk`` keeps.
    """
    path = Path(settings.db_path)
    if not path.exists():
        return False
    from .storage.db import get_connection

    try:
        return hydrate(settings, get_connection(path))
    except sqlite3.Error as exc:
        emit("voice.settings_unavailable", error=str(exc)[:200])
        return False
