# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The model catalogue: what exists, and what this application can call.

Used to be ``test_router_policy.py``, testing a ``collection.router`` policy
this project generated, installed and validated. Direct dispatch
(``models/router.py``) retired that mechanism; what is left to test is the
half that was never about the router -- which catalogue entries this
application can actually call from ``/chat/completions``, and how a cloud
model's registry name is built.

The live-server tests are skipped when no Lemonade is reachable, so the suite
stays runnable on a machine without one.
"""

from __future__ import annotations

import httpx
import pytest

from chief_of_staff.config import ModelSettings, ModelSpec, Provider, Tag, WireFormat
from chief_of_staff.models.assignments import spec_for
from chief_of_staff.models.catalogue import (
    CatalogueEntry,
    available_models,
    is_dispatchable,
    target_for,
)

LIVE_URL = "http://127.0.0.1:13305"


def lemonade_up() -> bool:
    try:
        return httpx.get(f"{LIVE_URL}/live", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


requires_lemonade = pytest.mark.skipif(not lemonade_up(), reason="no local Lemonade")


@pytest.fixture
def settings() -> ModelSettings:
    return ModelSettings()


def test_every_tag_is_dispatchable_by_default(settings):
    assert all(is_dispatchable(settings, tag) for tag in Tag)


def test_cloud_targets_are_namespaced(settings):
    """Cloud models are dot-namespaced by the provider that discovered them."""
    settings.assignments[Tag.RANK] = ModelSpec(provider=Provider.CLOUD, model="gpt-6-sol")
    assert target_for(settings, Tag.RANK).startswith(f"{settings.cloud_provider_name}.")
    assert "." not in target_for(settings, Tag.EXTRACT)


def test_every_tag_uses_the_same_local_model_on_first_run(settings):
    assert {target_for(settings, tag) for tag in Tag} == {"Qwen3-8B-GGUF"}
    assert all(settings.assignments[tag].provider is Provider.LEMONADE for tag in Tag)


def test_anthropic_wire_makes_cloud_tags_undispatchable(settings):
    """Switching the provider to the Anthropic surface must make every cloud
    tag undispatchable, rather than letting it dispatch into a 500."""
    settings.cloud_wire_format = WireFormat.ANTHROPIC
    settings.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="Claude")
    undispatchable = [t for t in Tag if not is_dispatchable(settings, t)]
    assert undispatchable, "cloud tags should become undispatchable"
    assert all(
        settings.assignments[t].provider is Provider.CLOUD for t in undispatchable
    )


def test_openai_wire_dispatches_everything(settings):
    """The default: the OpenAI surface is callable, so no tag is blocked."""
    assert settings.cloud_wire_format is WireFormat.OPENAI
    settings.assignments[Tag.RANK] = ModelSpec(provider=Provider.CLOUD, model="gpt-6-sol")
    assert all(is_dispatchable(settings, tag) for tag in Tag)


def test_reasoning_models_have_room_to_think(settings):
    """Qwen3 spends the same budget on thinking; too tight yields empty content
    with finish_reason=stop, which looks like success."""
    for tag in (Tag.CLASSIFY, Tag.EXTRACT):
        assert settings.assignments[tag].max_tokens >= 1024


def test_newer_gateway_models_use_max_completion_tokens(settings):
    """The gateway 426s on max_tokens for its newer deployments."""
    entry = CatalogueEntry(
        name="example.gpt-6-sol", model="gpt-6-sol", provider_name="example",
        recipe="cloud", downloaded=True, wire_format=WireFormat.OPENAI,
    )
    assert spec_for(settings, Tag.RANK, entry).budget_param == "max_completion_tokens"


def test_an_unrelated_malformed_provider_does_not_hide_valid_cloud_models(monkeypatch):
    def response(url: str, **_kwargs) -> httpx.Response:
        if url.endswith("/api/v1/system-info"):
            return httpx.Response(
                200,
                json={
                    "cloud": {
                        "providers": [
                            {"name": "valid", "wire_format": "openai"},
                            {},
                        ]
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "valid.example-model",
                        "labels": ["chat"],
                        "recipe": "cloud",
                        "downloaded": True,
                        "cloud_provider": "valid",
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", response)

    assert [entry.name for entry in available_models("http://lemonade")] == [
        "valid.example-model"
    ]


@pytest.mark.live_lemonade
@requires_lemonade
def test_live_a_direct_call_to_an_anthropic_wire_model_fails_at_the_endpoint(settings):
    """Locks in *why* an Anthropic-wire provider is refused at assignment
    time (``AssignmentRejected``, see ``models/assignments.py``): a direct
    call to one of its models dispatches straight into this.

    If this test ever starts passing a completion, the constraint has been
    lifted upstream and Anthropic-wire tags could be assigned again.
    """
    anthropic_target = "amdgw.Claude-Sonnet-5"
    if anthropic_target not in {
        m["id"] for m in httpx.get(f"{LIVE_URL}/api/v1/models", timeout=30).json()["data"]
    }:
        pytest.skip("no anthropic-wire provider registered")

    response = httpx.post(
        f"{LIVE_URL}/api/v1/chat/completions",
        json={
            "model": anthropic_target,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "ping"}],
        },
        timeout=60,
    )
    assert response.status_code == 400
    assert "wire format" in response.text


class TestPerTagProvider:
    """A single tag served by a second cloud registration.

    Several providers can be live on one Lemonade at once, each with its own
    base URL and key -- `amdoai`, `instinct-coder` and `amdgw` all are here.
    Cloud models are namespaced by whichever provider discovered them, so the
    registry name is what has to change, not the model string.
    """

    @staticmethod
    def _settings(**spec_kwargs):
        settings = ModelSettings()
        settings.assignments[Tag.RANK] = ModelSpec(provider=Provider.CLOUD, model="gpt-6-sol")
        settings.assignments[Tag.SUMMARIZE] = ModelSpec(
            provider=Provider.CLOUD, model="glm-5.2", **spec_kwargs
        )
        return settings

    def test_the_default_provider_is_used_when_none_is_named(self):
        settings = self._settings()
        assert target_for(settings, Tag.SUMMARIZE) == "amdoai.glm-5.2"

    def test_a_named_provider_namespaces_the_model(self):
        settings = self._settings(provider_name="instinct-coder")
        assert target_for(settings, Tag.SUMMARIZE) == "instinct-coder.glm-5.2"

    def test_other_tags_keep_the_default_provider(self):
        """The override is per assignment, not a global switch."""
        settings = self._settings(provider_name="instinct-coder")
        assert target_for(settings, Tag.RANK).startswith("amdoai.")

    def test_an_anthropic_wire_provider_is_not_dispatchable(self):
        """The trap this opened. `amdgw` is live on the same server and is
        Anthropic-wire; before per-tag providers existed, only the global
        setting mattered and it was always right. Now a tag can point at a
        provider this application cannot reach from `chat/completions` at
        all, and a direct call to it dispatches straight into a 500."""
        settings = self._settings(
            provider_name="amdgw", wire_format=WireFormat.ANTHROPIC
        )
        assert not is_dispatchable(settings, Tag.SUMMARIZE)

    def test_an_openai_wire_second_provider_is_dispatchable(self):
        settings = self._settings(
            provider_name="instinct-coder", wire_format=WireFormat.OPENAI
        )
        assert is_dispatchable(settings, Tag.SUMMARIZE)
