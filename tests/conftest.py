# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Test-wide guards against a suite run changing the developer's real machine.

There is one guard here and it exists because the thing it prevents already
happened, repeatedly, and cost most of a day before anyone suspected the tests.

``test_sidecar_autostart`` patched ``SecretStore.get`` to return ``None`` so
its tests would not read the real Windows Credential Manager. It did not patch
``SecretStore.set``. So when code under test called ``ensure_random``, the
patched read reported "no key stored", a fresh ``token_urlsafe(32)`` was
minted, and the unpatched write put it in the **real** credential store --
over the key a running Lemonade had been started with.

The consequences were invisible and durable. Lemonade authenticates against the
key it was given at launch, so every later call returned 401 and the app
reported "Lemonade is not running" about a healthy process. It was attributed
to spontaneous key rotation for days; it was `pytest`. And the fixture made
things *worse* than no fixture at all -- unpatched, ``get`` would have returned
the real key and ``ensure_random`` would have written nothing.

A per-file fixture cannot prevent this class of bug, because the bug is a
fixture that patches half of an interface. The guard belongs where no test can
forget it.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import uuid
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def synthetic_legacy_gateway_pins(monkeypatch):
    """Exercise the shipped pin checks with a reserved test domain."""
    from chief_of_staff import config

    host = "llm-api.example.test"
    endpoint = f"https://{host}/OpenAI"
    monkeypatch.setattr(
        config, "LEGACY_GATEWAY_HOST_SHA256", hashlib.sha256(host.encode()).hexdigest()
    )
    monkeypatch.setattr(
        config, "LEGACY_GATEWAY_URL_SHA256", hashlib.sha256(endpoint.encode()).hexdigest()
    )


@pytest.fixture
def isolated_msi_lifecycle(tmp_path_factory):
    """Use an isolated Credential Manager service even when MSI launches the script."""
    service = f"ChiefOfStaffMsiTest-{uuid.uuid4().hex}"
    packaging = Path(__file__).resolve().parents[1] / "packaging"
    helper = packaging / "msi-actions.cs"
    content = helper.read_text(encoding="utf-8")
    production = 'private const string CredentialService = "ChiefOfStaff";'
    assert content.count(production) == 1, "Refuse to run without credential isolation"
    isolated = tmp_path_factory.mktemp("msi-lifecycle") / helper.name
    isolated.write_text(
        content.replace(production, f'private const string CredentialService = "{service}";'),
        encoding="utf-8-sig",
    )
    executable = isolated.with_name("CosMsiActions.exe")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run(
        [
            compiler, "/nologo", "/target:winexe", "/platform:x64", f"/out:{executable}",
            f"/resource:{packaging / 'msi-lifecycle.ps1'},CosMsiLifecycle",
            f"/resource:{packaging / 'lifecycle.ps1'},CosLifecycle",
            isolated,
        ],
        check=True,
    )
    return executable, service


@pytest.fixture(scope="session", autouse=True)
def never_touch_the_real_installation(tmp_path_factory):
    """Point every ``get_settings()`` at a throwaway directory.

    ``get_settings()`` builds a fresh ``Settings`` on each call, reading
    ``COS_*`` from the environment -- so anything that reaches for global
    configuration rather than being handed it resolves to the developer's real
    installation. Several things do: ``FilesConnector.is_configured`` reads the
    scopes table, ``files._stored_fingerprints`` reads the items table, and the
    shared-documents cache is placed under ``data_dir``.

    The effect was not theoretical. A sync test builds *every registered*
    connector and calls ``fetch``, so the suite was crawling the developer's
    real OneDrive -- visible as openpyxl warnings about cells in their actual
    spreadsheets -- and, once a connector for shared documents existed,
    downloaded 176 files totalling 1.14 GB into the real install. Twice.

    Session-scoped, because it has to be set before the first ``Settings`` is
    built; a function-scoped ``monkeypatch`` runs too late for anything read at
    import. Tests that want a specific data directory still set their own, and
    this is only the floor.
    """
    home = tmp_path_factory.mktemp("cos-test-home")
    previous = os.environ.get("COS_DATA_DIR")
    os.environ["COS_DATA_DIR"] = str(home)

    # An *empty but valid* installation, not merely an empty directory. Routes
    # resolve their connection through `api.deps.db_dep`, which reads global
    # settings rather than the `Settings` the app was built with -- so a test
    # that passes `Settings(data_dir=tmp_path)` still queries whatever
    # `COS_DATA_DIR` names. That is how an auth test came to assert against
    # the developer's real task list, and it only surfaced when this fixture
    # moved the target. Migrating here keeps those tests meaningful without
    # pretending the wiring is fixed.
    from chief_of_staff.config import get_settings
    from chief_of_staff.storage.db import connect
    from chief_of_staff.storage.migrate import migrate

    settings = get_settings()
    settings.ensure_dirs()
    migrate(connect(settings.db_path))

    yield home
    if previous is None:
        os.environ.pop("COS_DATA_DIR", None)
    else:
        os.environ["COS_DATA_DIR"] = previous


@pytest.fixture(autouse=True)
def never_download_from_graph(monkeypatch):
    """Make a real file download fail loudly rather than land on disk.

    ``GraphClient.download`` is the one call in the codebase that writes
    hundreds of megabytes, and the connector that uses it runs on every sync --
    which means it runs in any test that exercises a sync. Blocked here rather
    than left to each test file to remember, for the same reason the credential
    guard below is central: the failure is silent, expensive, and lands outside
    the repository where no cleanup step would find it.

    A test that genuinely exercises downloading patches this itself.
    """

    def refuse(self, path: str, **kwargs: object) -> bytes:
        raise AssertionError(
            f"A test tried to download {path!r} from Graph. That transfers real "
            "files into the data directory. Patch GraphClient.download in the "
            "test, or stub the connector."
        )

    monkeypatch.setattr(
        "chief_of_staff.integrations.graph.client.GraphClient.download", refuse
    )


@pytest.fixture(autouse=True)
def never_read_from_graph(monkeypatch):
    """Make a real Graph *read* fail loudly, the way downloads already do.

    ``never_download_from_graph`` below covers the expensive writes to disk.
    It does not cover reads, and reads turned out to be their own problem: a
    sync test builds *every registered* connector and calls ``fetch``, so each
    new API-backed source adds its whole call pattern to every such test.

    Measured when ``onenote`` was registered. It walks notebooks, then
    sections, then pages, then page bodies -- around 460 requests against the
    real tenant -- and the suite went from **97 seconds to 963**. Nothing
    failed; it was simply sixteen minutes of somebody's live notebooks being
    read on every run.

    Patched at ``GraphClient.request``, which is the single chokepoint under
    ``get``, ``post`` and ``paged``, so one guard covers all three. Tests that
    genuinely exercise a Graph call inject a fake client instead -- which is
    what every connector test here already does -- or patch this themselves.
    """

    def refuse(self, method: str, path: str, **kwargs: object) -> object:
        raise AssertionError(
            f"A test made a real Graph {method} to {path!r}. That reads the "
            "developer's live tenant and costs the suite minutes. Inject a "
            "fake client into the connector, or patch GraphClient.request."
        )

    monkeypatch.setattr(
        "chief_of_staff.integrations.graph.client.GraphClient.request", refuse
    )


@pytest.fixture(autouse=True)
def never_write_to_the_real_credential_store(monkeypatch):
    """Make a real credential write fail loudly instead of silently landing.

    Patched at ``keyring`` rather than at ``SecretStore``, deliberately: that
    is the lowest layer, so it also catches code that constructs its own
    un-injected ``SecretStore()`` -- which is exactly how the write got through
    the first time. A test that genuinely needs to exercise storage should
    patch ``keyring.set_password`` itself, which overrides this.

    Reads are left alone. A test reading the developer's real key is untidy,
    but it changes nothing; this guard is about damage, not purity.
    """

    import keyring

    from chief_of_staff.auth.secrets import SERVICE

    real = keyring.set_password

    def guarded(service: str, username: str, password: str) -> None:
        # Only the *application's* service is protected. `test_secrets.py`
        # exercises the real backend deliberately, under its own service name
        # and with its own cleanup -- that is correct isolation and must keep
        # working, or the one file that tests credential storage would be the
        # one file that cannot.
        if service == SERVICE:
            raise AssertionError(
                f"A test tried to write {username!r} to the real credential "
                f"store under the application's own service ({service!r}). "
                "That overwrites the developer's credentials -- it is how the "
                "Lemonade API key kept being replaced mid-session. Use a "
                "distinct service name, or patch the store in the test.\n"
                "Watch for fixtures that patch only SecretStore.get: a patched "
                "read that reports 'no key' makes ensure_random mint one and "
                "write it for real."
            )
        real(service, username, password)

    monkeypatch.setattr("keyring.set_password", guarded)
