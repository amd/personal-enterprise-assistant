// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, useEffect, useState } from "react";
import { Clock } from "@phosphor-icons/react";
import { firstSeenLabel, formatFull, formatTime, parseIso } from "../../lib/time";
import {
  countdown,
  minutesUntil,
  URGENT_MINUTES,
  type TaskSnapshot,
} from "../../lib/upNext";
import type { CalendarEvent, TaskRow } from "../../lib/types";
import { humanizeIntent, TaskDetails } from "../views/TasksView";
import { Highlight } from "../ui/Highlight";

// The task and calendar blocks the chat stream carries, plus the
// notification a star produced (#113). The task's block leads its chat; the
// next calendar event sits at the live end.
//
// Every string is plain JSX text, never `ui/Markdown`: a task title and a
// meeting subject are text from someone else's mail or calendar, the same rule
// `SyncEntry` states for its log lines.

const LABEL =
  "text-[11px] font-medium uppercase tracking-wide text-zinc-500 dark:text-ink-secondary";
const CARD =
  "rounded-xl border border-zinc-200 dark:border-separator bg-zinc-50/70 dark:bg-surface-raised px-4 py-3";
const TICK_MS = 30_000;

/**
 * The headline and metadata carried by a favourite notification.
 *
 * Large the way the Next Up card sets it, in the app's own face -- #113 asks
 * for "big lettering, roughly as it appears in the UI today, but matching the
 * rest of the font", so this is weight and size only, never a display family.
 */
export function TaskHeadline({ task }: { task: TaskSnapshot }) {
  const meta = [
    humanizeIntent(task.intent),
    task.author,
    task.source.replace(/_/g, " "),
  ].filter(Boolean);
  return (
    <div className="min-w-0">
      <p
        data-task-headline
        className="text-xl font-semibold tracking-tight leading-snug break-words"
      >
        <Highlight text={task.title} />
      </p>
      {meta.length > 0 && (
        <p className="text-xs text-zinc-500 dark:text-ink-secondary mt-1">
          {meta.join(" · ")}
        </p>
      )}
    </div>
  );
}

/** The task this chat is about, opened from the nav: its headline (with where
 * it came from -- Outlook, Teams -- which the nav row no longer carries), then
 * everything a task-list row used to unfold into (`TaskDetails`). */
export const TaskDetailsCard = memo(function TaskDetailsCard({ task }: { task: TaskRow }) {
  const firstSeen = task.first_seen_at;
  return (
    <section aria-label="Active task" className="overflow-hidden rounded-xl border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised">
      <TaskDetails task={task}>
        <header>
          <p className={`${LABEL} mb-1.5`}>Active task</p>
          <h2 data-task-headline className="text-xl font-semibold tracking-tight leading-snug break-words">
            <Highlight text={task.title} />
          </h2>
          <p className="mt-1.5 flex items-start gap-1.5 text-xs leading-5 text-zinc-600 dark:text-ink-secondary">
            <Clock size={14} className="mt-[3px] shrink-0" aria-hidden="true" />
            {firstSeen && Number.isFinite(parseIso(firstSeen).getTime()) ? (
              <time dateTime={firstSeen} title="Based on the earliest linked source.">
                <span className="font-medium">{firstSeenLabel(firstSeen)}</span>
                <span className="mx-1.5" aria-hidden="true">·</span>
                {formatFull(firstSeen)}
              </time>
            ) : (
              <span title="No linked source has a usable date.">Age unknown</span>
            )}
          </p>
        </header>
      </TaskDetails>
    </section>
  );
});

/**
 * The next meeting and how long until it starts.
 *
 * It ticks itself, so the countdown moves without the stream re-rendering:
 * *which* event is next is the stream's decision (`lib/upNext.nextEvent`),
 * how far away it is belongs to this block alone.
 */
export const NextEventCard = memo(function NextEventCard({
  event,
}: {
  event: CalendarEvent;
}) {
  const now = useNow(TICK_MS);
  const minutesAway = minutesUntil(event, now);
  // Accent ink, not red: a meeting that is merely close is urgent rather than
  // dangerous, the same call `NextUpCard` makes.
  const urgent = minutesAway < URGENT_MINUTES;
  return (
    <section aria-label="Next event" className={CARD}>
      <p className={`${LABEL} mb-1.5`}>Next event</p>
      <div className="flex items-baseline gap-3">
        {/* Tabular figures so the countdown does not jitter sideways as the
            digits change under it once a minute. */}
        <span
          data-countdown
          className={`text-2xl font-semibold tabular-nums tracking-tight shrink-0 ${
            urgent ? "text-accent-ink" : ""
          }`}
        >
          {countdown(minutesAway)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm truncate">{event.subject}</span>
          <span className="block text-xs text-zinc-500 dark:text-ink-secondary">
            {formatTime(event.starts_at)}
            {event.location && <> · {event.location}</>}
          </span>
        </span>
      </div>
    </section>
  );
});

/**
 * "This task has been made the active task." A notification: the star icon in
 * the time row (`Stream.tsx`'s `ENTRY_ICON`) says the system did this, the
 * headline says what.
 */
export const TaskSelectedEntry = memo(function TaskSelectedEntry({
  task,
}: {
  task: TaskSnapshot;
}) {
  return (
    <div>
      <p className="text-sm font-medium mb-1">Made the active task</p>
      <TaskHeadline task={task} />
    </div>
  );
});

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
  return now;
}
