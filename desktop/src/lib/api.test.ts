// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, beforeEach } from "vitest";
import {
  ApiError,
  api,
  setActivityLogStubDelay,
  setActivityLogStubMode,
} from "./api";
import { ACTIVITY_LIMIT, ACTIVITY_WINDOW_MS, windowActivity } from "./activity";

// Pins the shape of the TEMPORARY activity-log stub, because issue #17 states
// its fixture's properties literally and the PR's evidence quotes them. These
// go away with the stub itself.
//
// Braced hooks throughout: vitest treats a function returned from a hook as
// that hook's teardown.
beforeEach(() => {
  setActivityLogStubDelay(0);
});

const HOUR_MS = 60 * 60 * 1000;

describe("the activity-log stub", () => {
  it("returns 25 entries spanning a full 48 hours", async () => {
    const now = Date.now();
    const entries = await api.activityLog();

    expect(entries).toHaveLength(25);

    const ages = entries.map((e) => now - new Date(e.at).getTime());
    // Newest essentially at "now"; oldest a full window-and-a-half back. A
    // second of slack each way, because the fixture is built against its own
    // `Date.now()` and the timestamps are truncated to whole seconds.
    expect(Math.min(...ages)).toBeLessThan(1_000);
    expect(Math.max(...ages)).toBeGreaterThanOrEqual(48 * HOUR_MS - 1_000);
  });

  it("puts more than the limit inside the window, so the cap always bites", () => {
    // Otherwise "at most 10" would be satisfied by there never being 10.
    const now = Date.now();
    return api.activityLog().then((entries) => {
      const inWindow = entries.filter(
        (e) => new Date(e.at).getTime() >= now - ACTIVITY_WINDOW_MS,
      );
      expect(inWindow.length).toBeGreaterThan(ACTIVITY_LIMIT);
      expect(windowActivity(entries)).toHaveLength(ACTIVITY_LIMIT);
    });
  });

  it("carries the content the card has to survive", async () => {
    const entries = await api.activityLog();

    // A detail long enough to need wrapping.
    expect(Math.max(...entries.map((e) => e.detail.length))).toBeGreaterThanOrEqual(120);
    // A source that found nothing still produces a line that reads naturally.
    expect(entries.some((e) => /^found no /.test(e.detail))).toBe(true);
    // More than one source.
    expect(new Set(entries.map((e) => e.task)).size).toBeGreaterThan(1);
  });

  it("emits UTC ISO-8601 with a trailing Z, at mixed precision", async () => {
    const entries = await api.activityLog();

    for (const entry of entries) {
      expect(entry.at).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$/);
    }
    // The string-sort trap: two entries in the SAME second, one carrying
    // sub-second digits and one not, exactly as the backend emits them.
    const seconds = entries.map((e) => e.at.slice(0, 19));
    const pair = entries.filter((e) => e.at.slice(0, 19) === seconds[seconds.length - 1]);
    expect(pair).toHaveLength(2);
    expect(pair.filter((e) => e.at.includes("."))).toHaveLength(1);
  });

  it("serves the empty and error branches from localStorage, with no source edit", async () => {
    setActivityLogStubMode("empty");
    await expect(api.activityLog()).resolves.toEqual([]);

    setActivityLogStubMode("error");
    await expect(api.activityLog()).rejects.toBeInstanceOf(ApiError);
  });
});
