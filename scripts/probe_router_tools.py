# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Spike: does Lemonade's router pass tool-calling through to a cloud model?

The whole conversation agent rests on this. ``chat`` is assigned to a cloud
model, reached through ``user.cos-router`` like every other stage -- but the
router is documented for routing, not for proxying, and nothing says a
``tools`` array survives the hop or that ``tool_calls`` come back. If it does
not work, the agent has to call the gateway directly and ``chat`` stops going
through the router, which is a design decision and not a detail.

Three questions, in order of what they would cost us to get wrong:

1. Does a tool-bearing request routed to the cloud model return ``tool_calls``?
2. Does the route trace confirm it landed on the assigned model rather than
   falling through to ``default_model`` (a local one, silently)?
3. Does a second turn carrying a ``tool`` result round-trip?

Run against a live Lemonade:  python scripts/probe_router_tools.py
"""

from __future__ import annotations

import json
import sys

import httpx

sys.path.insert(0, "src")

from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.config import get_settings

BASE = "http://localhost:13305"
ROUTER = "user.cos-router"

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List the user's open tasks, highest priority first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "How many to return."}
                },
                "required": ["limit"],
            },
        },
    }
]


def post(body: dict, key: str | None) -> dict:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    response = httpx.post(
        f"{BASE}/api/v1/chat/completions", json=body, headers=headers, timeout=180
    )
    if response.status_code >= 400:
        return {"_error": f"HTTP {response.status_code}: {response.text[:400]}"}
    return dict(response.json())


def trace(payload: dict) -> str:
    route = payload.get("x_lemonade_route") or {}
    return (
        f"route_to={route.get('route_to', '?')} "
        f"rule={route.get('matched_rule', '?')} "
        f"default_used={route.get('default_used', '?')}"
    )


def main() -> int:
    settings = get_settings()
    key = SecretStore().get("lemonade.api_key")
    budget = settings.models.assignments[
        next(t for t in settings.models.assignments if t.value == "chat")
    ]
    print(f"chat is assigned to: {budget.provider.value}/{budget.model}")
    print(f"budget param: {budget.budget_param}\n")

    base = {
        "model": ROUTER,
        "metadata": {"task": "chat"},
        "route_trace": True,
        budget.budget_param: 1024,
    }

    # -- 1. does a tool-bearing request survive the hop? --------------------
    first = post(
        base
        | {
            "messages": [
                {
                    "role": "user",
                    "content": "What is on my task list? Use the tool; do not guess.",
                }
            ],
            "tools": TOOLS,
            "tool_choice": "auto",
        },
        key,
    )
    if "_error" in first:
        print(f"1. tool-bearing request: FAILED -- {first['_error']}")
        return 1

    message = (first.get("choices") or [{}])[0].get("message") or {}
    calls = message.get("tool_calls") or []
    print(f"1. tool-bearing request: ok ({trace(first)})")
    print(f"   tool_calls returned: {len(calls)}")
    if calls:
        fn = calls[0].get("function") or {}
        print(f"   name={fn.get('name')!r} args={fn.get('arguments')!r}")
    else:
        print(f"   content instead: {str(message.get('content'))[:200]!r}")

    # -- 2. did it actually land on the assigned model? --------------------
    route = first.get("x_lemonade_route") or {}
    if not route:
        print("2. route trace: ABSENT -- cannot tell which model ran this")
    elif route.get("default_used"):
        print(f"2. route trace: FELL THROUGH to {route.get('route_to')!r}")
    else:
        print(f"2. route trace: matched {route.get('matched_rule')!r} "
              f"-> {route.get('route_to')!r}")

    # -- 3. does a tool result round-trip? ---------------------------------
    if not calls:
        print("3. tool result round-trip: skipped (no tool call to answer)")
        return 0

    call_id = calls[0].get("id", "call_1")
    second = post(
        base
        | {
            "messages": [
                {"role": "user", "content": "What is on my task list?"},
                {"role": "assistant", "tool_calls": calls, "content": message.get("content")},
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(
                        [{"title": "Reply to Dana about the router policy", "priority": 82}]
                    ),
                },
            ],
            "tools": TOOLS,
        },
        key,
    )
    if "_error" in second:
        print(f"3. tool result round-trip: FAILED -- {second['_error']}")
        return 1
    reply = (second.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    print(f"3. tool result round-trip: ok ({trace(second)})")
    print(f"   {reply.strip()[:300]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
