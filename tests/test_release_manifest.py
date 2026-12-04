# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The feed must point to a complete, signed installer on the release host."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_manifest.py"


def manifest_builder():
    spec = importlib.util.spec_from_file_location("release_manifest", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_manifest


def test_feed_uses_uploaded_asset_url_and_signature():
    result = manifest_builder()(
        "0.2.3",
        "https://git.example.org/team/app/releases/download/v0.2.3/app.msi",
        "dXBkYXRlLXNpZ25hdHVyZQ==\n",
        "New installer",
    )
    assert result["version"] == "0.2.3"
    assert result["platforms"]["windows-x86_64-msi"]["url"].endswith("/v0.2.3/app.msi")
    assert result["platforms"]["windows-x86_64-msi"]["signature"] == "dXBkYXRlLXNpZ25hdHVyZQ=="


def test_feed_does_not_offer_an_msi_to_legacy_exe_clients():
    result = manifest_builder()(
        "0.2.3",
        "https://example.com/app.msi",
        "bXNp",
        "MSI installer",
    )
    assert result["platforms"]["windows-x86_64-msi"] == {
        "url": "https://example.com/app.msi",
        "signature": "bXNp",
    }
    assert set(result["platforms"]) == {"windows-x86_64-msi"}


@pytest.mark.parametrize(
    "url",
    ["https://example.com/app.exe", "https://example.com/app.zip"],
)
def test_non_msi_target_is_rejected(url):
    with pytest.raises(ValueError):
        manifest_builder()("0.2.3", url, "bXNp", "")


@pytest.mark.parametrize(
    "version,url,signature",
    [
        ("0.2.3", "http://example.com/app.msi", "c2ln"),
        ("0.2.3", "https://user:token@example.com/app.msi", "c2ln"),
        ("not-a-version", "https://example.com/app.msi", "c2ln"),
        ("0.2.3", "https://example.com/app.msi", ""),
        ("0.2.3", "https://example.com/app.msi", "not base64!"),
    ],
)
def test_invalid_or_secret_bearing_feed_is_rejected(version, url, signature):
    with pytest.raises(ValueError):
        manifest_builder()(version, url, signature, "")
