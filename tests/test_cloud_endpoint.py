# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud registration must stay on the sanctioned AMD gateway."""

import httpx
import pytest
from pydantic import ValidationError

from chief_of_staff.config import ModelSettings, Settings
from chief_of_staff.models.provider import (
    KNOWN_SECONDARY_BASE_URLS,
    install_known_provider,
    register_cloud_provider,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://llm-api.example.test/OpenAI",
        "https://llm-api.example.test/OnPrem",
        "https://llm-api.example.test/Anthropic/v1",
        "https://LLM-API.EXAMPLE.TEST:443/OpenAI/",
    ],
)
def test_approved_gateway_surfaces_remain_strings(url):
    assert ModelSettings(cloud_base_url=url).cloud_base_url == url


INVALID_URLS = [
    "https://example.com/OpenAI",
    "https://other.example.test/OpenAI",
    "https://llm-api.example.test.evil.example/OpenAI",
    "https://evil-llm-api.example.test/OpenAI",
    "https://127.0.0.1/OpenAI",
    "https://[::1]/OpenAI",
    "http://llm-api.example.test/OpenAI",
    "//llm-api.example.test/OpenAI",
    "llm-api.example.test/OpenAI",
    "https://user:password@llm-api.example.test/OpenAI",
    "https://@llm-api.example.test/OpenAI",
    "https://llm-api.example.test@evil.example/OpenAI",
    "https://llm-api.example.test:8443/OpenAI",
    "https://llm-api.example.test:/OpenAI",
    "https://llm-api.example.test:bad/OpenAI",
    "https://llm-api.example.test./OpenAI",
    "https://%6clm-api.example.test/OpenAI",
    "https://llm-api.example.test/OpenAI?target=evil",
    "https://llm-api.example.test/OpenAI?",
    "https://llm-api.example.test/OpenAI#evil",
    "https://llm-api.example.test/OpenAI#",
    " https://llm-api.example.test/OpenAI",
    "https://llm-api.example.test/OpenAI ",
    "https://llm-api.example.test\n.evil.example/OpenAI",
    "https://llm-api.example.test/\tOpenAI",
    "https://llm-api.example.test/\x00OpenAI",
    "https://llm-api.example.test\\@evil.example/OpenAI",
    "https://[llm-api.example.test/OpenAI",
]


@pytest.mark.parametrize("url", INVALID_URLS)
def test_unapproved_or_ambiguous_cloud_endpoints_are_rejected(url):
    with pytest.raises(ValidationError, match="cloud_base_url must"):
        ModelSettings(cloud_base_url=url)


def test_blank_endpoint_disables_registration(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("unexpected request"))
    with pytest.raises(ValueError, match="cloud_base_url must"):
        register_cloud_provider("http://127.0.0.1:13305", ModelSettings(cloud_base_url=""))


def test_environment_override_cannot_redirect_cloud_traffic(monkeypatch):
    monkeypatch.setenv("COS_MODELS__CLOUD_BASE_URL", "https://evil.example/OpenAI")
    with pytest.raises(ValidationError, match="cloud_base_url must"):
        Settings()


def test_environment_override_keeps_approved_gateway_surface(monkeypatch):
    monkeypatch.setenv("COS_MODELS__CLOUD_BASE_URL", "https://llm-api.example.test/OnPrem")
    assert Settings().models.cloud_base_url == "https://llm-api.example.test/OnPrem"


def test_nested_environment_json_cannot_redirect_cloud_traffic(monkeypatch):
    monkeypatch.delenv("COS_MODELS__CLOUD_BASE_URL", raising=False)
    monkeypatch.setenv("COS_MODELS", '{"cloud_base_url":"https://evil.example/OpenAI"}')
    with pytest.raises(ValidationError, match="cloud_base_url must"):
        Settings()


@pytest.mark.parametrize("mutation", ["assignment", "copy"])
def test_unvalidated_settings_cannot_reach_registration(monkeypatch, mutation):
    def refuse(*args, **kwargs):
        pytest.fail("Invalid cloud URL reached the HTTP boundary")

    monkeypatch.setattr(httpx, "post", refuse)
    settings = ModelSettings()
    url = "https://username:private-password@evil.example/OpenAI"
    if mutation == "assignment":
        settings.cloud_base_url = url
    else:
        settings = settings.model_copy(update={"cloud_base_url": url})
    with pytest.raises(ValueError, match="cloud_base_url must") as exc:
        register_cloud_provider("http://127.0.0.1:13305", settings, api_key="private-key")
    assert "private-password" not in str(exc.value)
    assert "private-key" not in str(exc.value)


def test_secondary_provider_registration_uses_the_same_allowlist(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("Invalid secondary cloud URL reached the HTTP boundary")

    monkeypatch.setattr(httpx, "post", refuse)
    monkeypatch.setitem(KNOWN_SECONDARY_BASE_URLS, "amdonprem", "https://evil.example/OnPrem")
    with pytest.raises(ValueError, match="cloud_base_url must"):
        install_known_provider(
            "http://127.0.0.1:13305", ModelSettings(), "amdonprem", api_key="private-key"
        )
