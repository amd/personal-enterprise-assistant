// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { countdown, nextEvent, snapshotTask } from "./upNext";
import type { CalendarEvent, TaskRow } from "./types";

function event(
  id: string,
  starts_at: string,
  extra: Partial<CalendarEvent> = {},
): CalendarEvent {
  return {
    event_id: id,
    starts_at,
    is_all_day: false,
    is_cancelled: false,
    ...extra,
  } as unknown as CalendarEvent;
}

const NOW = Date.parse("2026-10-07T12:00:00Z");

describe("nextEvent", () => {
  it("picks the earliest future timed event regardless of input order", () => {
    const events = [
      event("late", "2026-10-07T16:00:00Z"),
      event("soon", "2026-10-07T13:00:00Z"),
      event("mid", "2026-10-07T14:00:00Z"),
    ];

    expect(nextEvent(events, NOW)?.event_id).toBe("soon");
  });

  it("skips all-day, cancelled and already-started events", () => {
    // Each of these is earlier than the real answer, so a filter that missed
    // any one of them would be picked instead.
    const events = [
      event("all-day", "2026-10-07T00:00:00Z", { is_all_day: true }),
      event("cancelled", "2026-10-07T12:30:00Z", { is_cancelled: true }),
      event("started", "2026-10-07T11:30:00Z"),
      event("real", "2026-10-07T15:00:00Z"),
    ];

    expect(nextEvent(events, NOW)?.event_id).toBe("real");
  });

  it("returns null when nothing qualifies", () => {
    expect(nextEvent([], NOW)).toBeNull();
    expect(nextEvent([event("past", "2026-10-07T09:00:00Z")], NOW)).toBeNull();
  });

  it("compares parsed instants, not strings", () => {
    // '.' sorts before 'Z', so as strings the half-second stamp reads as the
    // *later* of the two, though it starts half a second earlier.
    const events = [
      event("whole", "2026-10-07T14:00:01Z"),
      event("fraction", "2026-10-07T14:00:00.500Z"),
    ];

    expect(nextEvent(events, NOW)?.event_id).toBe("fraction");
  });
});

describe("countdown", () => {
  it("drops the hours field under an hour and pads minutes over one", () => {
    expect(countdown(11)).toBe("11m");
    expect(countdown(125)).toBe("2:05h");
  });

  it("clamps a negative distance to zero rather than counting up", () => {
    expect(countdown(-3)).toBe("0m");
  });
});

describe("snapshotTask", () => {
  it("tolerates a task with no context", () => {
    const row = {
      task_key: "k",
      title: "Reply to Dana",
      intent: "reply",
      context: null,
    } as unknown as TaskRow;

    expect(snapshotTask(row)).toEqual({
      task_key: "k",
      title: "Reply to Dana",
      intent: "reply",
      author: "",
      source: "",
    });
  });
});
