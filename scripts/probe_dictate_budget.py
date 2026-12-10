# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How large a completion budget transcript cleanup actually needs.

Hard constraint #7 is the reason this exists. Qwen3 spends the completion
budget on a thinking pass *before* any content, so too small a ``max_tokens``
returns an empty ``content`` with ``finish_reason: "stop"`` -- success-shaped,
and indistinguishable from a real answer unless something looks. The recorded
measurements are 32 tokens -> ``""`` and 512 -> ``"pong"``, taken on a one-word
reply.

Cleanup is not a one-word reply. Its output is roughly as long as its input,
so the budget has to cover a paragraph of speech *plus* whatever thinking the
model does first, and it has two ways to fail rather than one:

* ``finish_reason: "stop"`` with empty content -- the whole budget went to
  thinking. Hard constraint #7's case.
* ``finish_reason: "length"`` with *partial* content -- the budget covered the
  thinking and ran out mid-sentence. This one is worse here than anywhere else
  in the application, because ``POST /voice/transcribe`` feeds ``SendInput``
  and spec §6 forbids partial insertion specifically: a user cannot tell a
  truncated transcript from a mis-heard one, and there is no human review
  between the model's output and the keystrokes.

So this sweeps real budgets against a real paragraph on the running Lemonade
and prints ``finish_reason``, the output token count and the text, with and
without ``/no_think``. It names ``Qwen3-8B-GGUF`` directly rather than routing
through ``user.cos-router``: the policy is not installed on this machine
(a routed call would fall through to ``default_model`` and measure the wrong
model), and the model named here is the one ``Tag.DICTATE`` is assigned to.

    ./.venv/Scripts/python.exe scripts/probe_dictate_budget.py
"""

from __future__ import annotations

import sys

import httpx

from chief_of_staff.api.routes.voice import CLEANUP_SYSTEM
from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.config import Tag, get_settings

BASE_URL = "http://localhost:13305"

# A realistic dictated paragraph: no punctuation, no capitalisation, a couple
# of self-corrections and a filler word, which is what Whisper hands back for
# continuous speech. Deliberately long -- the budget has to survive the worst
# ordinary case, not the average one.
TRANSCRIPT = (
    "okay so for tomorrow morning i need to follow up with the platform team "
    "about the migration schedule because they said the second window was "
    "going to slip and i want to know by how much before i tell anyone else "
    "um also please remind me to look at the open pull request on the indexer "
    "the one that changes the batching i think it is still waiting on review "
    "and then if there is time left i would like to go through the jira "
    "backlog and close out anything that has been sitting there since august "
    "because it is making the board unreadable"
)

# The spec sizes a one-minute utterance at ~2 MB of 16 kHz mono PCM, which is
# the longest thing ordinary dictation produces, and it is the case the
# shipped budget has to survive -- not the average one.
#
# Written out rather than built by repeating the paragraph above, which was
# the first attempt and measured the wrong thing: asked to "clean up" four
# identical paragraphs the model collapsed them to one and returned 538
# characters for a 2151-character input, with `finish_reason: "stop"`. That
# looks exactly like a comfortable budget and is in fact deduplication, so a
# repetitive fixture cannot answer this question at all.
LONG_TRANSCRIPT = (
    "okay so for tomorrow morning i need to follow up with the platform team "
    "about the migration schedule because they said the second window was "
    "going to slip and i want to know by how much before i tell anyone else "
    "um also please remind me to look at the open pull request on the indexer "
    "the one that changes the batching i think it is still waiting on review "
    "and then if there is time left i would like to go through the jira "
    "backlog and close out anything that has been sitting there since august "
    "because it is making the board unreadable "
    "separately i promised rachel i would send her the numbers from the "
    "september capacity review but i cannot find the spreadsheet she shared "
    "so either it is in a channel i am not in or she sent it over mail and i "
    "archived it either way i should just ask rather than keep looking "
    "there is also the question of whether we are doing the offsite in "
    "november or pushing it to january and i have opinions about that which i "
    "should probably write down before the planning meeting rather than "
    "improvising them in the room "
    "oh and the laptop refresh thing needs a decision by friday i keep "
    "forgetting it because it is not in any of my lists so put it somewhere i "
    "will actually see it "
    "last thing the build on the release branch has been red since monday and "
    "nobody has claimed it which usually means everyone thinks somebody else "
    "is on it so i will pick it up unless someone objects in the morning"
)

BUDGETS = (256, 512, 1024, 2048, 4096)


def ask(
    model: str, budget: int, system: str, transcript: str = ""
) -> dict[str, object]:
    response = httpx.post(
        f"{BASE_URL}/api/v1/chat/completions",
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": transcript or TRANSCRIPT},
            ],
            "temperature": 0.0,
            "max_tokens": budget,
        },
        headers={"Authorization": f"Bearer {SecretStore().get('lemonade.api_key')}"},
        timeout=600.0,
    )
    response.raise_for_status()
    payload = response.json()
    first = (payload.get("choices") or [{}])[0]
    usage = payload.get("usage") or {}
    return {
        "finish_reason": str(first.get("finish_reason") or ""),
        "content": str((first.get("message") or {}).get("content") or ""),
        "output_tokens": int(usage.get("completion_tokens") or 0),
        "input_tokens": int(usage.get("prompt_tokens") or 0),
    }


def main() -> int:
    model = get_settings().models.assignments[Tag.DICTATE].model
    print(f"model: {model}  (the model Tag.DICTATE is assigned to)")
    print(f"transcript: {len(TRANSCRIPT)} chars\n")

    for label, system in (
        ("with /no_think (as shipped)", CLEANUP_SYSTEM),
        ("without /no_think", CLEANUP_SYSTEM.replace(" /no_think", "")),
    ):
        print(f"== {label} ==")
        for budget in BUDGETS:
            try:
                result = ask(model, budget, system)
            except httpx.HTTPError as exc:
                print(f"  {budget:>5}  ERROR {exc}")
                continue
            content = str(result["content"])
            print(
                f"  {budget:>5}  finish_reason={result['finish_reason']!r:<10} "
                f"out={result['output_tokens']:<5} chars={len(content):<5} "
                f"{content[:90]!r}"
            )
        print()

    print(f"== a one-minute utterance, {len(LONG_TRANSCRIPT)} chars, as shipped ==")
    for budget in BUDGETS:
        try:
            result = ask(model, budget, CLEANUP_SYSTEM, LONG_TRANSCRIPT)
        except httpx.HTTPError as exc:
            print(f"  {budget:>5}  ERROR {exc}")
            continue
        content = str(result["content"])
        print(
            f"  {budget:>5}  finish_reason={result['finish_reason']!r:<10} "
            f"out={result['output_tokens']:<5} chars={len(content):<5} "
            f"{content[:70]!r}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
