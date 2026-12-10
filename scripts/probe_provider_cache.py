# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Spike: a cloud provider returning a cached response to a different prompt.

Observed against the `instinct-coder` registration serving `glm-5.2`
through a local Lemonade. Two prompts
that differ only in an embedded code come back with the *same* answer -- and the
answer is frequently a code from an entirely unrelated earlier request.
``usage.prompt_tokens`` is stale in the same way, reporting a value belonging to
the earlier call rather than to the prompt actually sent.

`amdoai.gpt-6-sol`, reached through the *same* Lemonade, the same endpoint and
the same request body, answers both correctly. That is what localises the fault
to the provider rather than to Lemonade's proxy or to the caller.

Why it matters beyond a quiz question: a briefing summariser sends a large,
different prompt every run. A stale response is not slow and raises no error --
it is a confident narrative about the wrong day's work. This was found because
a model assigned to that stage started returning text that did not match the
tasks it was given.

Run it:  python scripts/probe_provider_cache.py
Expect: the control model answers both; the suspect model repeats one answer.
"""

from __future__ import annotations

import sys
import time
import uuid

import httpx

BASE = "http://localhost:13305"
SUSPECT = "instinct-coder.glm-5.2"
CONTROL = "amdoai.gpt-6-sol"

# Deliberately identical in length and structure. Only the code differs, which
# is the whole point: nothing about the *shape* of these two requests differs,
# so a cache that keys on anything other than the content will collide them.
TEMPLATE = "The access code is {}. What is the access code? Reply with the code only."


def ask(model: str, prompt: str, api_key: str | None) -> tuple[int | None, str, int]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    started = time.monotonic()
    response = httpx.post(
        f"{BASE}/api/v1/chat/completions",
        headers=headers,
        timeout=180,
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_completion_tokens": 400,
        },
    )
    elapsed = int((time.monotonic() - started) * 1000)
    if response.status_code >= 400:
        return None, f"HTTP {response.status_code}: {response.text[:120]}", elapsed
    body = response.json()
    usage = body.get("usage") or {}
    text = body["choices"][0]["message"].get("content") or ""
    return usage.get("prompt_tokens"), " ".join(text.split())[:40], elapsed


def trial(model: str, api_key: str | None) -> bool:
    """Two prompts, two codes. Returns True if the model answered both."""
    print(f"\n{model}")
    codes = [uuid.uuid4().hex[:8].upper() for _ in range(2)]
    answers, correct = [], 0
    for code in codes:
        prompt = TEMPLATE.format(code)
        tokens, answer, elapsed = ask(model, prompt, api_key)
        hit = code in answer
        correct += hit
        answers.append(answer)
        print(
            f"  sent code {code}  prompt_tokens={tokens}  {elapsed:>6}ms  "
            f"answer={answer!r}  {'ok' if hit else '<-- WRONG'}"
        )
        time.sleep(1)

    if correct == 2:
        print("  -> both answered correctly")
        return True
    if answers[0] == answers[1]:
        print(f"  -> both requests returned the SAME answer {answers[0]!r}")
        if not any(code in answers[0] for code in codes):
            print("  -> and it belongs to NEITHER prompt: a response from an earlier request")
    return False


def main() -> int:
    try:
        httpx.get(f"{BASE}/api/v1/health", timeout=10).raise_for_status()
    except httpx.HTTPError as exc:
        print(f"No Lemonade on {BASE}: {exc}")
        return 1

    # Optional: only needed if this Lemonade requires a key.
    api_key = sys.argv[1] if len(sys.argv) > 1 else None

    print("Two prompts, identical in length and structure, differing only in the code.")
    print(f"Template: {TEMPLATE.format('<CODE>')}")

    control_ok = trial(CONTROL, api_key)
    suspect_ok = trial(SUSPECT, api_key)

    print("\n--- result ---")
    if control_ok and not suspect_ok:
        print(f"  {CONTROL:26} answered both  -- Lemonade and the caller are fine")
        print(f"  {SUSPECT:26} did not        -- the fault is in this provider")
        return 2
    if control_ok and suspect_ok:
        print("  Both answered correctly. Not reproduced on this run -- the cache may")
        print("  have expired. Re-run immediately after a first request to retry.")
        return 0
    print("  The control model also failed; investigate Lemonade or the network first.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
