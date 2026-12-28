# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The macOS credential vault, against a fake Keychain.

The live test at the end is opt-in: it runs ``/usr/bin/security`` against the login
keychain, under its own random service name.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid

import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from chief_of_staff.auth.keychain_vault import SECURITY, KeychainVault, SecurityCLI

SERVICE = "VaultTest"


class FakeKeychain:
    def __init__(self) -> None:
        self.keys: dict[str, bytes] = {}
        self.reads = 0

    def get(self, service):
        self.reads += 1
        return self.keys.get(service)

    def create(self, service, key):
        return self.keys.setdefault(service, key) is key


@pytest.fixture
def keychain():
    return FakeKeychain()


@pytest.fixture
def vault(tmp_path, keychain):
    return KeychainVault(root=lambda: tmp_path, keystore=keychain)


def test_a_graph_sized_token_survives_a_restart_and_is_not_on_disk(vault, keychain, tmp_path):
    token = "synthetic-token." * 400
    vault.set_password(SERVICE, "graph.token", token)

    reopened = KeychainVault(root=lambda: tmp_path, keystore=keychain)
    assert reopened.get_password(SERVICE, "graph.token") == token
    path = tmp_path / "vault" / f"{SERVICE}.vault"
    assert b"synthetic-token" not in path.read_bytes()
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600


def test_reads_reach_the_keychain_once(vault, keychain, tmp_path):
    vault.set_password(SERVICE, "a", "1")
    reopened = KeychainVault(root=lambda: tmp_path, keystore=keychain)
    keychain.reads = 0
    assert [reopened.get_password(SERVICE, "a") for _ in range(5)] == ["1"] * 5
    assert keychain.reads == 1


def test_another_process_s_write_is_seen_and_kept(vault, keychain, tmp_path):
    other = KeychainVault(root=lambda: tmp_path, keystore=keychain)
    vault.set_password(SERVICE, "a", "1")
    other.set_password(SERVICE, "b", "2")
    vault.set_password(SERVICE, "c", "3")
    assert [other.get_password(SERVICE, name) for name in "abc"] == ["1", "2", "3"]


def test_a_key_replaced_by_another_process_is_picked_up(vault, keychain, tmp_path):
    vault.set_password(SERVICE, "a", "1")
    keychain.keys.clear()
    other = KeychainVault(root=lambda: tmp_path, keystore=keychain)
    other.set_password(SERVICE, "a", "2")
    assert vault.get_password(SERVICE, "a") == "2"
    vault.set_password(SERVICE, "b", "3")
    assert other.get_password(SERVICE, "b") == "3"


def test_two_processes_minting_one_secret_agree(keychain, tmp_path):
    vaults = [KeychainVault(root=lambda: tmp_path, keystore=keychain) for _ in range(8)]
    results: list[str] = []
    threads = [
        threading.Thread(target=lambda v=v, i=i: results.append(v.setdefault(SERVICE, "t", str(i))))
        for i, v in enumerate(vaults)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 8
    assert len(set(results)) == 1


def test_delete_and_missing(vault):
    assert vault.get_password(SERVICE, "absent") is None
    vault.set_password(SERVICE, "a", "1")
    vault.delete_password(SERVICE, "a")
    assert vault.get_password(SERVICE, "a") is None
    with pytest.raises(PasswordDeleteError):
        vault.delete_password(SERVICE, "a")


@pytest.mark.parametrize("damage", ["key lost", "corrupt", "truncated"])
def test_an_unreadable_vault_is_set_aside_and_the_app_can_sign_in_again(
    vault, keychain, tmp_path, damage
):
    vault.set_password(SERVICE, "a", "1")
    path = tmp_path / "vault" / f"{SERVICE}.vault"
    if damage == "key lost":
        keychain.keys.clear()
    elif damage == "corrupt":
        path.write_bytes(path.read_bytes()[:-1] + b"\x00\x00")
    else:
        path.write_bytes(path.read_bytes()[:12])

    reopened = KeychainVault(root=lambda: tmp_path, keystore=keychain)
    assert reopened.get_password(SERVICE, "a") is None
    assert len(list(path.parent.glob("*.unreadable-*"))) == 1
    reopened.set_password(SERVICE, "a", "2")
    assert reopened.get_password(SERVICE, "a") == "2"


def test_a_locked_keychain_does_not_discard_the_vault(vault, tmp_path):
    vault.set_password(SERVICE, "a", "1")

    class Locked(FakeKeychain):
        def get(self, service):
            raise KeyringError("Keychain read failed (36)")

    with pytest.raises(KeyringError):
        KeychainVault(root=lambda: tmp_path, keystore=Locked()).get_password(SERVICE, "a")
    assert (tmp_path / "vault" / f"{SERVICE}.vault").is_file()


def test_a_failed_change_leaves_the_vault_alone(vault):
    vault.set_password(SERVICE, "a", "1")
    with pytest.raises(RuntimeError), vault._updating(SERVICE) as secrets:
        secrets["a"] = "lost"
        raise RuntimeError
    assert vault.get_password(SERVICE, "a") == "1"


@pytest.mark.parametrize("service", ["", "a b", "x -w y", "../x", "x\ny"])
def test_a_service_name_cannot_inject_a_command_or_a_path(vault, service):
    with pytest.raises(KeyringError):
        vault.set_password(service, "a", "1")


def test_a_missing_default_keychain_is_an_error_not_a_dialog(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[1])
        return subprocess.CompletedProcess(argv, 1, "", "could not be found")

    monkeypatch.setattr("chief_of_staff.auth.keychain_vault.subprocess.run", run)
    with pytest.raises(KeyringError, match="no default keychain"):
        SecurityCLI().create(SERVICE, b"k" * 32)
    assert calls == ["default-keychain"]


def test_the_key_is_never_on_the_command_line_or_in_an_error(monkeypatch):
    seen = {}

    def run(argv, *, input=None, **kwargs):
        if argv[1] == "default-keychain":
            return subprocess.CompletedProcess(argv, 0, "", "")
        seen["argv"], seen["input"] = argv, input
        return subprocess.CompletedProcess(argv, 1, "", input)

    monkeypatch.setattr("chief_of_staff.auth.keychain_vault.subprocess.run", run)
    with pytest.raises(KeyringError) as caught:
        SecurityCLI().create(SERVICE, b"k" * 32)
    key = seen["input"].split("-w ")[1].strip()
    assert key not in " ".join(seen["argv"])
    assert key not in str(caught.value)


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.environ.get("COS_LIVE_KEYCHAIN"),
    reason="Set COS_LIVE_KEYCHAIN=1 to use this Mac's login keychain",
)
def test_live_the_real_keychain_holds_the_key_without_a_prompt(tmp_path):
    service = f"ChiefOfStaffTest-{uuid.uuid4().hex}"
    try:
        KeychainVault(root=lambda: tmp_path).set_password(service, "a", "x" * 6000)
        # A different process, as after an app update.
        script = (
            "import sys, pathlib, json\n"
            "from chief_of_staff.auth.keychain_vault import KeychainVault\n"
            "v = KeychainVault(root=lambda: pathlib.Path(sys.argv[1]))\n"
            "print(json.dumps(len(v.get_password(sys.argv[2], 'a'))))\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), service],
            capture_output=True, text=True, timeout=30, check=True,
        )
        assert json.loads(done.stdout) == 6000
        assert SecurityCLI().create(service, b"n" * 32) is False
    finally:
        subprocess.run([SECURITY, "delete-generic-password", "-s", service], capture_output=True)
