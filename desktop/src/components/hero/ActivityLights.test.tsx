// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, afterEach } from "vitest";
import { render, act } from "@testing-library/react";
import { ActivityLights } from "./ActivityLights";

/**
 * The lights must flicker like network lights, not like a progress bar.
 *
 * Three distinct failures are pinned here, and all three shipped.
 *
 * 1. **Lockstep.** "Not where three turn on and three turn off together." Any
 *    implementation that shares one period across the six sockets -- a CSS
 *    animation, one interval driving an array, a single `setTimeout` loop --
 *    produces exactly that and looks perfectly fine in a screenshot.
 * 2. **Pinned solid.** A duty cycle that reaches 1.0 makes every socket latch
 *    on; the component's own "did this socket actually change" guard then
 *    suppresses every re-render, so the strip stops moving entirely. This is
 *    invisible to a test that only samples one instant, and it is invisible in
 *    a screenshot too: a solid strip is a perfectly plausible picture.
 * 3. **Too slow to read as flicker.** Six genuinely independent sockets held
 *    for half a second each still look like a stately ~50%-lit bar -- which is
 *    the "they show up three at a time" that was reported *after* (2) was
 *    fixed. Independence alone was never the requirement; nothing here tested
 *    tempo, so a correct-but-sluggish strip passed. `keeps no socket sitting
 *    still for long` is that missing assertion.
 *
 * So every assertion below is about a *property* -- "it keeps changing", "the
 * sockets differ from one another" -- and none of them restates a constant
 * from the component. Swapping the timing numbers must not move this file,
 * beyond the sampler staying fast enough to see them.
 */

/** Socket `i` is lit iff it carries the tier fill class. `bg-amd-orange` is
 * `TIER_FILL.local`, which is why every timing test renders the local tier. */
function pattern(container: HTMLElement): string {
  return Array.from(container.querySelectorAll("span"))
    .map((el) => (el.classList.contains("bg-amd-orange") ? "1" : "0"))
    .join("");
}

function litCount(container: HTMLElement): number {
  return container.querySelectorAll("span.bg-amd-orange").length;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/**
 * A deterministic `Math.random`, as a seeded PRNG rather than a scripted list.
 *
 * The component draws randomness per socket *and* per flip, and how many draws
 * a given socket has made by a given moment is itself random -- so a fixture
 * that returns a fixed sequence is really an assertion about call order, and
 * breaks the moment a draw is added. mulberry32 gives reproducible runs while
 * keeping the *distribution* honest, which is what these properties are about.
 */
function seedRandom(seed = 0x9e3779b9) {
  let state = seed >>> 0;
  vi.spyOn(Math, "random").mockImplementation(() => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  });
}

/** How far apart the sampler looks, in ms. Well under the shortest dwell the
 * component can draw, or the sampler aliases a flicker away and reports a
 * stillness that is its own artefact -- and the dwells are now short enough
 * that the old 25ms step would do exactly that. */
const STEP_MS = 8;

/** Walk time in small steps and record the strip at each one.
 *
 * The warm-up discard is load-bearing rather than tidiness, and leaving it out
 * made this file pass against the very bug it exists to catch: the strip
 * starts fully dark and staggers on, so a pinned-solid implementation is still
 * caught "off" during its first few hundred milliseconds and looks, to a naive
 * sampler, as though every socket changed state. Only steady state is
 * evidence. */
function sample(container: HTMLElement, steps = 500, warmUpMs = 1500): string[] {
  act(() => void vi.advanceTimersByTime(warmUpMs));
  const seen: string[] = [];
  for (let n = 0; n < steps; n += 1) {
    act(() => void vi.advanceTimersByTime(STEP_MS));
    seen.push(pattern(container));
  }
  return seen;
}

/** Lengths, in samples, of socket `i`'s runs of unchanged state. The first and
 * last are dropped: both are truncated by the window rather than by a flip, so
 * counting them would understate a genuinely long hold. */
function runLengths(seen: string[], i: number): number[] {
  const runs: number[] = [];
  let run = 1;
  for (let k = 1; k < seen.length; k += 1) {
    if (seen[k][i] === seen[k - 1][i]) run += 1;
    else {
      runs.push(run);
      run = 1;
    }
  }
  runs.push(run);
  return runs.slice(1, -1);
}

describe("ActivityLights", () => {
  it("keeps every socket flickering in both directions", () => {
    // The first regression: a duty cycle that reached 1.0 latched every socket
    // on and the change-guard then suppressed every re-render. All six sockets
    // have to be caught both lit and unlit, which is the user's "all six
    // should be flickering independently when active" stated as a measurement.
    vi.useFakeTimers();
    seedRandom();
    const { container } = render(<ActivityLights active tier="local" state="Working" />);

    const seen = sample(container);

    for (let i = 0; i < 6; i += 1) {
      const states = new Set(seen.map((p) => p[i]));
      expect(states, `socket ${i} never changed state`).toEqual(new Set(["0", "1"]));
    }
  });

  it("does not flip the six sockets as a group", () => {
    vi.useFakeTimers();
    seedRandom();
    const { container } = render(<ActivityLights active tier="local" state="Working" />);

    const seen = sample(container);

    // A lockstep strip only ever shows "000000" and "111111". An independent
    // one spends nearly all its time somewhere in between.
    const mixed = seen.filter((p) => p.includes("0") && p.includes("1"));
    expect(mixed.length).toBeGreaterThan(seen.length / 2);

    // And no two sockets trace the same series: sharing a phase with even one
    // neighbour is the artefact, whatever the other four are doing.
    for (let a = 0; a < 6; a += 1) {
      for (let b = a + 1; b < 6; b += 1) {
        const seriesA = seen.map((p) => p[a]).join("");
        const seriesB = seen.map((p) => p[b]).join("");
        expect(seriesA, `sockets ${a} and ${b} moved together`).not.toBe(seriesB);
      }
    }
  });

  it("keeps no socket sitting still for long", () => {
    // The assertion the previous round was missing, and the one the user is
    // actually describing. Independence is not enough: six sockets each held
    // for ~500ms are independent *and* read as a stately half-lit bar that
    // changes lazily. This pins tempo instead -- an upper bound on how long a
    // socket may sit unchanged, which is the only thing that separates
    // "flickering" from "pulsing".
    //
    // Two bounds rather than one. The mean is the character of the strip; the
    // max is there because a single multi-second hold is visible as a dead
    // socket even when the average looks fine. Both are set far above the
    // component's own numbers, so this measures the difference between
    // timescales rather than restating a constant.
    vi.useFakeTimers();
    seedRandom();
    const { container } = render(<ActivityLights active tier="local" state="Working" />);

    const seen = sample(container);

    for (let i = 0; i < 6; i += 1) {
      const runs = runLengths(seen, i);
      const meanMs = (runs.reduce((a, b) => a + b, 0) / runs.length) * STEP_MS;
      const maxMs = Math.max(...runs) * STEP_MS;
      expect(meanMs, `socket ${i} averages a ${Math.round(meanMs)}ms hold`).toBeLessThan(260);
      expect(maxMs, `socket ${i} sat unchanged for ${maxMs}ms`).toBeLessThan(900);
    }
  });

  it("holds some sockets lit far longer than others", () => {
    // One dwell range shared by all six averages out to a uniform shimmer, so
    // this pins the spread rather than any particular pair of numbers: the
    // sockets must still have individual character at the faster tempo.
    vi.useFakeTimers();
    seedRandom();
    const { container } = render(<ActivityLights active tier="local" state="Working" />);

    const seen = sample(container);
    const flips = Array.from({ length: 6 }, (_, i) =>
      seen.reduce((n, p, k) => (k > 0 && p[i] !== seen[k - 1][i] ? n + 1 : n), 0),
    );

    // The busiest socket flips appreciably more often than the calmest. Equal
    // counts would mean the six are drawing from one tempo.
    expect(Math.max(...flips)).toBeGreaterThan(Math.min(...flips) * 1.3);
  });

  it("goes dark and stops beating when the tier is idle", () => {
    vi.useFakeTimers();
    seedRandom();
    const { container, rerender } = render(
      <ActivityLights active tier="local" state="Working" />,
    );
    act(() => void vi.advanceTimersByTime(600));
    expect(litCount(container)).toBeGreaterThan(0);

    rerender(<ActivityLights active={false} tier="local" state="Idle" />);
    expect(litCount(container)).toBe(0);
    // No timer is left running to light one again behind an idle word.
    act(() => void vi.advanceTimersByTime(5000));
    expect(litCount(container)).toBe(0);
  });

  it("keeps flickering under prefers-reduced-motion, by deliberate exception", () => {
    // Pinned so the general rule cannot be reapplied here by someone tidying.
    // Honouring the preference was tried twice and reported as a bug both
    // times: Chromium maps it to SPI_GETCLIENTAREAANIMATION, off whenever
    // "Animation effects" is unchecked under Settings > Accessibility >
    // Visual effects -- measured off on the machine that reported it -- and
    // any static settling then reads as a count rather than as suppression.
    vi.spyOn(window, "matchMedia").mockImplementation(
      (query: string) =>
        ({
          matches: query.includes("reduced-motion"),
          media: query,
          onchange: null,
          addListener: () => {},
          removeListener: () => {},
          addEventListener: () => {},
          removeEventListener: () => {},
          dispatchEvent: () => false,
        }) as unknown as MediaQueryList,
    );
    vi.useFakeTimers();
    seedRandom();
    const { container } = render(<ActivityLights active tier="local" state="Working" />);

    // The strip must still MOVE. Sampling across many dwells, more than one
    // distinct pattern must be observed -- any static settling gives exactly
    // one, whatever its lit count.
    const seen = new Set<string>();
    for (let step = 0; step < 200; step += 1) {
      act(() => void vi.advanceTimersByTime(8));
      seen.add(pattern(container));
    }
    expect(seen.size).toBeGreaterThan(1);
  });

  it("names its state for a screen reader, so colour carries nothing alone", () => {
    const { getByRole } = render(<ActivityLights active={false} tier="cloud" state="Idle" />);
    expect(getByRole("status").getAttribute("aria-label")).toBe("Idle");
  });
});
