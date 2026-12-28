# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Voice configuration, and the seventh tag.

Two separate claims live here, and only one of them is about defaults.

``Tag.DICTATE`` is the cleanup step, and it is an ordinary chat call -- it is
dispatched directly like every other tag, so adding it only obliged the
default assignment table to gain an entry. (It used to also oblige a
generated router policy; see ``models/router.py`` for why that layer is gone.
A tag with no assignment was the old failure anyone could not see at runtime
-- a ``KeyError`` is still the one that would replace it.)

The ASR model is deliberately *not* a tag. Transcription is a different
endpoint (``/api/v1/transcriptions``), with no completion to dispatch -- the
same reasoning already recorded for the embedding model. It is configuration,
which is what ``VoiceSettings`` is, and its defaults are asserted whole rather
than field by field because the issue names the exact object a fresh install
must return.
"""

from __future__ import annotations

import pytest

from chief_of_staff.config import ModelSettings, Settings, Tag
from chief_of_staff.models.catalogue import is_dispatchable

pytestmark = pytest.mark.usefixtures("windows_speech_backends")

# Verbatim from the issue's acceptance criterion and the spec's HTTP surface.
FRESH_INSTALL = {
    "enabled": True,
    "hotkey": "Ctrl+Shift+Space",
    "asr_model": "Whisper-Base",
    "language": "en",
    "whispercpp_backend": "rocm",
}


class TestTheDictateTag:
    def test_it_exists(self):
        assert Tag.DICTATE.value == "dictate"

    def test_it_has_a_default_assignment(self):
        """Every member of ``Tag`` is indexed into ``assignments`` at call
        time, so a tag added without an entry is a ``KeyError`` at the first
        real call, not a missing feature."""
        assert Tag.DICTATE in ModelSettings().assignments

    def test_it_is_dispatchable(self):
        """No cloud row is registered on this machine, so a cloud assignment
        could not be confirmed here -- and transcript cleanup is short,
        latency-sensitive, and sees raw dictated speech, all reasons it is
        local."""
        assert is_dispatchable(ModelSettings(), Tag.DICTATE)


class TestVoiceSettings:
    def test_a_fresh_install_holds_exactly_the_documented_defaults(self, tmp_path):
        """Asserted as a whole object. A per-field check passes while an
        extra field nobody documented rides along into ``GET /voice/config``,
        which the issue pins to this exact JSON."""
        settings = Settings(data_dir=tmp_path, api_port=8765)
        assert settings.voice.model_dump() == FRESH_INSTALL
