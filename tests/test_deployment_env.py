# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from chief_of_staff.config import Settings, load_settings


def test_explicit_file_and_process_environment_precedence(tmp_path, monkeypatch):
    profile = tmp_path / ".env"
    profile.write_text("COS_TIMEZONE=UTC\nCOS_MODELS__EMBEDDING_DIM=256\n", encoding="utf-8")
    monkeypatch.setenv("COS_DEPLOYMENT_FILE", str(profile))
    monkeypatch.setenv("COS_TIMEZONE", "America/New_York")
    monkeypatch.delenv("COS_MODELS__EMBEDDING_DIM", raising=False)
    settings = load_settings()
    assert settings.timezone == "America/New_York"
    assert settings.models.embedding_dim == 256


def test_optional_machine_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("COS_DEPLOYMENT_FILE", raising=False)
    monkeypatch.delenv("COS_TIMEZONE", raising=False)
    monkeypatch.setenv("ProgramData", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user"))
    assert load_settings() == Settings()
    profile = tmp_path / "ChiefOfStaff" / "deployment.env"
    profile.parent.mkdir()
    profile.write_text("COS_TIMEZONE=UTC\n", encoding="utf-8")
    assert load_settings().timezone == "UTC"


def test_installed_profile_precedes_machine_default(tmp_path, monkeypatch):
    monkeypatch.delenv("COS_DEPLOYMENT_FILE", raising=False)
    monkeypatch.delenv("COS_TIMEZONE", raising=False)
    for variable, zone in [("ProgramData", "UTC"), ("LOCALAPPDATA", "America/New_York")]:
        directory = tmp_path / variable
        monkeypatch.setenv(variable, str(directory))
        profile = directory / "ChiefOfStaff" / "deployment.env"
        profile.parent.mkdir(parents=True)
        profile.write_text(f"COS_TIMEZONE={zone}", encoding="utf-8")
    assert load_settings().timezone == "America/New_York"
