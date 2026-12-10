// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { TIER_FILL, TIER_MARK_EDGE, type Tier } from "./tiers";
import { useFlicker } from "./useFlicker";

/** Six sockets, as on the front of the machines the columns draw. */
const COUNT = 6;

interface Props {
  /** Whether this tier has anything executing. The only thing the strip knows:
   * it is an activity ornament, not a load gauge. How *much* is running is the
   * job rows' business, and an earlier version that modulated the flicker by a
   * job count both overstated what the strip could say and latched solid at
   * the top of its range. */
  active: boolean;
  tier: Tier;
  /** The state word this strip cross-references: "Working" or "Idle". */
  state: string;
}

/**
 * The activity strip under a tier's state word.
 *
 * **Independently flickering, and that is a requirement rather than a
 * flourish.** A shared CSS animation -- the obvious implementation -- makes
 * the six sockets turn on and off as a group, which reads as a progress bar
 * that knows how far along it is. Real network lights do not do that. The
 * timing lives in `useFlicker`, which a per-job square shares, so the panel
 * cannot show two different tempos for one idea of "busy".
 *
 * **Colour is a cross-reference, never the message.** The state word above
 * this strip is what says "Working"; `role="status"` carries the same word to
 * a screen reader, and the sockets themselves are `aria-hidden`. Someone who
 * cannot see the colour, or the flickering, loses nothing.
 */
export function ActivityLights({ active, tier, state }: Props) {
  const lit = useFlicker(COUNT, active);

  return (
    // 2px between 10px sockets, not 5: at the wider gap the six read as six
    // separate dots that happen to be in a row, and the eye tracks each one on
    // its own. Closed up, they read as one instrument whose *pattern* is the
    // thing moving -- which is the only reading in which "traffic" means
    // anything. Still a gap rather than flush, so the socket count stays
    // countable and an unlit socket keeps its own outline.
    <div className="flex items-center gap-[2px]" role="status" aria-label={state}>
      {lit.map((on, i) => (
        <span
          key={i}
          aria-hidden="true"
          // No colour transition, deliberately. There used to be a 75ms fade,
          // which was shorter than a dwell when dwells were half a second. The
          // dwells are now 20-200ms, so a 75ms fade would cover a large
          // fraction of every flip and smear the strip into a glow -- the
          // sockets would never fully arrive anywhere. A lamp of this size
          // snaps; anything slower is the opposite of the requested effect.
          // A lit socket keeps a #6B6B6B edge rather than going borderless:
          // it is what makes the square perceivable when its fill is the
          // brand teal, which is 2.15:1 on white. See `TIER_MARK_EDGE`.
          className={`block h-2.5 w-2.5 rounded-[2px] ${
            on
              ? `${TIER_MARK_EDGE} ${TIER_FILL[tier]}`
              : "border border-zinc-200 bg-transparent dark:border-control"
          }`}
        />
      ))}
    </div>
  );
}
