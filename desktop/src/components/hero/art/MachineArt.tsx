// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Tier } from "../tiers";
import { GLOW_BLEED, TIER_GLOW, glowLayers } from "./glow";

/**
 * How the band stops existing: a MASK on the band's own alpha, not an overlay.
 *
 * An overlay has to be painted in the colour behind it, and the colour behind
 * it differs per appearance -- white in light, black in dark -- so an overlay
 * tuned in one appearance is a visible grey smear in the other. Masking the
 * alpha dissolves the band into whatever is actually there.
 *
 * No fade at the TOP, which is a change from the line-art version. That one
 * had nothing to hide: it faded in from the panel's own ground. This band is
 * opaque black, so fading its top in light mode produces a grey ramp under the
 * header rather than a clean edge. The band starts where the artwork row
 * starts and dissolves on the way down to the tier label, which is the only
 * edge a reader sees.
 */
const BAND_MASK = "linear-gradient(to bottom, #000 0%, #000 58%, transparent 100%)";

/**
 * One machine, on the ground its glow needs.
 *
 * Three nested boxes, each of which is load-bearing:
 *
 * 1. the **band** -- column-wide, black, masked. Three of these side by side
 *    read as one continuous strip rather than as three tiles.
 * 2. the **stage** -- the image's own box, at the image's own aspect ratio, so
 *    the measured glow centre in `glow.ts` means what it says. `object-contain`
 *    letterboxes inside whatever box it is given, and a radial centred at
 *    "63.7% down the column" is not centred at "63.7% down the photograph"
 *    unless the two boxes are the same box. `h-full max-w-full` plus
 *    `aspectRatio` resolves to exactly the contained geometry, bounded by
 *    height on a wide column and by width on a narrow one.
 * 3. the **image**, painted over its own glow.
 *
 * Decorative throughout: the tier name, the state word and the activity
 * lights carry every fact this says, so the whole band is hidden from
 * assistive tech rather than described. An `alt` here would make a screen
 * reader announce a laptop photograph immediately before the words "This
 * laptop".
 */
export function MachineArt({ tier, dimmed = false }: { tier: Tier; dimmed?: boolean }) {
  const glow = TIER_GLOW[tier];

  return (
    <div
      aria-hidden="true"
      // The ground is the appearance's own, not one dark slab for both. A
      // black band in light mode is a heavy dark shelf dropped into a white
      // app -- reported on sight -- and the thing that made the dark band
      // tempting (the glows were authored against black) is answered by
      // `glowLayers` tinting instead of glowing in light, not by changing the
      // ground the whole app agreed on: white in light, charcoal in dark.
      //
      // `dimmed` grays and fades the image and its glow together -- a column
      // with nothing assigned to it reads as off rather than as a machine
      // that merely looks the same as a busy one. Applied here, at the
      // outermost box, so it covers both layers below without touching the
      // gradient dividers, which live in `WorkerEndpoints.tsx` outside this
      // component.
      className={`absolute inset-0 overflow-hidden bg-zinc-50 dark:bg-surface-reading ${dimmed ? "grayscale opacity-50" : ""}`}
      style={{
        maskImage: BAND_MASK,
        WebkitMaskImage: BAND_MASK,
      }}
    >
      {/* Bottom-aligned: all three machines sit ON something, and a column
          that centres its machine vertically floats it. */}
      <div className="absolute inset-0 flex items-end justify-center">
        <div className="relative h-full max-w-full" style={{ aspectRatio: `${glow.width} / ${glow.height}` }}>
          {/* The glow overhangs the image rather than sharing its box -- a
              gradient paints inside its own element and nowhere else, and a
              glow that stops at the photograph's edge puts a rectangle of
              light on the band. `glowLayers` restates the measured stops
              against this larger box; the band's `overflow-hidden` is what
              keeps the overhang from reaching the column beside it.

              Two layers rather than one driven by a custom property, for the
              reason `WorkerEndpoints`' own wash records: these gradients
              differ in layer COUNT and not only in alpha, and a single inline
              style cannot carry two. */}
          <div
            className="absolute dark:hidden"
            style={{
              inset: `${-GLOW_BLEED * 100}%`,
              background: glowLayers(glow, "light"),
            }}
          />
          <div
            className="absolute hidden dark:block"
            style={{
              inset: `${-GLOW_BLEED * 100}%`,
              background: glowLayers(glow, "dark"),
            }}
          />
          <img
            src={glow.src}
            alt=""
            className="relative h-full w-full object-contain"
            // Dragging a decorative photo out of the panel does nothing useful
            // and in a Tauri webview it leaves a ghost image stuck mid-drag.
            draggable={false}
          />
        </div>
      </div>
    </div>
  );
}
