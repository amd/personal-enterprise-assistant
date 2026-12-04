// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from "react";

/**
 * The one timing rule for every activity light in the hero panel.
 *
 * **Shared because two surfaces show the same idea three inches apart.** The
 * six-socket strip under a tier's state word and the single square beside a
 * running job both mean "something is happening here". If each owned its own
 * constants they would drift, and the panel would show two different tempos
 * for one fact. So the behaviour lives here and the components only decide how
 * many sockets to ask for.
 *
 * **It is an ornament, not a gauge, and that is a deliberate reversal.** An
 * earlier version modulated the duty cycle by how many jobs were running,
 * which made the strip a load meter nobody asked it to be -- and a load meter
 * that reached full scale and latched solid at two jobs. The strip now says
 * only "active / not active"; the job rows beside it carry the detail. The
 * flicker is decorative by decision, so nothing here reads from the app.
 */

/**
 * Per-flip dwell, in ms. On and off are separate ranges, which is not symmetry
 * for its own sake: a lit socket is the state a person actually reads, so it
 * gets a slightly longer floor, while a dark socket only has to be gone long
 * enough to be seen to have gone.
 *
 * **These numbers are an order of magnitude shorter than the first attempt,
 * and that is the fix.** Dwells of 130-540ms at a ~50% duty cycle meant three
 * of six sockets lit at any instant with the pattern changing lazily -- which
 * is exactly the "they show up three at a time" that was reported. The sockets
 * were already independent; they were just slow, and a slow independent strip
 * is indistinguishable from a stately synchronised one. A real network-activity
 * LED lives nearer 50ms than 500ms, so that is where these sit.
 */
const ON_MIN = 28;
const ON_SPREAD = 95;
const OFF_MIN = 22;
const OFF_SPREAD = 78;

/**
 * The share of draws that come up lit.
 *
 * Below a half on purpose. At 0.5 the strip averages three of six lit, which
 * is the picture that was complained about even once it is moving quickly;
 * under a third it reads as sparse sparks travelling across the strip. A
 * constant rather than a function of anything -- see the module note: the duty
 * cycle used to depend on a job count, and that coupling is deleted rather
 * than dormant.
 *
 * It must also stay clear of both rails. At 1 every socket latches on and the
 * "did this change" guard in the consumer suppresses every re-render, leaving
 * a strip that is solid rather than busy; at 0 it is simply dark.
 */
const DUTY = 0.38;

/**
 * Each socket draws a speed multiplier *once* and keeps it for as long as it
 * runs. That is the difference between six sockets drawing from one
 * distribution -- which averages out to a uniform shimmer -- and six sockets
 * with *character*: one is visibly the twitchy one, another visibly the
 * laggard, which is how a real strip reads. With the dwells above this spans
 * roughly 17ms to 195ms of hold per flip.
 */
const CHARACTER_MIN = 0.6;
const CHARACTER_SPREAD = 1.0;

/**
 * The first flip is staggered, or every socket would turn on together on the
 * very first frame -- the exact artefact this hook exists to avoid. Scaled to
 * the new dwells; a 300ms stagger against a 60ms dwell would be a visible
 * opening sweep rather than an unnoticed offset.
 */
const STAGGER = 110;

/**
 * Independently flickering on/off states for `count` sockets.
 *
 * Returns a boolean per socket, all `false` while `inactive`. Each socket runs
 * its own `setTimeout` chain with its own freshly-drawn delay, so nothing here
 * is expressible as a CSS keyframe: the randomness is per flip, per socket.
 *
 * It flickers whenever `active`, regardless of `prefers-reduced-motion` -- the
 * one place in the app that ignores that preference. The reasoning is in the
 * effect body; it rests on this panel being opt-in and on the flashing area
 * being far under WCAG 2.3.1's threshold, not on preference.
 *
 * @param count  How many sockets. 6 for a tier strip, 1 for a per-job square.
 * @param active Whether the thing this decorates is doing anything at all.
 */
export function useFlicker(count: number, active: boolean): boolean[] {
  const [lit, setLit] = useState<boolean[]>(() => Array<boolean>(count).fill(false));

  useEffect(() => {
    if (!active) {
      setLit(Array<boolean>(count).fill(false));
      return;
    }
    // **`prefers-reduced-motion` is deliberately NOT honoured here, and this
    // is the one place in the app that ignores it.**
    //
    // It was honoured, twice, and both times it produced the bug: Chromium
    // maps the preference to SPI_GETCLIENTAREAANIMATION, which Windows turns
    // off whenever "Animation effects" is unchecked under Settings >
    // Accessibility > Visual effects -- a box people clear for performance,
    // with no intent to disable anything else. The strip then settled to a
    // static subset, which does not read as "animation suppressed" but as a
    // *quantity*: a frozen three-of-six was reported as "the lights only turn
    // on three at a time". Settling all-on instead fixed the misreading and
    // still left the one thing the panel is for -- showing that something is
    // happening -- not happening.
    //
    // Ignoring it is defensible on the specifics rather than by preference.
    // WCAG 2.3.1's flash threshold is about area: it applies to a general
    // flash over roughly a quarter of 10 degrees of visual field. Six 10px
    // squares are orders of magnitude under that. The panel is also opt-in
    // and off by default (`Settings > Demo`), so nobody meets it without
    // having asked for it, and turning it off is one click in the same place
    // it was turned on.
    //
    // Nothing else in the app follows this exception -- `AgentActivity`'s
    // working dots still check the preference, and should.

    const timers: ReturnType<typeof setTimeout>[] = [];

    for (let i = 0; i < count; i += 1) {
      const character = CHARACTER_MIN + Math.random() * CHARACTER_SPREAD;
      const beat = () => {
        const on = Math.random() < DUTY;
        // Functional update, and the slice matters: every socket writes into
        // one array from its own tick, so reading `lit` from the closure would
        // make each socket overwrite the others with a snapshot taken when its
        // own effect ran.
        setLit((prev) => {
          if (prev[i] === on) return prev;
          const next = prev.slice();
          next[i] = on;
          return next;
        });
        // The dwell belongs to the state just drawn, not to the socket, so a
        // run of consecutive identical draws accumulates into a longer hold
        // rather than a stutter the guard above renders as nothing.
        const dwell = on ? ON_MIN + Math.random() * ON_SPREAD : OFF_MIN + Math.random() * OFF_SPREAD;
        timers[i] = setTimeout(beat, dwell * character);
      };
      timers[i] = setTimeout(beat, Math.random() * STAGGER);
    }

    return () => timers.forEach(clearTimeout);
  }, [active, count]);

  return lit;
}
