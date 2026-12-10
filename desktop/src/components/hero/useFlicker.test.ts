// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, afterEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { useFlicker } from "./useFlicker";

/**
 * The hook's own contract, separate from the strip that renders it.
 *
 * The six-socket strip used to be covered by `ActivityLights.test.tsx`
 * (removed with the strip itself). What remains, and is not covered
 * elsewhere, is the *other* consumer: a single per-job square. A
 * one-socket flicker is where the shared implementation is most likely to be
 * quietly wrong -- `i % 2 === 0` under reduced motion, an array length tied to
 * a constant somewhere, a "not all sockets the same" rule that is vacuous at
 * count 1 -- so it is tested here rather than discovered in the panel.
 */

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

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

function reduceMotion() {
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
}

describe("useFlicker", () => {
  it("returns one state per requested socket", () => {
    seedRandom();
    const { result } = renderHook(() => useFlicker(1, false));
    expect(result.current).toEqual([false]);
  });

  it("flickers a lone socket in both directions", () => {
    // The per-job square. Nothing in the strip's tests reaches count 1, and a
    // single socket is exactly where an implementation that leans on "the
    // sockets differ from each other" would silently do nothing at all.
    vi.useFakeTimers();
    seedRandom();
    const { result } = renderHook(() => useFlicker(1, true));

    act(() => void vi.advanceTimersByTime(1500));
    const seen = new Set<boolean>();
    for (let n = 0; n < 500; n += 1) {
      act(() => void vi.advanceTimersByTime(8));
      seen.add(result.current[0]);
    }
    expect(seen).toEqual(new Set([false, true]));
  });

  it("keeps flickering even when prefers-reduced-motion is set", () => {
    // The deliberate exception, pinned so it cannot be "fixed" back by
    // someone applying the general rule. Honouring the preference here was
    // tried twice and reported as a bug both times: Windows reports it
    // whenever "Animation effects" is off under Settings > Accessibility >
    // Visual effects, a box cleared for performance, and the strip then sat
    // static -- which is the one thing this panel exists not to do. See the
    // effect body in `useFlicker.ts` for why this is defensible on the
    // specifics (opt-in panel, flashing area far under WCAG 2.3.1).
    reduceMotion();
    vi.useFakeTimers();
    seedRandom();
    const { result } = renderHook(() => useFlicker(1, true));

    // Sample across a window long enough to cover many dwells and assert the
    // socket is observed in BOTH states. A static fallback of either kind --
    // all-on, all-off, or a frozen subset -- fails this, which is the point.
    const seen = new Set<boolean>();
    for (let step = 0; step < 200; step += 1) {
      act(() => void vi.advanceTimersByTime(8));
      seen.add(result.current[0]);
    }
    expect([...seen].sort()).toEqual([false, true]);
  });

  it("stops every timer when it goes inactive", () => {
    vi.useFakeTimers();
    seedRandom();
    const { result, rerender } = renderHook(({ on }) => useFlicker(6, on), {
      initialProps: { on: true },
    });
    act(() => void vi.advanceTimersByTime(800));

    rerender({ on: false });
    expect(result.current.every((v) => !v)).toBe(true);
    act(() => void vi.advanceTimersByTime(5000));
    expect(result.current.every((v) => !v)).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("leaves no timer behind when it unmounts", () => {
    // An orphaned chain keeps calling `setState` on a gone component, which
    // React reports as a warning rather than a failure -- so it is asserted.
    vi.useFakeTimers();
    seedRandom();
    const { unmount } = renderHook(() => useFlicker(6, true));
    act(() => void vi.advanceTimersByTime(800));
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
