# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import base64
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/sign_update_repository.py"
spec = importlib.util.spec_from_file_location("sign_update_repository", SCRIPT)
assert spec and spec.loader
signing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signing)


def test_policy_binds_only_the_repository_and_preserves_profile_settings():
    site = "https://test.example/team/repo"
    message = signing.policy(site)
    assert message == b"chief-of-staff/update-repository/v1\nhttps://test.example/team/repo"
    profile = signing.signed_profile("NAME=test\r\n", message, "YWJj")
    settings, field = profile.splitlines()
    assert settings == "NAME=test"
    marker, value = field.split("=", 1)
    assert marker == "COS_SIGNED_UPDATE_REPOSITORY"
    encoded, signature = value.split(".")
    assert base64.b64decode(encoded) == message
    assert signature == "YWJj"
    with pytest.raises(ValueError, match="existing update policy"):
        signing.signed_profile(profile, message, signature)


@pytest.mark.parametrize(
    "site",
    [
        "http://test.example/team/repo",
        "https://user@test.example/team/repo",
        "https://test.example/team/..",
        "https://test.example/team/repo?token=x",
    ],
)
def test_refuse_noncanonical_or_credential_bearing_repository(site):
    with pytest.raises(ValueError):
        signing.policy(site)
