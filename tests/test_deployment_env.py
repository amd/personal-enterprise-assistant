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


def test_system_zone_is_used_when_no_override_is_configured(tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo

    import tzlocal

    profile = tmp_path / "deployment.env"
    profile.write_text("", encoding="utf-8")
    monkeypatch.setenv("COS_DEPLOYMENT_FILE", str(profile))
    monkeypatch.delenv("COS_TIMEZONE", raising=False)
    monkeypatch.setattr(tzlocal, "get_localzone", lambda: ZoneInfo("Asia/Kathmandu"))
    assert load_settings().timezone == "Asia/Kathmandu"

    def missing_zone():
        raise LookupError("unknown OS zone")

    monkeypatch.setattr(tzlocal, "get_localzone", missing_zone)
    assert load_settings().timezone == "UTC"


def test_briefing_trigger_uses_same_zone_as_settings(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from chief_of_staff.scheduler.service import Scheduler

    for zone in ("Asia/Kathmandu", "America/New_York"):
        settings = Settings(data_dir=tmp_path, timezone=zone, briefing_hour=7)
        scheduler = Scheduler(settings)
        scheduler.start(catch_up_now=False)
        try:
            scheduled = datetime.fromisoformat(scheduler.next_run())
            assert scheduled.tzinfo is not None
            local = scheduled.astimezone(ZoneInfo(zone))
            assert (local.hour, local.minute) == (7, 0)
        finally:
            scheduler.stop()
