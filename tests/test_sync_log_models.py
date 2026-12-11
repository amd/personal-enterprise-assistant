# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Sync logs preserve dotted model names and report the providers used by active jobs."""

from __future__ import annotations

import pytest

from chief_of_staff.config import ModelSpec, Provider, Settings, Tag
from chief_of_staff.scheduler import jobs


class FakeResponse:
    def __init__(self, body: dict) -> None:
        self._body = body

    def json(self) -> dict:
        return self._body


@pytest.fixture
def logged(monkeypatch):
    lines: list[tuple[str, str]] = []
    monkeypatch.setattr(
        jobs, "log_line", lambda text, level="info", **_: lines.append((text, level))
    )
    return lines


@pytest.fixture
def system_info(monkeypatch):
    """`/api/v1/system-info` with two example gateway registrations."""
    asked: list[str] = []

    def get(url, **_kwargs):
        asked.append(url)
        return FakeResponse({
            "cloud": {
                "providers": [
                    {"name": "example-default", "models_discovered": 40},
                    {"name": "example-team", "models_discovered": 16},
                ]
            }
        })

    monkeypatch.setattr("httpx.get", get)
    monkeypatch.setattr(
        "chief_of_staff.auth.secrets.SecretStore",
        lambda: type("Store", (), {"get": staticmethod(lambda _key: None)})(),
    )
    return asked


@pytest.fixture
def settings(tmp_path):
    settings = Settings(data_dir=tmp_path)
    settings.models.cloud_provider_name = "example-default"
    settings.models.assignments[Tag.SUMMARIZE] = ModelSpec(
        provider=Provider.CLOUD, model="Summary-1.3-Small", provider_name="example-team"
    )
    settings.models.assignments[Tag.RANK] = ModelSpec(provider=Provider.CLOUD, model="gpt-6-sol")
    return settings


class TestCloudProviderLines:
    def test_a_dotted_bare_model_is_not_read_as_a_provider(
        self, settings, logged, system_info
    ):
        jobs._log_cloud_providers(settings, "http://lemonade")

        text = [line for line, _ in logged]
        assert not [line for line in text if "Summary-1" in line]
        assert not [line for line, level in logged if level == "error"]

    def test_both_registrations_in_use_are_actually_checked(
        self, settings, logged, system_info
    ):
        jobs._log_cloud_providers(settings, "http://lemonade")

        assert system_info == ["http://lemonade/api/v1/system-info"]
        assert ("cloud example-team: connected, 16 models", "info") in logged
        # `gpt-6-sol` has no dot and no `provider_name`; it is served by the
        # default registration, which used to be skipped entirely.
        assert ("cloud example-default: connected, 40 models", "info") in logged

    def test_a_registration_that_is_really_missing_is_still_reported(
        self, settings, logged, system_info
    ):
        settings.models.assignments[Tag.RANK] = ModelSpec(
            provider=Provider.CLOUD, model="gpt-6-sol", provider_name="elsewhere"
        )
        jobs._log_cloud_providers(settings, "http://lemonade")
        assert ("cloud elsewhere: not set up", "error") in logged


class TestModelPlanLine:
    def test_a_dotted_bare_model_keeps_its_whole_name(self, settings, logged):
        jobs._log_model_plan(
            settings, base_url="", extract=True, narrate=True, review=False
        )

        [(line, _)] = logged
        assert "briefing=Summary-1.3-Small (cloud)" in line
        assert "3-Small (cloud)" not in line.replace("Summary-1.3-Small", "")
        assert "rank=gpt-6-sol (cloud)" in line


class TestShortModel:
    @pytest.mark.parametrize(
        ("model", "provider", "expected"),
        [
            ("example-default.gpt-6-sol", "example-default", "gpt-6-sol"),
            ("Summary-1.3-Small", "example-team", "Summary-1.3-Small"),
            ("example-team.Summary-1.3-Small", "example-team", "Summary-1.3-Small"),
            # Another provider's prefix is not this one's to strip.
            ("example-default.gpt-6-sol", "example-team", "example-default.gpt-6-sol"),
            ("Qwen3-8B-GGUF", "", "Qwen3-8B-GGUF"),
        ],
    )
    def test_only_the_providers_own_prefix_is_stripped(self, model, provider, expected):
        assert jobs._short_model(model, provider) == expected
