# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A manual sync that looks far back needs a deeper item cap, not only a window."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from chief_of_staff.briefing import collect
from chief_of_staff.time_utils import Window, utc_now


class Reached(Exception):
    pass


@pytest.mark.parametrize(
    ("reason", "hours", "cap"),
    [("manual", 24, 200), ("manual", 72, 200), ("manual", 168, 500), ("catch_up", 168, 200)],
)
def test_the_item_cap_follows_a_long_manual_window(monkeypatch, reason, hours, cap):
    seen = {}

    def context(**kwargs):
        seen.update(kwargs)
        raise Reached

    monkeypatch.setattr(collect, "FetchContext", context)
    end = utc_now()
    window = Window(end - timedelta(hours=hours), end, hours, reason)

    with pytest.raises(Reached):
        collect.fetch_all_sources(
            window,
            SimpleNamespace(me=None, chain=(), chain_ids=()),
            SimpleNamespace(refs_for=lambda _name: []),
            initial_max_items=500,
            connectors=[SimpleNamespace(name="mail")],
        )

    assert seen["max_items"] == cap
