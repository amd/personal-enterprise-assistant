# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Spike: pin the exact `match.metadata` sub-schema for Lemonade's router.

The API reference lists `metadata` among the deterministic conditions and
documents the *request-side* field, but never shows a rule using one. This
probes `POST /api/v1/routing/validate` -- which does parser-level validation
without touching the model registry -- with each plausible shape and reports
which one both validates AND routes.

Run against a live Lemonade:  python scripts/probe_router_metadata.py
"""

from __future__ import annotations

import json
import sys

import httpx

BASE = "http://localhost:13305"
LOCAL = "Qwen3-8B-GGUF"
CLOUD = "vllm.qwen3-32b"  # any non-local name; the endpoint does not resolve it


def policy(match: dict) -> dict:
    return {
        "version": "1",
        "recipe": "collection.router",
        "components": [LOCAL, CLOUD],
        "routing": {
            "candidates": [LOCAL, CLOUD],
            "default_model": LOCAL,
            "rules": [{"id": "by-tag", "match": match, "route_to": CLOUD}],
        },
    }


CANDIDATES: dict[str, dict] = {
    "A flat key/equals":      {"metadata": {"key": "task", "equals": "rank"}},
    "B nested comparator":    {"metadata": {"task": {"equals": "rank"}}},
    "C bare pair":            {"metadata": {"task": "rank"}},
    "D key/any list":         {"metadata": {"key": "task", "any": ["rank", "chat"]}},
    "E key/exists":           {"metadata": {"key": "task", "exists": True}},
    "F name instead of key":  {"metadata": {"name": "task", "equals": "rank"}},
}


def probe(label: str, match: dict) -> None:
    body = {
        "policy": policy(match),
        "prompt": "anything",
        "metadata": {"task": "rank"},  # should make the rule fire
    }
    try:
        r = httpx.post(f"{BASE}/api/v1/routing/validate", json=body, timeout=30)
    except Exception as exc:
        print(f"{label:<24} TRANSPORT {type(exc).__name__}: {exc}")
        return

    if r.status_code != 200:
        detail = ""
        try:
            detail = r.json().get("error") or r.text
        except Exception:
            detail = r.text
        print(f"{label:<24} HTTP {r.status_code}  {str(detail)[:130]}")
        return

    d = r.json().get("decision", {})
    matched = d.get("matched_rule") or "-"
    fired = d.get("route_to") == CLOUD and not d.get("default_used")
    verdict = "MATCHED" if fired else "validated, did NOT match"
    print(
        f"{label:<24} 200  {verdict:<24} "
        f"route_to={d.get('route_to')} rule={matched} trace={json.dumps(d.get('trace', []))[:80]}"
    )


def negative_control() -> None:
    """The winning shape must NOT fire when the tag differs -- otherwise it is
    matching on something other than the value and the whole design is unsound."""
    print("\n--- negative control: same policy, metadata task=extract ---")
    for label, match in CANDIDATES.items():
        body = {"policy": policy(match), "prompt": "anything", "metadata": {"task": "extract"}}
        try:
            r = httpx.post(f"{BASE}/api/v1/routing/validate", json=body, timeout=30)
            if r.status_code != 200:
                continue
            d = r.json().get("decision", {})
            fired = d.get("route_to") == CLOUD and not d.get("default_used")
            print(f"{label:<24} fired={fired}  (want False)")
        except Exception as exc:
            print(f"{label:<24} ERROR {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    try:
        httpx.get(f"{BASE}/api/v1/health", timeout=10)
    except Exception as exc:
        sys.exit(f"Lemonade not reachable at {BASE}: {exc}")

    print("--- positive: request metadata task=rank, rule targets rank ---")
    for label, match in CANDIDATES.items():
        probe(label, match)
    negative_control()
