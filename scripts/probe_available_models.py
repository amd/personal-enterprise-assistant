# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What Lemonade reports as installed, and in what shape.

``GET /models`` answers with one row per *tag*, so the model names it carries
are the ones config already assigned -- never the ones you could switch to.
Adding "what is available" means reading Lemonade's own catalogue, and this
script pins what that catalogue actually looks like before any code depends
on it. Same reason as ``probe_router_metadata.py``: the API reference does not
say, and guessing produces a field that is silently always empty.

It prints two things the first version of this probe did not, both of which
turned out to decide whether a model is assignable at all:

* **The recipe/label breakdown.** The catalogue is not local-only. An early
  run against an install with no provider keys saw only local models; with
  keys set the same endpoint returns cloud rows carrying ``recipe: "cloud"``
  and the ``cloud_provider`` that discovered them. Treating every row as
  local is how a gateway model ends up drawn with a Desktop icon.
* **The cloud registrations and their wire formats**, from
  ``system-info.cloud.providers`` -- the only place that reports them, and
  the answer to whether the router can dispatch to a model at all. On this
  machine ``amdgw`` is Anthropic-wire and cannot be, while ``amdoai`` and
  ``instinct-coder`` can.

Run:  ./.venv/Scripts/python.exe scripts/probe_available_models.py
"""

from __future__ import annotations

import json

import httpx

from chief_of_staff.api.deps import lemonade_base_url
from chief_of_staff.auth.secrets import SecretStore


def main() -> None:
    base_url = lemonade_base_url()
    api_key = SecretStore().get("lemonade.api_key")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    response = httpx.get(f"{base_url}/api/v1/models", headers=headers, timeout=30.0)
    print(f"GET {base_url}/api/v1/models -> {response.status_code}")
    if response.status_code >= 400:
        print(response.text[:500])
        return

    payload = response.json() or {}
    print(f"top-level keys: {sorted(payload)}")

    rows = payload.get("data") or []
    print(f"count: {len(rows)}")
    if rows:
        print(f"per-row keys: {sorted(rows[0])}")
        print("\nfirst 5 rows:")
        for row in rows[:5]:
            print(json.dumps(row, indent=2)[:600])

    by_recipe: dict[str, int] = {}
    for row in rows:
        recipe = str(row.get("recipe") or "?")
        by_recipe[recipe] = by_recipe.get(recipe, 0) + 1
    print(f"\nby recipe: {by_recipe}")
    print(
        "without a 'chat' label: "
        f"{[r.get('id') for r in rows if 'chat' not in (r.get('labels') or [])]}"
    )
    print(
        "policy collections (never assignable -- the router itself): "
        f"{[r.get('id') for r in rows if r.get('recipe') == 'collection.router']}"
    )

    info = httpx.get(f"{base_url}/api/v1/system-info", headers=headers, timeout=30.0)
    providers = ((info.json() or {}).get("cloud") or {}).get("providers") or []
    print("\ncloud registrations (wire format decides routability):")
    for provider in providers:
        print(
            f"  {provider.get('name')}: wire={provider.get('wire_format')} "
            f"discovered={provider.get('models_discovered')} "
            f"base_url={provider.get('base_url')}"
        )


if __name__ == "__main__":
    main()
