// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The three machines behind the Worker Endpoints hero columns.
 *
 * One component for all three tiers now, where there used to be three line-art
 * `<svg>` exports. The drawings inherited `currentColor` and so could be
 * handed a ground by the parent; these are photographs, they were authored
 * against black, and they bring their own glow -- so the component owns the
 * ground, the mask and the geometry, because all three are derived from the
 * image file and none of them can be chosen correctly from outside it.
 * `glow.ts` holds the measurements; `scripts/probe_hero_art_glow.py` makes
 * them.
 */
export { MachineArt } from "./MachineArt";
export { TIER_GLOW, GLOW_BLEED, glowLayers, type Glow } from "./glow";
