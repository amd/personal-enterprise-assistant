# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can EmbeddingGemma 2 embed a slide image into the same space as text?

Written to a file rather than passed with `python -c` on purpose: the media
marker is `<__media__>`, and a shell eats angle brackets and underscores in
ways that are hard to see in a transcript. An earlier inline attempt failed
with "number of media markers in text (0)" for exactly that reason.
"""

from __future__ import annotations

import base64
import pickle
import sys
from pathlib import Path

import httpx
import numpy as np

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

URL = "http://127.0.0.1:18297/v1/embeddings"
MARKER = "<__media__>"  # mtmd_default_marker()


def embed_text(text: str) -> np.ndarray:
    reply = httpx.post(URL, json={"input": [text]}, timeout=600)
    reply.raise_for_status()
    vector = np.asarray(reply.json()["data"][0]["embedding"], dtype=np.float32)
    return vector / np.linalg.norm(vector)


def embed_image(blob: bytes) -> np.ndarray:
    reply = httpx.post(
        URL,
        json={
            "input": [
                {
                    "prompt_string": MARKER,
                    "multimodal_data": [base64.b64encode(blob).decode()],
                }
            ]
        },
        timeout=600,
    )
    if reply.status_code != 200:
        raise RuntimeError(f"{reply.status_code}: {reply.text[:200]}")
    vector = np.asarray(reply.json()["data"][0]["embedding"], dtype=np.float32)
    return vector / np.linalg.norm(vector)


def main() -> None:
    print(f"marker being sent: {MARKER!r}  (len {len(MARKER)})")
    samples = pickle.loads(Path(".dev-docs/img_samples.pkl").read_bytes())
    blob = samples["png"]
    print(f"image: {len(blob) // 1024} KB png\n")

    vector = embed_image(blob)
    print(f"image embedded -> dim {len(vector)}")

    # The decisive check: two *different* images must not produce the same
    # vector. An endpoint that ignores the image returns the embedding of the
    # marker string itself, which is identical every time -- that is exactly
    # how the first attempt at this looked like a success.
    other = samples.get("jpg")
    if other is not None:
        second = embed_image(other)
        same = float(vector @ second)
        print(f"png vs jpg cosine: {same:.4f}  "
              f"{'<-- IDENTICAL, image is being ignored' if same > 0.999 else '(distinct, image is read)'}")

    print("\ntext queries against this one image:")
    for query in [
        "a diagram of a software architecture",
        "a photograph of a person smiling",
        "a chart with bars and numbers",
        "a screenshot of source code",
    ]:
        print(f"  {float(embed_text(query) @ vector):+.4f}  {query}")


if __name__ == "__main__":
    main()
