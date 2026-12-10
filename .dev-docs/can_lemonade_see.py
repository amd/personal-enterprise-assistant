# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can the branch Lemonade embed an image, or is a separate server required?

This decides whether image indexing can ship through the same model host as
everything else, or whether it needs a second process -- which would be a
deployment question, not a code one.

**Two different images, asserted to give two different vectors.** That check is
not optional and not paranoia: with the media marker unpinned, llama-server
embeds the marker *string* instead of the picture and returns HTTP 200 with a
correctly-shaped 768-dimension vector. Every image then scores 1.000 against
every other. A test that only checks the status code and the dimension passes
with the feature completely broken (`AGENTS.md` #32).

    source .dev-docs/branch-env.sh && python -I .dev-docs/can_lemonade_see.py
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import httpx
import numpy as np

from chief_of_staff.auth.secrets import SecretStore

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

MARKER = "<__media__>"
LEMONADE = "http://127.0.0.1:14307/api/v1/embeddings"
LLAMA = "http://127.0.0.1:18297/v1/embeddings"


def two_pictures() -> list[bytes]:
    """Two **genuinely different** pictures out of the real corpus.

    The distinctness is checked by hash, and that is not fussiness -- without
    it this probe reports the exact failure it exists to detect. Decks repeat
    a logo or a template image on every slide, so "the first two pictures over
    60 KB" was twice the same bytes, embedding to cosine 1.0000, which this
    file then announced as the marker bug from `AGENTS.md` #32.

    It passed for weeks because the first deck in the scan happened to have
    two different images; adding shared documents and OneNote changed what
    `LIMIT 40` returns, and the probe started failing against a Lemonade that
    was working correctly. A check for one silent failure that contains
    another is worse than no check, because its output is trusted.
    """
    import hashlib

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
                # Big enough to be a real picture rather than a bullet glyph.
                if image.ext.lower() in ("png", "jpg", "jpeg") and len(image.blob) > 60_000:
                    digest = hashlib.sha256(image.blob).hexdigest()
                    if digest in seen:
                        continue
                    seen.add(digest)
                    blobs.append(image.blob)
                    if len(blobs) == 2:
                        return blobs
    return blobs


def ask(url: str, payload: dict, key: str | None) -> tuple[int, str, np.ndarray | None]:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        reply = httpx.post(url, json=payload, headers=headers, timeout=300)
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"[:150], None
    if reply.status_code != 200:
        return reply.status_code, reply.text[:200], None
    try:
        raw = np.asarray(reply.json()["data"][0]["embedding"], dtype=np.float32)
    except Exception as exc:
        return 200, f"unreadable body: {exc}"[:150], None
    norm = np.linalg.norm(raw)
    return 200, "", raw / norm if norm else raw


def probe(name: str, url: str, key: str | None, blobs: list[bytes], model: str = "") -> None:
    print(f"\n== {name} ==")
    vectors = []
    for index, blob in enumerate(blobs):
        payload: dict = {
            "input": [
                {"prompt_string": MARKER, "multimodal_data": [base64.b64encode(blob).decode()]}
            ]
        }
        # Lemonade routes by model name and 400s without one; the bare
        # llama-server has exactly one model loaded and takes none.
        if model:
            payload["model"] = model
        status, error, vector = ask(url, payload, key)
        if vector is None:
            print(f"  image {index}: HTTP {status} {error}")
            return
        vectors.append(vector)
        print(f"  image {index}: HTTP 200, dim {len(vector)}")

    similarity = float(vectors[0] @ vectors[1])
    print(f"  cosine(image 0, image 1) = {similarity:.4f}")
    if similarity > 0.999:
        print("  -> BROKEN. Two different pictures gave the same vector, so the")
        print("     marker string was embedded and not the image (AGENTS.md #32).")
    else:
        print("  -> WORKS. Different pictures give different vectors.")


def main() -> None:
    blobs = two_pictures()
    print(f"two pictures: {[len(b) for b in blobs]} bytes")
    if len(blobs) < 2:
        print("not enough pictures found")
        return
    probe("branch Lemonade (14307)", LEMONADE, SecretStore().get("lemonade.api_key"), blobs,
          model="user.embeddinggemma-2-vision")
    probe("llama-server with --mmproj (18297)", LLAMA, None, blobs)


if __name__ == "__main__":
    main()
