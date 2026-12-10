# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Credential storage.

The size-routing here is not a nicety. Windows Credential Manager caps a blob
at 2560 bytes and keyring writes UTF-16, so a real Graph token -- measured at
5136 characters -- fails with ``error 1783: The stub received bad data``. These
tests pin the boundary so a future change cannot quietly reintroduce that.
"""

from __future__ import annotations

import sys

import pytest

from chief_of_staff.auth.secrets import KEYRING_MAX_CHARS, SecretStore, available

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="OS credential backends are Windows-specific here"
)


@pytest.fixture
def store():
    s = SecretStore(service="ChiefOfStaffTest")
    yield s
    for key in ("small", "large", "switch", "json", "random"):
        s.delete(key)


def test_backend_is_available():
    ok, name = available()
    assert ok, name


def test_small_value_roundtrips(store):
    store.set("small", "hunter2")
    assert store.get("small") == "hunter2"
    assert store.has("small")


def test_large_value_roundtrips(store):
    """A Graph-token-sized value. This is the case that used to fail outright."""
    value = "x" * 6000
    store.set("large", value)
    assert store.get("large") == value


def test_value_at_the_boundary(store):
    store.set("small", "y" * KEYRING_MAX_CHARS)
    assert store.get("small") == "y" * KEYRING_MAX_CHARS


def test_value_one_over_the_boundary(store):
    store.set("large", "z" * (KEYRING_MAX_CHARS + 1))
    assert store.get("large") == "z" * (KEYRING_MAX_CHARS + 1)


def test_shrinking_a_value_does_not_leave_a_stale_copy(store):
    """Both backends are consulted on read, so a leftover in the other one
    would silently win and return the old secret."""
    store.set("switch", "a" * 6000)
    store.set("switch", "small-now")
    assert store.get("switch") == "small-now"


def test_growing_a_value_does_not_leave_a_stale_copy(store):
    store.set("switch", "small-first")
    store.set("switch", "b" * 6000)
    assert store.get("switch") == "b" * 6000


def test_delete_removes_from_both_backends(store):
    store.set("large", "c" * 6000)
    store.delete("large")
    assert store.get("large") is None
    assert not store.has("large")


def test_missing_key_is_none(store):
    assert store.get("definitely-not-set") is None


def test_json_roundtrip(store):
    payload = {"access_token": "t" * 4000, "refresh_token": "r" * 1600, "expires_at": 1.5}
    store.set_json("json", payload)
    assert store.get_json("json") == payload


def test_corrupt_json_is_dropped_not_raised(store):
    """A corrupt blob must not wedge sign-in -- it should clear and re-auth."""
    store.set("json", "{not json")
    assert store.get_json("json") is None
    assert store.get("json") is None


def test_ensure_random_is_stable(store):
    first = store.ensure_random("random")
    assert store.ensure_random("random") == first
    assert len(first) > 20
