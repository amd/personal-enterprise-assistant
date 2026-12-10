// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Windowing for the sync button's activity log. Pure: no I/O, no fixtures, no
// clock of its own beyond the `now` the caller passes.

import type { ActivityEntry } from "./types";

/** The most entries a card ever shows, per issue #17. */
export const ACTIVITY_LIMIT = 10;

/** How far back the card looks, per issue #17. */
export const ACTIVITY_WINDOW_MS = 24 * 60 * 60 * 1000;

/** The `ACTIVITY_LIMIT` most recent entries from the last `ACTIVITY_WINDOW_MS`,
 * newest first.
 *
 * Four things here are decisions, not incidental:
 *
 *  1. **Each `at` is parsed once to a number and only numbers are compared.**
 *     Never sort the raw strings. The backend's `time_utils.isoformat` emits
 *     microseconds only when they are nonzero, so `...T14:00:03Z` and
 *     `...T14:00:03.512431Z` both occur in one response -- and `'.'` (0x2E)
 *     sorts before `'Z'` (0x5A), which puts the *later* timestamp first.
 *
 *  2. **`NaN` is dropped in the same pass as the window filter.**
 *     `new Date("junk").getTime()` is `NaN`, every comparison against it is
 *     false, and a comparator that sees one returns `NaN` -- which gives V8 an
 *     inconsistent ordering. No throw, arbitrary output. It has to go before
 *     the sort, not inside it.
 *
 *  3. **The boundary is inclusive**: an entry exactly `ACTIVITY_WINDOW_MS` old
 *     is kept.
 *
 *  4. **The input is never sorted in place.** `entries` is react-query's cached
 *     array, and mutating it reorders what every other consumer of that cache
 *     sees. Filtering first happens to copy, which is exactly why reordering
 *     these two steps later would look harmless.
 *
 * A future-dated entry is KEPT. Clock skew between this machine and whatever
 * wrote the log is real, but adjudicating it is not this function's job --
 * silently hiding the newest rows would be the worse failure.
 */
export function windowActivity(
  entries: ActivityEntry[],
  now: Date = new Date(),
): ActivityEntry[] {
  const cutoff = now.getTime() - ACTIVITY_WINDOW_MS;
  return entries
    .map((entry) => ({ entry, at: new Date(entry.at).getTime() }))
    .filter(({ at }) => !Number.isNaN(at) && at >= cutoff)
    .sort((a, b) => b.at - a.at)
    .slice(0, ACTIVITY_LIMIT)
    .map(({ entry }) => entry);
}
