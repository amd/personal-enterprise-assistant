// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Tier } from "../tiers";
import laptop from "../../../assets/hero/lenovo-laptop.png";
import server from "../../../assets/hero/lenovo-server.png";
import cloud from "../../../assets/hero/lenovo-cloud.png";
import agenthub from "../../../assets/hero/lenovo-agenthub.png";

/**
 * The four machines, and the background each one needs in order to exist.
 *
 * The artwork is now a photographic cut-out per machine rather than the line
 * drawings this panel shipped with. Those drawings were there because they
 * could inherit `currentColor` and so read on either ground; a photograph
 * cannot, and all four are authored against black with a real lit corona --
 * the ThinkPad's lid is black, the server's arcs and the cloud's bloom are
 * neon, and the ThinkCentre's is a pair of orange-gold orbs joined by an arc
 * of light. An earlier revision of this comment described the ThinkCentre
 * image as a white-background product shot with a drawn gold motif and no
 * true corona to measure; that described a placeholder, not the file
 * actually committed here, and `agenthub`'s `core`/`edge` in `TIER_GLOW` are
 * measured the same way as the other three now -- see the note on that
 * entry. Each file carries its glow baked into its own alpha, which means on
 * a white field the glow
 * has nothing to glow against and all four read as stickers on a sheet of
 * paper.
 *
 * So the app paints the ground, and it is **dark in both appearances**. That
 * is the one deliberate departure here and it is worth stating plainly: a hero
 * band is the one surface in this app whose appearance is set by its content
 * rather than by the theme. `docs/design_language.md` is about text contrast
 * and about the brand's own preference for black-dominant layouts (its words:
 * at least 80% of a screen dark) -- and nothing in this band is text. Every
 * word in the panel sits below it, on the ordinary per-appearance ground,
 * where the contrast floors still govern.
 *
 * **The numbers below are measured, not chosen -- except `agenthub`'s
 * `core`/`edge`, which are the one deliberate exception; see the note on that
 * entry.** A backdrop a few degrees off the image's own hue reads as a colour
 * bug rather than as atmosphere, and the three measured glows are not the
 * brand colours: the laptop's corona measures `160,100,61` -- a dimmed,
 * browned orange -- against AMD orange's `242,101,34`, because it is a
 * photograph of light falling off, not a swatch. Substituting
 * `--color-amd-orange` here would be the obvious tidy-up and would visibly
 * disagree with the image sitting on top of it.
 *
 * `scripts/probe_hero_art_glow.py` derives every field, over the partially
 * transparent pixels of each file (the corona the cut-out's matte left
 * behind). **Re-run it when an image is replaced** -- nothing here can detect
 * that the file under it changed:
 *
 *     uv run --with pillow --with numpy python scripts/probe_hero_art_glow.py
 *
 * Measured 2026-10-13 against the 760px-wide files in `src/assets/hero/`,
 * except `agenthub`, measured 2026-10-14 against the 1536px-wide file
 * actually committed for it -- see the note on that entry.
 */
export type Glow = {
  /** The image itself, as a bundler-resolved URL. */
  src: string;
  /** Intrinsic size, so the stage can take the image's own aspect ratio and
   * the radial stops can be positioned against the image box rather than
   * against the column -- `object-contain` letterboxes, and a glow centred on
   * the letterbox is not centred on the glow. */
  width: number;
  height: number;
  /** Alpha-weighted mean of the corona's brightest decile: the near-white
   * heart of the glow. */
  core: string;
  /** Alpha-weighted mean of the whole corona: the muted tone it has decayed
   * to by the frame's edge, and the hue a viewer actually reads. */
  edge: string;
  /** Alpha-weighted centroid of the corona, in percent of the image. */
  cx: number;
  cy: number;
  /** Mean distance from that centroid, as a percent of the image's
   * half-diagonal. The gradient's mid stop, so the falloff lands where the
   * image's own falloff does instead of at an arbitrary 50%. */
  radius: number;
};

export const TIER_GLOW: Record<Tier, Glow> = {
  local: {
    src: laptop,
    width: 760,
    height: 507,
    core: "236,173,127",
    edge: "160,100,61",
    cx: 47.5,
    cy: 63.7,
    radius: 43.6,
  },
  onprem: {
    src: server,
    width: 760,
    height: 438,
    core: "187,233,245",
    edge: "103,201,237",
    cx: 53.1,
    cy: 69.0,
    radius: 52.8,
  },
  cloud: {
    src: cloud,
    width: 760,
    height: 507,
    core: "138,223,251",
    edge: "55,166,238",
    cx: 50.1,
    cy: 69.5,
    radius: 48.0,
  },
  agenthub: {
    src: agenthub,
    // 1536x1024, not 760-wide like its three siblings -- the committed file
    // is twice their linear resolution, and `pngSize` in `art.test.tsx`
    // reads this straight off the PNG's own IHDR, so a stale number here
    // fails loudly rather than silently mis-sizing the stage.
    width: 1536,
    height: 1024,
    // MEASURED, same as every other tier -- corrected 2026-10-14. The
    // comment this replaced described a white-background product shot with
    // a drawn gold motif and "no true lit corona", which does not match the
    // file actually committed here: a black-background photo with a real
    // lit two-orb corona, the same family as the other three. Re-measured
    // with `scripts/probe_hero_art_glow.py` rather than kept chosen, since
    // there turned out to be a real corona to measure after all.
    core: "251,186,35",
    edge: "225,150,29",
    cx: 51.0,
    cy: 54.6,
    radius: 49.8,
  },
};

/**
 * How far the glow element overhangs the image on each side, as a fraction of
 * the image's own width and height.
 *
 * A CSS gradient paints inside its element's box and nowhere else, so a glow
 * painted on the image box stops dead at the image's edges -- and on a wide
 * column the image is height-bound and narrower than the column, which puts a
 * visible rectangle of glow on the black band. That is the sticker problem
 * this whole change exists to fix, reintroduced one level down. The glow
 * element is therefore larger than the image and the stops are re-expressed
 * against it by `glowLayers`, so `TIER_GLOW` can keep saying what was actually
 * measured against the photograph.
 */
export const GLOW_BLEED = 0.3;

/** The glow box is the image plus `GLOW_BLEED` on all four sides. */
const SPAN = 1 + 2 * GLOW_BLEED;

/** A percentage of the image, restated as a percentage of the glow box. */
function spanned(pct: number): number {
  return Math.round(((GLOW_BLEED + pct / 100) / SPAN) * 1000) / 10;
}

/** A gradient radius in percent, shrunk by the same factor, so the light keeps
 * the size it was measured at rather than growing with the bleed. */
function scaled(pct: number): number {
  return Math.round((pct / SPAN) * 10) / 10;
}

/**
 * The glow, as radial layers over the appearance's own ground.
 *
 * **Dark gets two layers, light gets one, and that asymmetry is the whole
 * point.** A glow is not a single falloff: a small near-white heart sits
 * inside a much wider coloured skirt, and on black both are visible, so one
 * gradient interpolating between them paints a washed-out halo at every radius
 * in between. On white the heart is invisible by definition -- near-white over
 * white -- so the same layer buys nothing and merely lifts the skirt's alpha
 * where it overlaps.
 *
 * The alphas differ by far more than the layer count. On black the glow is
 * *added* light and can be strong; on white the same gradient is *subtracted*,
 * and at dark-mode strength the laptop's browned orange reads as a dirty
 * smudge rather than as a corona. Light mode is therefore a tint, not a glow.
 *
 * The skirt runs past the image in both. The corona is clipped by the frame in
 * the three neon files, so stopping the light at the frame would reinstate
 * exactly the edge the cut-out is trying to hide. The ThinkCentre's drop
 * shadow is the exception: it is a product-shot shadow, not light bleeding
 * off a screen or a bloom, and it was keyed to fade to fully transparent well
 * inside its own frame -- `GLOW_BLEED` still gives it room the same as the
 * other three, it is just room this one file does not use up.
 */
export function glowLayers(g: Glow, appearance: "light" | "dark"): string {
  const at = `at ${spanned(g.cx)}% ${spanned(g.cy)}%`;
  const skirt = (from: number, mid: number) =>
    `radial-gradient(ellipse ${scaled(118)}% ${scaled(110)}% ${at}, rgba(${g.edge}, ${from}) 0%, rgba(${g.edge}, ${mid}) ${g.radius}%, rgba(${g.edge}, 0) 88%)`;

  if (appearance === "light") return skirt(0.16, 0.06);

  return [
    `radial-gradient(ellipse ${scaled(46)}% ${scaled(42)}% ${at}, rgba(${g.core}, 0.20) 0%, rgba(${g.core}, 0) 100%)`,
    skirt(0.42, 0.17),
  ].join(", ");
}

/**
 * The band's ground is `bg-zinc-50 dark:bg-surface-reading` on the element itself
 * (`MachineArt`), not a constant here -- it is the appearance's own ground,
 * #ffffff and #282828, and a single exported value could only be one of them.
 * An earlier revision shipped black for both; see the note on that className.
 */
