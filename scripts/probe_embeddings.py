# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Spike: find a usable embedding model, and pin what it returns.

Three things are unknown from here and all of them are load-bearing:

1. **Which path.** Our code talks to ``/api/v1/...`` and that demonstrably
   works; the current docs write every example as ``/v1/...``. Probably both are
   served, but "probably" is how hard constraint #5 got written.
2. **Which model.** ``/api/v1/embeddings`` is only available on ``llamacpp`` and
   ``flm`` recipes -- ONNX/OGA models do not support it -- and we cannot know
   from source what is installed on this machine.
3. **What dimension.** ``item_vectors`` stores ``dim`` per row so vectors from
   different models are never compared, but the *default* has to come from
   somewhere real.

It also answers the question the config comment will need to justify: does
loading an embedding model evict the chat model? ``max_loaded_models`` defaults
to 1 but is documented as per *type* slot, and Embedding is its own type
alongside LLM -- so it should not. That is a claim about a running server, not
about a document, which is the only reason this file exists.

Run against a live Lemonade:  python scripts/probe_embeddings.py
"""

from __future__ import annotations

import json
import sys
import time

import httpx

BASE = "http://localhost:13305"
TIMEOUT = 120.0

# Two inputs, not one: a single-element reply tells you nothing about whether
# batching works, and batching is how the indexer will actually call this.
SAMPLES = ["the router change Fernando asked about", "lunch on Thursday"]


def get(path: str) -> tuple[int, object]:
    try:
        response = httpx.get(f"{BASE}{path}", timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        return 0, f"unreachable: {exc}"
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, response.text[:200]


def post(path: str, body: dict) -> tuple[int, object, float]:
    started = time.monotonic()
    try:
        response = httpx.post(f"{BASE}{path}", json=body, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        return 0, f"unreachable: {exc}", 0.0
    elapsed = (time.monotonic() - started) * 1000
    try:
        return response.status_code, response.json(), elapsed
    except ValueError:
        return response.status_code, response.text[:200], elapsed


def models() -> list[dict]:
    """Every registered model, from whichever path answers."""
    for path in ("/api/v1/models", "/v1/models"):
        status, payload = get(path)
        if status == 200 and isinstance(payload, dict):
            print(f"  models listed at {path}")
            data = payload.get("data")
            return [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []
    print("  ! could not list models at either path")
    return []


def loaded() -> set[str]:
    """What is resident right now, for the eviction check. Best effort."""
    for path in ("/api/v1/ps", "/api/ps"):
        status, payload = get(path)
        if status == 200 and isinstance(payload, dict):
            entries = payload.get("models") or payload.get("data") or []
            if isinstance(entries, list):
                return {
                    str(e.get("name") or e.get("id") or e.get("model"))
                    for e in entries
                    if isinstance(e, dict)
                }
    return set()


def labels_of(model: dict) -> list[str]:
    raw = model.get("labels")
    return [str(x) for x in raw] if isinstance(raw, list) else []


def main() -> int:
    status, health = get("/api/v1/health")
    if status != 200:
        print(f"Lemonade is not answering on {BASE} ({status}). Start it first.")
        return 1
    print(f"Lemonade up: {json.dumps(health)[:160]}\n")

    print("Registered models:")
    every = models()
    embedders = [m for m in every if "embeddings" in labels_of(m)]
    for model in embedders:
        name = model.get("id") or model.get("name")
        print(f"  - {name}  recipe={model.get('recipe', '?')}  labels={labels_of(model)}")
    if not embedders:
        print("  (none labelled `embeddings`)")
        print("\nNothing to probe. Install one, e.g.:")
        print("  lemonade pull nomic-ai/nomic-embed-text-v1-GGUF   # llamacpp, GPU")
        print("  flm list                                          # FLM/NPU candidates")
        return 2

    before = loaded()
    print(f"\nResident before: {sorted(before) or '(unknown -- no ps endpoint)'}")

    print("\nProbing each embedder (first call loads the model; timing the second):")
    working: list[tuple[str, int, float, str]] = []
    for model in embedders:
        name = str(model.get("id") or model.get("name"))
        for path in ("/api/v1/embeddings", "/v1/embeddings"):
            body = {"model": name, "input": SAMPLES, "encoding_format": "float"}
            # Warm-up, discarded. A cold call pays the model load, and on a
            # backend that had to evict something to make room it pays the
            # eviction too -- which made a 43ms model look like 2477ms purely
            # because the probe ran twice in a different order. Indexing is a
            # long batch job, so warm throughput is the number that matters.
            cold_status, _, cold_ms = post(path, body)
            status, payload, ms = post(path, body)
            if cold_status == 200:
                print(f"  {name}: {cold_ms:.0f}ms cold (model load), then:")
            if status != 200 or not isinstance(payload, dict):
                print(f"  {name} via {path}: HTTP {status} {str(payload)[:120]}")
                continue

            rows = payload.get("data")
            if not isinstance(rows, list) or not rows:
                print(f"  {name} via {path}: 200 but no data -- registered and useless")
                break

            vectors = [r.get("embedding") for r in rows if isinstance(r, dict)]
            dims = {len(v) for v in vectors if isinstance(v, list)}
            if len(vectors) != len(SAMPLES):
                print(f"  ! {name}: sent {len(SAMPLES)} inputs, got {len(vectors)} vectors")
            if len(dims) != 1:
                print(f"  ! {name}: inconsistent dimensions {dims}")
                break

            dim = dims.pop()
            recipe = str(model.get("recipe", "?"))
            print(f"  {name}: dim={dim} recipe={recipe} {ms:.0f}ms for {len(SAMPLES)} inputs")
            working.append((name, dim, ms, recipe))
            break

    after = loaded()
    if before or after:
        evicted = before - after
        print(f"\nResident after:  {sorted(after) or '(unknown)'}")
        print(f"Evicted by loading an embedder: {sorted(evicted) or 'nothing'}")
        if evicted:
            print("  ^ this matters: an embedder that evicts the chat model makes")
            print("    background indexing cost a model reload on the next briefing.")

    if not working:
        print("\nNo embedder produced a usable vector.")
        return 2

    best = min(working, key=lambda w: w[2])
    print("\n--- put these in ModelSettings ---")
    print(f'  embedding_model: str = "{best[0]}"')
    print(f"  embedding_dim: int = {best[1]}")
    print(f"  # recipe={best[3]}, {best[2]:.0f}ms for {len(SAMPLES)} inputs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
