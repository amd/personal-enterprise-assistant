# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Does text actually retrieve the *right* image? With ground truth.

Eyeballing "this score looks higher" proves nothing. This takes slides that
have both a picture and their own text, embeds the pictures, then uses each
slide's own text as the query. The correct answer is known: the image from the
same slide. Measures recall@1 over the set.

A multimodal model can place text and images in one space and still be useless
for retrieval if the two modalities occupy separate regions of it -- every
image is then closer to every other image than to any text, and ranking is by
modality rather than meaning. That shows up here as chance-level recall, and as
the gap between the image-image and text-image mean similarities.
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

from chief_of_staff.config import get_settings  # noqa: E402
from chief_of_staff.storage.db import get_connection  # noqa: E402

URL = "http://127.0.0.1:18297/v1/embeddings"
MARKER = "<__media__>"
WANT = 10


def unit(values: list[float]) -> np.ndarray:
    vector = np.asarray(values, dtype=np.float32)
    return vector / np.linalg.norm(vector)


def embed_text(text: str) -> np.ndarray:
    reply = httpx.post(URL, json={"input": [text]}, timeout=600)
    reply.raise_for_status()
    return unit(reply.json()["data"][0]["embedding"])


def embed_image(blob: bytes) -> np.ndarray:
    reply = httpx.post(
        URL,
        json={"input": [{"prompt_string": MARKER,
                         "multimodal_data": [base64.b64encode(blob).decode()]}]},
        timeout=600,
    )
    reply.raise_for_status()
    return unit(reply.json()["data"][0]["embedding"])


def main() -> None:
    from pptx import Presentation

    conn = get_connection(get_settings().db_path)
    pairs: list[tuple[str, str, bytes]] = []  # (deck, slide text, image bytes)
    for row in conn.execute(
        "SELECT external_id FROM items WHERE source='files' AND kind='pptx' LIMIT 80"
    ):
        try:
            deck = Presentation(row["external_id"])
        except Exception:  # noqa: BLE001
            continue
        name = Path(row["external_id"]).stem[:34]
        for number, slide in enumerate(deck.slides, start=1):
            picture = None
            for shape in slide.shapes:
                try:
                    image = shape.image
                except Exception:  # noqa: BLE001
                    continue
                if len(image.blob) > 60_000 and image.ext in ("png", "jpg", "jpeg"):
                    picture = image.blob
                    break
            if picture is None:
                continue
            text = " ".join(
                s.text_frame.text.strip() for s in slide.shapes if s.has_text_frame
            ).strip()
            # Needs enough of its own words to be a fair query.
            if len(text) < 80:
                continue
            pairs.append((f"{name} s{number}", text[:400], picture))
            break  # one slide per deck, so the set spans different subjects
        if len(pairs) >= WANT:
            break

    print(f"{len(pairs)} slides that have both a picture and their own text\n")
    images = np.vstack([embed_image(blob) for _, _, blob in pairs])
    texts = np.vstack([embed_text(text) for _, text, _ in pairs])

    ii = (images @ images.T)[np.triu_indices(len(images), 1)].mean()
    tt = (texts @ texts.T)[np.triu_indices(len(texts), 1)].mean()
    ti = (texts @ images.T).mean()
    print(f"mean cosine  image-image {ii:.3f}   text-text {tt:.3f}   text-image {ti:.3f}")
    print(f"modality gap (within-modality minus across): {((ii + tt) / 2 - ti):+.3f}\n")

    scores = texts @ images.T
    hits = 0
    for index, (name, _, _) in enumerate(pairs):
        order = np.argsort(-scores[index])
        rank = int(np.where(order == index)[0][0]) + 1
        hits += rank == 1
        mark = "OK " if rank == 1 else "   "
        print(f"  {mark} rank {rank}/{len(pairs)}  own {scores[index, index]:.3f}  "
              f"best {scores[index, order[0]]:.3f}  {name}")
    print(f"\nrecall@1 = {hits}/{len(pairs)}  (chance = 1/{len(pairs)})")


if __name__ == "__main__":
    main()
