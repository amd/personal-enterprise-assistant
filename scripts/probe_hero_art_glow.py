# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Derive each hero column's background gradient from the artwork itself.

The three machine images (`desktop/src/assets/hero/*.png`) are transparent
cut-outs with a glow baked into their own alpha -- an orange corona round the
laptop, cyan arcs round the server, a blue bloom round the cloud. Nothing
renders behind them, so those glows have nothing to glow against and the panel
reads as three stickers on a sheet of paper.

The background therefore has to be painted by the app, and it has to AGREE
with the image: a backdrop a few degrees off the artwork's own hue reads as a
colour bug rather than as atmosphere. So the stops are measured here rather
than picked by eye, and `desktop/src/components/hero/art/glow.ts` carries the
numbers this prints, with a pointer back to this script. Re-run it when an
image is replaced.

What it measures, per image, over the *glow* pixels only -- partial alpha
(`1 <= a < 250`), since the cut-out mattes the subject opaque and the corona
is exactly the soft edge that matte left behind:

  * **core** -- the alpha-weighted mean of the brightest decile. This is the
    neon the eye reads as "the glow", and it is what the gradient's centre
    takes. The mean over *all* glow pixels is much darker, because the faint
    outer skirt outnumbers the bright inner ring by an order of magnitude.
  * **edge** -- the alpha-weighted mean of all of them, which is the muted
    tone the glow has already decayed to by the time it reaches the frame.
    That is the gradient's outer stop.
  * **centre** -- the alpha-weighted centroid, in percent of the frame. The
    laptop's corona sits above centre and the cloud's below it; one gradient
    centred at 50/50 for all three would put two of them off their own light
    source.
  * **radius** -- the alpha-weighted mean distance from that centroid, as a
    percent of the frame's half-diagonal, so the mid stop lands where the glow
    actually falls off instead of at an arbitrary 50%.

Usage:

    uv run --with pillow --with numpy python scripts/probe_hero_art_glow.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ART = Path(__file__).resolve().parent.parent / "desktop" / "src" / "assets" / "hero"

# tier -> file stem, in the order the panel renders them.
IMAGES = {
    "local": "lenovo-laptop",
    "onprem": "lenovo-server",
    "cloud": "lenovo-cloud",
    "agenthub": "lenovo-agenthub",
}

# A pixel the cut-out left fully opaque is subject, not glow; a pixel at zero
# is empty frame. Everything between is the corona.
GLOW_MIN_ALPHA = 1
GLOW_MAX_ALPHA = 250

# The brightest tenth of the corona is "the glow" as the eye reads it.
CORE_QUANTILE = 0.90


def probe(path: Path) -> dict[str, object]:
    img = Image.open(path).convert("RGBA")
    w, h = img.size
    px = np.asarray(img, dtype=np.float64)

    alpha = px[:, :, 3]
    mask = (alpha >= GLOW_MIN_ALPHA) & (alpha <= GLOW_MAX_ALPHA)
    if not mask.any():
        raise SystemExit(f"{path.name}: no partially-transparent pixels -- not a cut-out?")

    ys, xs = np.nonzero(mask)
    rgb = px[ys, xs, :3]
    k = alpha[ys, xs] / 255.0  # a 3% pixel must not outvote a 90% one

    def weighted_mean(sel: np.ndarray) -> tuple[int, int, int]:
        kk = k[sel]
        # `float(v)` before rounding, not `int(round(v))`: `round()` on a
        # numpy scalar returns another numpy scalar, so the `int` wrapper is
        # load-bearing in a way ruff reads as redundant (RUF046).
        return tuple(round(float(v)) for v in (rgb[sel] * kk[:, None]).sum(0) / kk.sum())  # type: ignore[return-value]

    luma = rgb @ np.array([0.2126, 0.7152, 0.0722])
    core = luma >= np.quantile(luma, CORE_QUANTILE)

    cx = float((xs * k).sum() / k.sum())
    cy = float((ys * k).sum() / k.sum())
    dist = np.hypot(xs - cx, ys - cy)
    half_diag = float(np.hypot(w / 2, h / 2))

    return {
        "size": (w, h),
        "core": weighted_mean(core),
        "edge": weighted_mean(np.ones(len(k), dtype=bool)),
        "centre_pct": (round(cx / w * 100, 1), round(cy / h * 100, 1)),
        "radius_pct": round(float((dist * k).sum() / k.sum()) / half_diag * 100, 1),
        "glow_px": int(mask.sum()),
    }


def main() -> int:
    print(f"{'tier':8}{'image':16}{'size':12}{'core':20}{'edge':20}{'centre':16}radius")
    for tier, stem in IMAGES.items():
        path = ART / f"{stem}.png"
        if not path.exists():
            print(f"{tier:8}MISSING {path}")
            continue
        out = probe(path)

        def fmt(c: tuple[int, int, int]) -> str:
            return f"{c[0]},{c[1]},{c[2]} #{c[0]:02x}{c[1]:02x}{c[2]:02x}"

        w, hgt = out["size"]  # type: ignore[misc]
        cx, cy = out["centre_pct"]  # type: ignore[misc]
        print(
            f"{tier:8}{stem:16}{f'{w}x{hgt}':12}"
            f"{fmt(out['core']):20}{fmt(out['edge']):20}"  # type: ignore[arg-type]
            f"{f'{cx}% {cy}%':16}{out['radius_pct']}%"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
