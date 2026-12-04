// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { render } from "@testing-library/react";
import { MachineArt } from "./MachineArt";
import { TIER_GLOW, glowLayers } from "./glow";
import { TIER_ORDER, type Tier } from "../tiers";
// `?inline` is what makes this check possible at all: it hands the test the
// file's actual BYTES, base64'd by the bundler, rather than a path. Reading
// from disk is the obvious way and does not work here -- `import.meta.url`
// under vitest carries no drive letter (it resolves to `C:\src\assets\...`),
// and a path relative to the vitest root silently depends on the shell's cwd,
// so the same test passes under `npm run test` and fails under a bare
// `vitest` from the repo root. The bundler resolves these the same way the
// app's own imports in `glow.ts` are resolved, which is the point.
import laptopBytes from "../../../assets/hero/lenovo-laptop.png?inline";
import serverBytes from "../../../assets/hero/lenovo-server.png?inline";
import cloudBytes from "../../../assets/hero/lenovo-cloud.png?inline";
import agenthubBytes from "../../../assets/hero/lenovo-agenthub.png?inline";

const BYTES: Record<Tier, string> = {
  local: laptopBytes,
  onprem: serverBytes,
  cloud: cloudBytes,
  agenthub: agenthubBytes,
};

/**
 * What would actually regress silently here.
 *
 * Not the gradient's shape: the stops are a drawing, they are judged by eye,
 * and a snapshot of them would fail on every legitimate touch-up while
 * catching nothing a reviewer would not already see on screen.
 *
 * What is worth pinning is the one failure mode this design has that the old
 * line art did not: **the numbers in `glow.ts` describe files that can be
 * replaced underneath them.** Drop a new photograph in with the same name and
 * every type still checks, every test that only renders still passes, and the
 * glow is now centred on nothing in particular -- subtly, in a way that reads
 * as "the art looks a bit off" rather than as a bug with a cause. So the
 * recorded dimensions are checked against the actual bytes on disk, which is
 * the one thing that cannot be true by accident.
 */

/** Intrinsic size from a PNG's IHDR: 8-byte signature, then a chunk header,
 * then width and height as big-endian u32 at offsets 16 and 20. Parsed rather
 * than decoded because that is 24 bytes of standard and no dependency.
 *
 * Takes a `data:` URL, which is what a `?inline` import resolves to. Only the
 * first 24 bytes are decoded -- `atob` on a third of a megabyte per file,
 * three files, is a cost this check has no reason to pay. */
function pngSize(dataUrl: string): { width: number; height: number } {
  const base64 = dataUrl.slice(dataUrl.indexOf(",") + 1);
  // 4 base64 chars carry 3 bytes, so 32 chars is the first 24 bytes exactly.
  const head = atob(base64.slice(0, 32));
  const bytes = Uint8Array.from(head, (ch) => ch.charCodeAt(0));
  const view = new DataView(bytes.buffer);
  expect(Array.from(bytes.slice(0, 4))).toEqual([0x89, 0x50, 0x4e, 0x47]); // \x89PNG
  return { width: view.getUint32(16), height: view.getUint32(20) };
}

describe.each(TIER_ORDER.map((tier) => [tier] as const))("MachineArt: %s", (tier: Tier) => {
  it("renders exactly one photograph", () => {
    const { container } = render(<MachineArt tier={tier} />);
    expect(container.querySelectorAll("img")).toHaveLength(1);
  });

  it("is decorative, so the tier name carries the meaning", () => {
    // Both halves matter: the band is hidden from assistive tech, AND the
    // image's alt is empty. A described photograph here would be announced
    // immediately before the words "This laptop".
    const { container } = render(<MachineArt tier={tier} />);
    expect(container.firstElementChild?.getAttribute("aria-hidden")).toBe("true");
    expect(container.querySelector("img")?.getAttribute("alt")).toBe("");
  });

  it("records the file's real dimensions", () => {
    const glow = TIER_GLOW[tier];
    // The stage takes its aspect ratio from these, and the measured glow
    // centre is only meaningful against the box they describe.
    expect({ width: glow.width, height: glow.height }).toEqual(pngSize(BYTES[tier]));
  });
});

it("gives each tier its own image", () => {
  // A copy-paste in `TIER_GLOW` pointing two tiers at one file is invisible
  // in review and obvious on screen -- but only to someone who has the panel
  // open in Demo mode.
  const srcs = TIER_ORDER.map((tier) => TIER_GLOW[tier].src);
  expect(new Set(srcs).size).toBe(TIER_ORDER.length);
});

it("builds the gradient from the measured values, not from brand tokens", () => {
  // The glows are photographs of light falling off, not swatches: the
  // laptop's corona measures 160,100,61 against AMD orange's 242,101,34.
  // Substituting the token is the obvious tidy-up and visibly disagrees with
  // the image on top of it.
  const glow = TIER_GLOW.local;
  const dark = glowLayers(glow, "dark");
  expect(dark).toContain(glow.edge);
  expect(dark).toContain(glow.core);
  expect(dark).toContain(`${glow.radius}%`);
  expect(dark).not.toContain("--color-amd-");
});

it("tints in light and glows in dark", () => {
  // The near-white core layer is dropped in light, where it would be
  // near-white over white, and the skirt's alpha is a fraction of the dark
  // one -- on white the same gradient subtracts light instead of adding it,
  // and at dark-mode strength the laptop's browned orange is a smudge.
  const glow = TIER_GLOW.local;
  const light = glowLayers(glow, "light");
  expect(light).toContain(glow.edge);
  expect(light).not.toContain(glow.core);
  expect(light.split("radial-gradient").length - 1).toBe(1);
  expect(glowLayers(glow, "dark").split("radial-gradient").length - 1).toBe(2);
});

it("centres each glow where that image's glow actually is", () => {
  // Not at 50% 50%, and not the same point for all three: the laptop's corona
  // sits above the server's and the cloud's. The stops are restated against
  // the bleed box (`GLOW_BLEED`), so this checks that they still DIFFER per
  // tier rather than re-deriving the arithmetic -- a transform that collapsed
  // every tier onto one point would type-check and render.
  const centres = TIER_ORDER.map((tier) => {
    const match = /at ([\d.]+% [\d.]+%)/.exec(glowLayers(TIER_GLOW[tier], "dark"));
    expect(match).not.toBeNull();
    return match![1];
  });
  expect(new Set(centres).size).toBe(TIER_ORDER.length);
  expect(centres).not.toContain("50% 50%");
});
