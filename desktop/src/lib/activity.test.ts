// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { ACTIVITY_LIMIT, ACTIVITY_WINDOW_MS, windowActivity } from "./activity";
import { formatTime } from "./time";
import type { ActivityEntry } from "./types";

const NOW = new Date("2026-10-02T20:00:00Z");

function entry(at: string, detail = "did a thing"): ActivityEntry {
  return { at, task: "outlook_mail", detail };
}

/** `count` entries, one per hour going back from `NOW`, newest first. */
function hourly(count: number): ActivityEntry[] {
  return Array.from({ length: count }, (_, i) =>
    entry(
      new Date(NOW.getTime() - i * 60 * 60 * 1000).toISOString(),
      `entry ${i} hours back`,
    ),
  );
}

describe("windowActivity", () => {
  it("returns at most ACTIVITY_LIMIT entries, all inside the window, newest first", () => {
    // 25 entries spanning 48 hours -- the stub's own shape.
    const result = windowActivity(hourly(25), NOW);

    expect(result).toHaveLength(ACTIVITY_LIMIT);
    for (const row of result) {
      expect(new Date(row.at).getTime()).toBeGreaterThanOrEqual(
        NOW.getTime() - ACTIVITY_WINDOW_MS,
      );
    }
    expect(result[0].at).toBe(NOW.toISOString());
    const times = result.map((r) => new Date(r.at).getTime());
    expect(times).toEqual([...times].sort((a, b) => b - a));
  });

  it("drops an entry older than the window and keeps one exactly on the boundary", () => {
    const boundary = new Date(NOW.getTime() - ACTIVITY_WINDOW_MS).toISOString();
    const stale = new Date(NOW.getTime() - ACTIVITY_WINDOW_MS - 1).toISOString();

    const result = windowActivity(
      [entry(boundary, "on the boundary"), entry(stale, "one ms too old")],
      NOW,
    );

    expect(result.map((r) => r.detail)).toEqual(["on the boundary"]);
  });

  it("orders a shuffled input newest-first", () => {
    const ordered = hourly(5);
    const shuffled = [ordered[3], ordered[0], ordered[4], ordered[1], ordered[2]];

    const result = windowActivity(shuffled, NOW);

    expect(result.map((r) => r.detail)).toEqual(ordered.map((r) => r.detail));
  });

  it("orders mixed-precision timestamps in the same second correctly", () => {
    // The backend's `time_utils.isoformat` emits microseconds only when they
    // are nonzero, so these two shapes coexist in one response. A naive sort on
    // the raw string puts the LATER one second because '.' (0x2E) < 'Z' (0x5A).
    const whole = entry("2026-10-02T19:00:03Z", "whole second");
    const fractional = entry("2026-10-02T19:00:03.512431Z", "same second, later");

    const result = windowActivity([whole, fractional], NOW);

    expect(result.map((r) => r.detail)).toEqual([
      "same second, later",
      "whole second",
    ]);
  });

  it("drops an unparseable timestamp without disturbing the rest", () => {
    const good = hourly(3);
    const result = windowActivity(
      [good[1], entry("not a timestamp", "junk"), good[2], good[0]],
      NOW,
    );

    expect(result.map((r) => r.detail)).toEqual(good.map((r) => r.detail));
  });

  it("does not mutate its input", () => {
    const input = hourly(5);
    const before = input.map((r) => r.detail);

    windowActivity(input, NOW);

    expect(input.map((r) => r.detail)).toEqual(before);
  });

  it("keeps a future-dated entry rather than adjudicating clock skew", () => {
    const future = entry(
      new Date(NOW.getTime() + 60 * 60 * 1000).toISOString(),
      "from the future",
    );

    const result = windowActivity([...hourly(3), future], NOW);

    expect(result[0].detail).toBe("from the future");
  });
});

describe("formatTime, as the activity row renders it", () => {
  it("renders a UTC instant as a local clock time", () => {
    // ICU 72-75 put U+202F before AM/PM and ICU 76+ put U+0020. Normalising
    // pins the format rather than the ICU build the host happens to ship.
    expect(formatTime("2026-10-02T14:00:41Z").replace(/ /g, " ")).toBe(
      "7:00 AM",
    );
  });
});
