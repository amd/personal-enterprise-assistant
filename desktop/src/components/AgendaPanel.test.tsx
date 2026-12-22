// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { AgendaPanel } from "./AgendaPanel";
import { api } from "../lib/api";
import type { CalendarEvent } from "../lib/types";

// Mocking the module, not the hook: `AgendaPanel` still goes through
// `useCalendarEvents` -> `api.calendarEvents` exactly as it does in
// production, but the data is fixed. `ActivityLogCard.test.tsx` is the shape.
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, calendarEvents: vi.fn() } };
});

const calendarEvents = vi.mocked(api.calendarEvents);

// There is no frozen clock here, same as the backend -- real-clock
// arithmetic. `AgendaPanel` filters to `dayLabel(event.starts_at) ===
// "Today"`, which is the *local calendar day*, not "within N hours of now" --
// so a bare offset from Date.now() falls out of the panel whenever the test
// runs near either end of the day (a "past" fixture lands yesterday before
// ~03:00, an "upcoming" one lands tomorrow after ~23:00). These helpers clamp
// into today's local day instead, while still guaranteeing the ordering the
// tests depend on: a past fixture's `ends_at` is strictly before now, an
// upcoming fixture's `starts_at` is strictly after it.
function startOfLocalDay(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

function endOfLocalDay(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate(), 23, 59, 59, 999);
}

/** A single instant strictly before now, clamped to today's calendar day. */
function pastInstant(offsetMinutes: number): string {
  const now = Date.now();
  const dayStart = startOfLocalDay(new Date(now)).getTime();
  const naive = now + offsetMinutes * 60_000;
  const clamped = Math.max(Math.min(naive, now - 60_000), dayStart);
  return new Date(clamped).toISOString();
}

/**
 * Two timestamps before now, both still within today, for a "past" fixture's
 * starts_at/ends_at. `offsetMinutes` is how far before now the fixture would
 * naively start; clamped to leave `ends_at` strictly before `Date.now()` and
 * both timestamps on today's calendar day.
 */
function pastTimes(offsetMinutes: number, durationMinutes: number): [string, string] {
  const now = Date.now();
  const dayStart = startOfLocalDay(new Date(now)).getTime();
  const naiveEnd = now + offsetMinutes * 60_000 + durationMinutes * 60_000;
  const end = Math.min(naiveEnd, now - 60_000);
  const start = Math.max(end - durationMinutes * 60_000, dayStart);
  return [new Date(start).toISOString(), new Date(end).toISOString()];
}

/**
 * Two timestamps after now, both still within today, for an "upcoming"
 * fixture's starts_at/ends_at. Clamped to leave `starts_at` strictly after
 * `Date.now()` and both timestamps on today's calendar day.
 */
function upcomingTimes(offsetMinutes: number, durationMinutes: number): [string, string] {
  const now = Date.now();
  const dayEnd = endOfLocalDay(new Date(now)).getTime();
  const naiveStart = now + offsetMinutes * 60_000;
  const start = Math.max(Math.min(naiveStart, dayEnd - durationMinutes * 60_000), now + 60_000);
  const end = Math.min(start + durationMinutes * 60_000, dayEnd);
  return [new Date(start).toISOString(), new Date(end).toISOString()];
}

// The fixtures below need at most 45 minutes of "past" room (now back to
// local midnight) and 30 minutes of "future" room (now up to the next local
// midnight) to stay both in-order and within today's calendar day -- the
// floor is the "no end time" fixture below, which must be more than
// DEFAULT_DURATION_MINUTES (30) in the past to read as ended at all. Close
// enough to either boundary and there is genuinely no room for both a past
// and an upcoming fixture on the same calendar day -- skip honestly rather
// than emit a timestamp that isn't actually in the past or future.
const REQUIRED_PAST_MINUTES = 45;
const REQUIRED_FUTURE_MINUTES = 30;
const now = new Date();
const minutesIntoDay = now.getHours() * 60 + now.getMinutes();
const tooCloseToMidnight =
  minutesIntoDay < REQUIRED_PAST_MINUTES || minutesIntoDay > 24 * 60 - REQUIRED_FUTURE_MINUTES;

let nextId = 0;

function event(overrides: Partial<CalendarEvent> = {}): CalendarEvent {
  nextId += 1;
  const [starts_at, ends_at] = upcomingTimes(15, 15);
  return {
    handle: "ME001",
    event_id: `evt-${nextId}`,
    subject: `Event ${nextId}`,
    starts_at,
    ends_at,
    location: "",
    attendees: [],
    is_all_day: false,
    you_organize_it: false,
    in_briefing_window: false,
    is_cancelled: false,
    conflicts_with: [],
    ...overrides,
  };
}

function noop(): void {}

beforeEach(() => {
  nextId = 0;
  calendarEvents.mockReset();
  // jsdom does not implement matchMedia; `DayTimeline` reads it once on mount
  // for `prefersReducedMotion`. No test here cares which way it resolves.
  window.matchMedia ??= ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
});

async function renderAgenda(events: CalendarEvent[]) {
  calendarEvents.mockResolvedValue(events);
  const utils = renderWithClient(<AgendaPanel onMove={noop} onProposed={noop} />);
  await waitFor(() => expect(calendarEvents).toHaveBeenCalled());
  // Let the query resolve and the panel paint past the loading skeleton.
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  return utils;
}

describe.skipIf(tooCloseToMidnight)(
  "AgendaPanel (skipped too close to local midnight: no room for both a past and an upcoming fixture on today's calendar day)",
  () => {
    it("shows the meeting ID before the subject and the assigned project on hover", async () => {
      const [starts_at, ends_at] = upcomingTimes(15, 15);
      await renderAgenda([event({
        subject: "Review", handle: "ME123", project_name: "Planning", starts_at, ends_at,
      })]);
      expect(screen.getByTitle(/ME123 · Review · Planning/).textContent).toContain("ME123 Review");
    });

    it("renders a finished event, distinguished from an upcoming one", async () => {
      const [pastStart, pastEnd] = pastTimes(-45, 15);
      const [upStart, upEnd] = upcomingTimes(15, 15);
      const past = event({ subject: "Past Meeting", starts_at: pastStart, ends_at: pastEnd });
      const upcoming = event({ subject: "Upcoming Meeting", starts_at: upStart, ends_at: upEnd });
      await renderAgenda([past, upcoming]);

      const pastBlock = screen.getByTitle(/Past Meeting \(ended\)/);
      const upcomingBlock = screen.getByTitle(/Upcoming Meeting$/);
      expect(pastBlock.className).toContain("bg-zinc-100");
      expect(upcomingBlock.className).toContain("bg-accent-ink/10");
    });

    it("exposes no Move/Cancel control on a finished event the user organises, unlike an upcoming one", async () => {
      const [pastStart, pastEnd] = pastTimes(-45, 15);
      const [upStart, upEnd] = upcomingTimes(15, 15);
      const past = event({
        subject: "Finished, mine",
        starts_at: pastStart,
        ends_at: pastEnd,
        you_organize_it: true,
      });
      const upcoming = event({
        subject: "Upcoming, mine",
        starts_at: upStart,
        ends_at: upEnd,
        you_organize_it: true,
      });
      await renderAgenda([past, upcoming]);

      const pastBlock = screen.getByTitle(/Finished, mine \(ended\)/);
      const upcomingBlock = screen.getByTitle(/Upcoming, mine$/);
      expect(
        pastBlock.querySelectorAll("button").length,
      ).toBe(0);
      expect(upcomingBlock.querySelector("button")).not.toBeNull();
    });

    it("strikes through a cancelled past event but not a merely-past one", async () => {
      const [cancelledStart, cancelledEnd] = pastTimes(-45, 15);
      const [justFinishedStart, justFinishedEnd] = pastTimes(-45, 15);
      const cancelledPast = event({
        subject: "Cancelled Past",
        starts_at: cancelledStart,
        ends_at: cancelledEnd,
        is_cancelled: true,
      });
      const past = event({
        subject: "Just Finished",
        starts_at: justFinishedStart,
        ends_at: justFinishedEnd,
      });
      await renderAgenda([cancelledPast, past]);

      const cancelledTitle = screen.getByText("Cancelled Past");
      const pastTitle = screen.getByText("Just Finished");
      expect(cancelledTitle.className).toContain("line-through");
      expect(pastTitle.className).not.toContain("line-through");
    });

    it("reads an event with no end time as past once DEFAULT_DURATION_MINUTES has elapsed", async () => {
      const noEndTime = event({
        subject: "No End Time",
        starts_at: pastInstant(-40), // more than the 30-minute default duration ago
        ends_at: null,
      });
      await renderAgenda([noEndTime]);

      expect(screen.getByTitle(/No End Time \(ended\)/)).toBeTruthy();
    });

    it("still lays out overlapping finished meetings into readable side-by-side columns", async () => {
      const [aStart, aEnd] = pastTimes(-45, 20);
      const [bStart, bEnd] = pastTimes(-40, 20);
      const [cStart, cEnd] = pastTimes(-35, 20);
      const a = event({ subject: "Overlap A", starts_at: aStart, ends_at: aEnd });
      const b = event({ subject: "Overlap B", starts_at: bStart, ends_at: bEnd });
      const c = event({ subject: "Overlap C", starts_at: cStart, ends_at: cEnd });
      await renderAgenda([a, b, c]);

      const blocks = [
        screen.getByTitle(/Overlap A \(ended\)/),
        screen.getByTitle(/Overlap B \(ended\)/),
        screen.getByTitle(/Overlap C \(ended\)/),
      ];
      const lefts = new Set(blocks.map((b) => b.style.left));
      // Three mutually-overlapping events need three distinct columns.
      expect(lefts.size).toBe(3);
    });

    // AC7 characterisation, not red-first: this passes today. The glyph has
    // no real jsdom coverage anywhere else -- `tests/test_design_tokens.py:
    // 224-226` is a whole-file substring scan, and the one fixture it checks
    // against pins `conflicts_with: []` (`:104`), so the "has a conflict"
    // branch has never actually been rendered and asserted on before. Pinning
    // it here protects it from #109's move of the agenda into a shorter strip
    // under the task list, which touches nothing about this logic but is
    // exactly the kind of change that regresses something nobody was
    // watching.
    it("marks an overlapping event with the conflict glyph, and leaves a solo event unmarked", async () => {
      const [start, end] = upcomingTimes(15, 15);
      const conflicted = event({
        subject: "Double Booked",
        starts_at: start,
        ends_at: end,
        conflicts_with: ["Other Meeting"],
      });
      const clear = event({ subject: "Solo Meeting" });
      await renderAgenda([conflicted, clear]);

      // `hasConflict` is `conflicts_with.length > 0` (AgendaPanel.tsx:373);
      // the glyph's whole contract is this label (:415), since that is what a
      // screen reader actually announces -- the icon itself carries no text.
      expect(screen.getByLabelText("Overlaps with Other Meeting")).toBeTruthy();
      expect(
        screen.getByTitle(/Double Booked/).querySelector('[aria-label^="Overlaps with"]'),
      ).not.toBeNull();
      expect(
        screen.getByTitle(/Solo Meeting/).querySelector('[aria-label^="Overlaps with"]'),
      ).toBeNull();
    });
  },
);
