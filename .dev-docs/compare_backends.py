# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Vulkan against ROCm for EmbeddingGemma 2, at one llama.cpp commit.

The branch runs this model on `llamacpp:rocm` because that was the only
backend whose build was new enough -- Lemonade pins `vulkan` to b11393, and
`gemma-embedding2` needs b11452+. That made ROCm look like a *requirement*,
with a real consequence: no NVIDIA machine and no CPU-only machine could
index images at all.

It is not a requirement. Current llama.cpp ships prebuilt Windows binaries
for both backends at the same commit, so the question "can Vulkan run this?"
needs no toolchain, only a download. This asks the two things that follow
from that:

* **Do they agree?** Cosine between the two backends' vectors for the same
  input. Different kernels and different accumulation orders are allowed to
  differ in the last bits; they are not allowed to differ in what they mean.
  Anything below ~0.999 would make the backend a property of the index rather
  than of the machine, and a corpus embedded on one could not be queried from
  the other.
* **What does it cost?** Wall-clock for the same batch, text and image.

Start both servers first (b11972 or newer, same build for both)::

    SNAP=~/.cache/huggingface/hub/models--unsloth--embeddinggemma-2-GGUF/snapshots/<hash>
    LLAMA_MEDIA_MARKER='<__media__>' ./vulkan/llama-server.exe --model "$SNAP/embeddinggemma-2-Q8_0.gguf" \
      --mmproj "$SNAP/mmproj-Q8_0.gguf" --embedding --pooling mean --port 18311 -b 8192 -ub 8192 &
    LLAMA_MEDIA_MARKER='<__media__>' ./rocm/llama-server.exe   ... --port 18312 ... &

    source .dev-docs/branch-env.sh && python -I .dev-docs/compare_backends.py
"""

from __future__ import annotations

import base64
import statistics
import sys
import time

import httpx
import numpy as np

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

BACKENDS = {"vulkan": 18311, "rocm": 18312}

# Long enough to be representative of a real chunk rather than a greeting --
# the indexer sends up to 3,000 characters.
TEXTS = [
    "Hybrid agentic compute fabric roadmap and NPU enablement planning across "
    "the client portfolio, covering customer engagement and developer tooling. " * 12,
    "The quarterly review covered memory bandwidth ceilings, the cache "
    "storage blocker, and the proposed routing architecture for decision models. " * 12,
    "Meeting notes: attendees agreed to defer the demo until the "
    "firmware fix lands, and to revisit the pricing model in the new year. " * 12,
]


def unit(vector: list[float]) -> np.ndarray:
    array = np.asarray(vector, dtype=np.float64)
    norm = np.linalg.norm(array)
    return array / (norm or 1.0)


def embed(port: int, payload: dict) -> tuple[list[np.ndarray], float]:
    started = time.monotonic()
    reply = httpx.post(
        f"http://127.0.0.1:{port}/v1/embeddings", json=payload, timeout=600
    )
    elapsed = time.monotonic() - started
    reply.raise_for_status()
    rows = reply.json()["data"]
    return [unit(row["embedding"]) for row in rows], elapsed


def two_pictures() -> list[bytes]:
    """Two different pictures from the real corpus -- deduped by hash, for the
    reason `can_lemonade_see.py` records: decks repeat a logo on every slide,
    and the same bytes twice proves nothing."""
    import hashlib
    from pathlib import Path

    from pptx import Presentation

    from chief_of_staff.cli import get_settings
    from chief_of_staff.storage.db import connect

    conn = connect(get_settings().db_path)
    blobs: list[bytes] = []
    seen: set[str] = set()
    for row in conn.execute(
        "SELECT item_key FROM items WHERE source='files' AND kind='pptx' LIMIT 40"
    ):
        path = Path(str(row["item_key"]).split(":", 2)[2])
        if not path.is_file():
            continue
        try:
            slides = Presentation(str(path)).slides
        except Exception:
            continue
        for slide in slides:
            for shape in slide.shapes:
                try:
                    image = shape.image
                except (AttributeError, ValueError):
                    continue
                if image.ext.lower() in ("png", "jpg", "jpeg") and len(image.blob) > 60_000:
                    digest = hashlib.sha256(image.blob).hexdigest()
                    if digest in seen:
                        continue
                    seen.add(digest)
                    blobs.append(image.blob)
                    if len(blobs) == 2:
                        return blobs
    return blobs


def main() -> None:
    print(f"{'':10} {'text (3 chunks)':>18} {'image (1)':>14}")

    vectors: dict[str, list[np.ndarray]] = {}
    images: dict[str, list[np.ndarray]] = {}
    timings: dict[str, tuple[float, float]] = {}

    pictures = two_pictures()
    if len(pictures) < 2:
        print("not enough distinct pictures in the corpus; image half skipped")

    for name, port in BACKENDS.items():
        try:
            rows, text_s = embed(port, {"input": TEXTS})
        except Exception as exc:
            print(f"{name:10} FAILED: {str(exc)[:80]}")
            continue
        vectors[name] = rows

        image_s = float("nan")
        if len(pictures) >= 2:
            shots = []
            started = time.monotonic()
            for blob in pictures:
                got, _ = embed(
                    port,
                    {
                        "input": [
                            {
                                "prompt_string": "<__media__>",
                                "multimodal_data": [base64.b64encode(blob).decode()],
                            }
                        ]
                    },
                )
                shots.extend(got)
            image_s = (time.monotonic() - started) / len(pictures)
            images[name] = shots

        timings[name] = (text_s, image_s)
        print(f"{name:10} {text_s:>15.2f}s {image_s:>13.2f}s")

    if len(vectors) < 2:
        print("\nNeed both backends to compare.")
        return

    print("\nAgreement between backends, per input:")
    sims = [float(a @ b) for a, b in zip(vectors["vulkan"], vectors["rocm"], strict=True)]
    for index, sim in enumerate(sims):
        print(f"  text {index}: cosine {sim:.6f}")
    print(f"  worst text: {min(sims):.6f}")

    if len(images) == 2:
        isims = [float(a @ b) for a, b in zip(images["vulkan"], images["rocm"], strict=True)]
        for index, sim in enumerate(isims):
            print(f"  image {index}: cosine {sim:.6f}")
        # The check that distinguishes "both work" from "both broken the same
        # way": two different pictures must still give two different vectors
        # on each backend (`AGENTS.md` #32).
        for name, shots in images.items():
            print(f"  {name}: two different pictures -> cosine {float(shots[0] @ shots[1]):.4f}")

    text_s = {k: v[0] for k, v in timings.items()}
    faster = min(text_s, key=lambda k: text_s[k])
    ratio = max(text_s.values()) / (min(text_s.values()) or 1)
    print(f"\n{faster} is {ratio:.2f}x faster on text")
    if all(not np.isnan(v[1]) for v in timings.values()):
        image_s = {k: v[1] for k, v in timings.items()}
        quick = min(image_s, key=lambda k: image_s[k])
        print(f"{quick} is {max(image_s.values()) / (min(image_s.values()) or 1):.2f}x faster on images")
    print(f"\n(text timings are one batch of {len(TEXTS)}; "
          f"median chunk here is {int(statistics.median(len(t) for t in TEXTS))} chars)")


if __name__ == "__main__":
    main()
