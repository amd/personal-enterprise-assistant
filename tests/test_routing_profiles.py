# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Deployment routing profiles are defaults, never writable deployment state."""

from __future__ import annotations

import json

import pytest

from chief_of_staff.deployment import ProfileError, read_deployment


def routing_document() -> dict[str, object]:
    local = {"kind": "local", "model": "Qwen3-8B-GGUF"}
    remote = {
        "kind": "gateway",
        "connectionId": "models",
        "route": "onprem",
        "model": "synthetic-enterprise-model",
    }
    jobs = {
        "classify": local,
        "extract": local,
        "associate": remote,
        "summarize": remote,
        "rank": remote,
        "code_review": remote,
        "chat": remote,
    }
    return {
        "schemaVersion": 1,
        "connections": [
            {
                "id": "models",
                "type": "gateway",
                "label": "Model service",
                "authMethod": "api-key",
                "endpoint": "https://models.example.test/v1",
                "routes": {
                    "onprem": {
                        "endpoint": "https://models.example.test/OnPrem",
                        "location": "onprem",
                    }
                },
            }
        ],
        "defaultProfile": "balanced",
        "routingProfiles": {
            "private": jobs,
            "balanced": jobs,
            "turbo": jobs,
        },
    }


def test_reads_all_profiles_and_resolves_a_named_gateway_route(tmp_path):
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(routing_document()), encoding="utf-8")

    profile = read_deployment(path)

    assert profile.default_profile == "balanced"
    assert profile.routing_profiles is not None
    target = profile.routing_profiles.balanced.associate
    assert target.connection_id == "models"
    assert target.route == "onprem"
    assert profile.connections[0].route_endpoint("onprem") == "https://models.example.test/OnPrem"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda document: document["routingProfiles"]["private"].__setitem__(
            "dictate", {"kind": "local", "model": "x"}
        ),
        lambda document: document["routingProfiles"]["private"]["rank"].__setitem__(
            "connectionId", "missing"
        ),
        lambda document: document["connections"][0]["routes"].__setitem__(
            "invalid", {"endpoint": "https://other.test/x"}
        ),
    ],
)
def test_rejects_incomplete_or_unsafe_routing_profiles(tmp_path, mutate):
    document = routing_document()
    mutate(document)
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ProfileError):
        read_deployment(path)
