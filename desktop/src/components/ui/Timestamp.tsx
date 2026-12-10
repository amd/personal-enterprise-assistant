// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { formatFull, formatTime, parseIso } from "../../lib/time";

/**
 * When a stream entry happened. The one time slot every kind shares.
 *
 * **Nothing at all for `null`, deliberately.** A message written before the
 * app stamped messages carries no time and no backfill can recover one, so
 * there is nothing honest to print -- and an entry showing "today" or the time
 * of the sync beside it would be precise and wrong. Absence is the truthful
 * rendering. The entry is still *positioned* correctly; see `lib/stream.ts`.
 *
 * Today gets a bare clock time, any other day gets weekday, date and time.
 * That one `if` is why there are **no day dividers**: a divider needs a pass
 * over the list, a variant in the entry union to hold it, and a rule for what
 * happens when an undated entry falls on a boundary. The issue never asked for
 * one, and an entry that states its own full date loses nothing.
 */
export function Timestamp({ at }: { at: string | null }) {
  if (!at) return null;
  return (
    <span
      data-stream-time
      className="text-xs text-zinc-500 dark:text-ink-secondary tabular-nums"
    >
      {isToday(at) ? formatTime(at) : formatFull(at)}
    </span>
  );
}

/** Same local-calendar-day comparison `dayLabel` uses, not a 24-hour window. */
function isToday(value: string): boolean {
  const date = parseIso(value);
  const now = new Date();
  return (
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  );
}
