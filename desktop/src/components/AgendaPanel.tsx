// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useRef, useState } from "react";
import { CalendarCheck, CrownSimple, Warning } from "@phosphor-icons/react";
import { useCalendarEvents, useProposeCancel } from "../hooks/useApi";
import { dayLabel, formatTime, hourLabel, minutesSinceMidnight, parseIso } from "../lib/time";
import { EmptyState } from "./ui/EmptyState";
import { SkeletonLines } from "./ui/Skeleton";
import { ErrorBanner } from "./ui/ErrorBanner";
import type { CalendarEvent } from "../lib/types";

interface Props {
  onMove: (event: CalendarEvent) => void;
  /** Called once a cancel has been proposed, so the shell can point the
   * user at Approvals -- this route only proposes, it never writes. */
  onProposed: () => void;
}

const HOUR_HEIGHT = 56; // px per hour of the timeline
const PX_PER_MINUTE = HOUR_HEIGHT / 60;
const MIN_BLOCK_HEIGHT = 22; // px -- a 10-minute meeting still needs to be readable and clickable
const DEFAULT_DURATION_MINUTES = 30; // when the connector never got an end time
const RECENTER_INTERVAL_MS = 5 * 60_000; // how often the now-line glides back to the anchor
const NOW_TICK_MS = 60_000; // how often `now` itself advances -- tighter than the glide so a
// just-ended meeting's past treatment (and the loss of its Move/Cancel controls) lands within
// a minute, not up to five. A minute is the coarsest tick that still keeps the two in step:
// anything slower and a meeting stays actionable for several minutes after it has ended.
const SNAP_BACK_DELAY_MS = 5_000; // idle time after a manual scroll before re-centering
const SCROLL_ANIMATION_MS = 500; // within the 450-600ms window that still reads as a deliberate glide
const NOW_ANCHOR_FRACTION = 1 / 3; // how far down the viewport the now-line sits, leaving the rest for what is ahead
const TIMELINE_TOP_MARGIN = 8; // px -- the `my-2` on the timeline content, which offsets every hour line with it

/** Ease-in-out cubic -- slow start, fast middle, slow finish, so the snap-back
 * reads as the view settling rather than jumping. */
function easeInOutCubic(t: number): number {
  return t < 0.5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2;
}

/** Where scrollTop needs to be so nowMin sits a third of the way down the
 * viewport, clamped to what the container can actually scroll to.
 *
 * A third rather than half because the two halves are not worth the same:
 * below the line is what is coming, above it is what is done. Anchoring high
 * spends the screen on the part that can still be acted on.
 *
 * The clamp is also what makes the end of the day work. Once the timeline has
 * scrolled as far as it can, `max` wins and the line resumes travelling down
 * the page on its own -- which is correct, since there is nothing left to
 * scroll into view behind it. */
function anchoredScrollTop(container: HTMLDivElement, nowMin: number): number {
  // The line is drawn inside a content box with a top margin, so its distance
  // from the top of the scrolled content is that margin plus its own offset.
  // Leaving it out put the line one margin lower than asked for, in every
  // state -- small, but enough to make "a third down" not quite land.
  const lineTop = TIMELINE_TOP_MARGIN + nowMin * PX_PER_MINUTE;
  const target = lineTop - container.clientHeight * NOW_ANCHOR_FRACTION;
  const max = container.scrollHeight - container.clientHeight;
  return Math.max(0, Math.min(target, max));
}

/** A rAF tween, not `scrollTo({behavior: "smooth"})` -- the native smooth
 * scroll's duration isn't ours to set, and it fights a second tween started
 * mid-flight. `isAnimatingRef` is set for the tween's duration so the scroll
 * handler that listens for *user* scrolls can tell this apart from one. */
function animateScrollTo(
  container: HTMLDivElement,
  target: number,
  rafRef: { current: number | null },
  isAnimatingRef: { current: boolean },
): void {
  if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
  const start = container.scrollTop;
  const delta = target - start;
  if (Math.abs(delta) < 1) return;
  const startTime = performance.now();
  isAnimatingRef.current = true;
  function step(time: number): void {
    const t = Math.min(1, (time - startTime) / SCROLL_ANIMATION_MS);
    container.scrollTop = start + delta * easeInOutCubic(t);
    if (t < 1) {
      rafRef.current = requestAnimationFrame(step);
    } else {
      isAnimatingRef.current = false;
      rafRef.current = null;
    }
  }
  rafRef.current = requestAnimationFrame(step);
}

/**
 * A single day's timeline, not a multi-day list -- the shape the user asked
 * for so free stretches are a shape on the page, not something you have to
 * infer by reading gaps between list rows. Only today; anything the gate
 * would refuse to act on tomorrow has no bearing on whether a slot is free
 * right now.
 */
export function AgendaPanel({ onMove, onProposed }: Props) {
  const { data, isLoading, error } = useCalendarEvents(1);
  const proposeCancel = useProposeCancel();
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), NOW_TICK_MS);
    return () => clearInterval(id);
  }, []);

  const today = useMemo(
    () => (data ?? []).filter((event) => dayLabel(event.starts_at) === "Today"),
    [data],
  );

  // All three non-timeline branches scroll inside whatever height they are
  // given, rather than being fixed boxes sitting in a flexible parent. That is
  // load-bearing, not defensive: the panel is a strip under the task list
  // sized at one third of the pane (`RightDock.tsx: AGENDA_STRIP`), which is
  // 216px at the smallest reachable window, and `EmptyState` alone is ~240px
  // before its text wraps -- `py-16` is 128px of padding on its own. So the
  // empty state genuinely loses there and must scroll. These used to be plain
  // boxes that would simply overflow the pane instead.
  if (isLoading)
    return (
      <div className="flex-1 min-h-0 overflow-y-auto p-4">
        <SkeletonLines count={5} />
      </div>
    );
  if (error)
    return (
      <div className="flex-1 min-h-0 overflow-y-auto p-4">
        <ErrorBanner error={error} />
      </div>
    );
  if (today.length === 0) {
    return (
      <div className="flex-1 min-h-0 overflow-y-auto">
        <EmptyState
          icon={CalendarCheck}
          title="Nothing on the calendar today"
          detail="The rest of today is clear, as far as this sync has fetched."
        />
      </div>
    );
  }

  const allDay = today.filter((event) => event.is_all_day);
  const timed = today.filter((event) => !event.is_all_day);

  function handleCancel(eventId: string): void {
    proposeCancel.mutate({ eventId }, { onSuccess: onProposed });
  }

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {allDay.length > 0 && (
        // Capped and scrollable, because `shrink-0` means this row wins over
        // the timeline unconditionally. The chips wrap at this width, and a
        // holiday plus two multi-day OOO blocks plus two all-day meetings is
        // an ordinary Tuesday here -- two or three wrapped rows is most of the
        // strip at a short window, leaving the actual day a sliver. `shrink-0` stays so
        // the row is not squeezed to nothing either; `max-h-16` is what bounds
        // it to roughly two rows with the rest reachable by scrolling.
        <div className="flex flex-wrap gap-1.5 p-3 pb-2 border-b border-zinc-200 dark:border-separator shrink-0 max-h-16 overflow-y-auto overscroll-contain">
          {allDay.map((event) => (
            <span
              key={event.event_id}
              className={`text-[11px] px-2 py-1 rounded-md bg-accent-ink/10 text-accent-ink truncate max-w-full ${
                event.is_cancelled ? "line-through opacity-50 dark:opacity-100" : ""
              }`}
              title={meetingLabel(event)}
            >
              <MeetingSubject event={event} />
            </span>
          ))}
        </div>
      )}
      <DayTimeline
        events={timed}
        now={now}
        onMove={onMove}
        onCancel={handleCancel}
        cancelling={proposeCancel.isPending}
        cancellingId={proposeCancel.variables?.eventId}
      />
    </div>
  );
}

interface LaidOutEvent {
  event: CalendarEvent;
  startMin: number;
  endMin: number;
  column: number;
  columns: number;
}

/** Minutes-since-midnight for an event's span, clamped to today -- an
 * overnight meeting's end rolls onto tomorrow's clock face otherwise. */
function eventMinutes(event: CalendarEvent): { startMin: number; endMin: number } {
  const start = parseIso(event.starts_at);
  const startMin = minutesSinceMidnight(start);
  if (!event.ends_at) return { startMin, endMin: startMin + DEFAULT_DURATION_MINUTES };

  const end = parseIso(event.ends_at);
  const sameDay =
    end.getFullYear() === start.getFullYear() &&
    end.getMonth() === start.getMonth() &&
    end.getDate() === start.getDate();
  const endMin = sameDay ? minutesSinceMidnight(end) : 24 * 60;
  return { startMin, endMin: Math.max(endMin, startMin + 5) };
}

/** Packs overlapping events into side-by-side columns, Google-Calendar-day-view
 * style: sweep by start time, place each event in the first column whose last
 * occupant has already ended, and size every event in a connected cluster of
 * overlaps to that cluster's column count. */
function layoutColumns(events: CalendarEvent[]): LaidOutEvent[] {
  const spans = events
    .map((event) => ({ event, ...eventMinutes(event) }))
    .sort((a, b) => a.startMin - b.startMin || a.endMin - b.endMin);

  const result: LaidOutEvent[] = [];
  let cluster: LaidOutEvent[] = [];
  let columnEnds: number[] = [];
  let clusterEnd = -Infinity;

  function flush(): void {
    if (cluster.length === 0) return;
    const columns = Math.max(...cluster.map((item) => item.column)) + 1;
    for (const item of cluster) item.columns = columns;
    result.push(...cluster);
    cluster = [];
    columnEnds = [];
    clusterEnd = -Infinity;
  }

  for (const span of spans) {
    if (cluster.length > 0 && span.startMin >= clusterEnd) flush();
    let column = columnEnds.findIndex((end) => end <= span.startMin);
    if (column === -1) {
      column = columnEnds.length;
      columnEnds.push(span.endMin);
    } else {
      columnEnds[column] = span.endMin;
    }
    clusterEnd = Math.max(clusterEnd, span.endMin);
    cluster.push({ event: span.event, startMin: span.startMin, endMin: span.endMin, column, columns: 1 });
  }
  flush();
  return result;
}

function DayTimeline({
  events,
  now,
  onMove,
  onCancel,
  cancelling,
  cancellingId,
}: {
  events: CalendarEvent[];
  now: Date;
  onMove: (event: CalendarEvent) => void;
  onCancel: (eventId: string) => void;
  cancelling: boolean;
  cancellingId: string | undefined;
}) {
  const laidOut = useMemo(() => layoutColumns(events), [events]);
  const nowMin = minutesSinceMidnight(now);
  const containerRef = useRef<HTMLDivElement>(null);
  const hasScrolled = useRef(false);
  const isFirstTick = useRef(true); // skip the recenter-on-tick effect's first run -- the mount effect already placed it
  const isAnimatingRef = useRef(false); // true only while our own tween is driving scrollTop
  const isUserActiveRef = useRef(false); // true from a real scroll until the snap-back fires
  const rafRef = useRef<number | null>(null);
  const idleTimeoutRef = useRef<number | null>(null);
  const nowMinRef = useRef(nowMin); // so the snap-back timeout re-centers on the latest time, not a stale one
  const [prefersReducedMotion] = useState(
    () => window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  );

  useEffect(() => {
    nowMinRef.current = nowMin;
  }, [nowMin]);

  // The full day, always -- a range that shrank around "business hours"
  // would hide the current-time line the moment it ran past 8pm, which
  // defeats a view whose entire point is "where does today stand right now."
  const totalHeight = 24 * 60 * PX_PER_MINUTE;

  // The now-line sits at NOW_ANCHOR_FRACTION down the viewport, always --
  // place it there once on mount (a jump, nothing to animate from yet).
  useEffect(() => {
    if (hasScrolled.current || !containerRef.current) return;
    hasScrolled.current = true;
    containerRef.current.scrollTop = anchoredScrollTop(containerRef.current, nowMin);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentionally mount-only; nowMin is read once
  }, []);

  // Every 5-minute tick, glide back to the anchor -- unless a manual scroll
  // is still active, in which case the snap-back timeout below owns it.
  // `now` itself ticks every minute (NOW_TICK_MS), which is tighter than this
  // glide needs: bucketing to a 5-minute window keeps the glide at its
  // original cadence while `nowMin`, read live through the closure below,
  // still carries the finer tick for everything else that depends on it.
  const recenterBucket = Math.floor(nowMin / (RECENTER_INTERVAL_MS / 60_000));
  useEffect(() => {
    if (isFirstTick.current) {
      isFirstTick.current = false;
      return;
    }
    if (!containerRef.current || isUserActiveRef.current) return;
    const target = anchoredScrollTop(containerRef.current, nowMin);
    if (prefersReducedMotion) containerRef.current.scrollTop = target;
    else animateScrollTo(containerRef.current, target, rafRef, isAnimatingRef);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- bucketed to 5 minutes on purpose, see comment above
  }, [recenterBucket, prefersReducedMotion]);

  // Manual scroll wins immediately (the line is positioned in scrolled
  // content, so it moves with it for free); after 5s of no further scroll,
  // glide back to the anchor. `isAnimatingRef` tells our own tween's scroll
  // events apart from the user's, so the snap-back doesn't retrigger itself.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    function handleScroll(): void {
      if (isAnimatingRef.current) return;
      isUserActiveRef.current = true;
      if (idleTimeoutRef.current !== null) window.clearTimeout(idleTimeoutRef.current);
      idleTimeoutRef.current = window.setTimeout(() => {
        isUserActiveRef.current = false;
        idleTimeoutRef.current = null;
        if (!containerRef.current) return;
        const target = anchoredScrollTop(containerRef.current, nowMinRef.current);
        if (prefersReducedMotion) containerRef.current.scrollTop = target;
        else animateScrollTo(containerRef.current, target, rafRef, isAnimatingRef);
      }, SNAP_BACK_DELAY_MS);
    }

    container.addEventListener("scroll", handleScroll, { passive: true });
    return () => {
      container.removeEventListener("scroll", handleScroll);
      if (idleTimeoutRef.current !== null) window.clearTimeout(idleTimeoutRef.current);
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    };
  }, [prefersReducedMotion]);

  const hours: number[] = [];
  for (let hour = 0; hour <= 24; hour++) hours.push(hour);

  return (
    // Scrolls, but draws no scrollbar: the hour grid already says where you are.
    <div
      ref={containerRef}
      className="flex-1 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
    >
      <div className="relative ml-12 mr-3 my-2" style={{ height: totalHeight }}>
        {hours.map((hour) => (
          <div
            key={hour}
            className="absolute left-0 right-0 border-t border-zinc-200 dark:border-separator"
            style={{ top: hour * 60 * PX_PER_MINUTE }}
          >
            <span className="absolute -left-12 -top-[7px] w-10 text-right text-[10px] font-mono text-zinc-400 dark:text-ink-secondary pr-1.5">
              {hourLabel(hour)}
            </span>
          </div>
        ))}

        <div
          className="absolute left-0 right-0 z-20 flex items-center pointer-events-none"
          style={{ top: nowMin * PX_PER_MINUTE }}
        >
          <span className="w-1.5 h-1.5 rounded-full bg-rose-500 -ml-[3px] shrink-0" />
          <span className="flex-1 border-t border-rose-500" />
        </div>

        {laidOut.map((item) => (
          <EventBlock
            key={item.event.event_id}
            item={item}
            nowMin={nowMin}
            onMove={onMove}
            onCancel={onCancel}
            cancelling={cancelling && cancellingId === item.event.event_id}
          />
        ))}
      </div>
    </div>
  );
}

function EventBlock({
  item,
  nowMin,
  onMove,
  onCancel,
  cancelling,
}: {
  item: LaidOutEvent;
  nowMin: number;
  onMove: (event: CalendarEvent) => void;
  onCancel: (eventId: string) => void;
  cancelling: boolean;
}) {
  const { event, startMin, endMin, column, columns } = item;
  const [confirming, setConfirming] = useState(false);
  const hasConflict = event.conflicts_with.length > 0;
  // An event is past when its end is behind now -- `endMin` already resolves
  // the NULL-`ends_at` case to `startMin + DEFAULT_DURATION_MINUTES`
  // (eventMinutes), so a missing end time reads as past the same way.
  const isPast = endMin <= nowMin;
  const canAct = event.you_organize_it && !event.is_cancelled && !isPast;

  const top = startMin * PX_PER_MINUTE;
  const height = Math.max(MIN_BLOCK_HEIGHT, (endMin - startMin) * PX_PER_MINUTE);
  const widthPct = 100 / columns;
  const timeRange = event.ends_at
    ? `${formatTime(event.starts_at)} - ${formatTime(event.ends_at)}`
    : formatTime(event.starts_at);
  const title = isPast ? `${timeRange} · ${meetingLabel(event)} (ended)` : `${timeRange} · ${meetingLabel(event)}`;

  return (
    <div
      // Container fill/border and the title's strike-through are deliberately
      // separate conditions, not one shared ternary: folding isPast into the
      // cancelled branch would strike through a merely-finished meeting, and
      // strike-through means cancelled only in this UI.
      className={`group absolute rounded-md px-1.5 py-1 overflow-hidden border-l-2 text-[11px] leading-tight transition-colors ${
        event.is_cancelled || isPast
          ? "bg-zinc-100 dark:bg-surface-hover border-zinc-400 dark:border-control"
          : "bg-accent-ink/10 border-accent-ink hover:bg-accent-ink/[0.18]"
      }`}
      style={{ top, height, left: `${widthPct * column}%`, width: `calc(${widthPct}% - 4px)` }}
      title={title}
    >
      <div className="flex items-start gap-1">
        <span
          className={`font-medium truncate ${event.is_cancelled ? "line-through text-zinc-500 dark:text-ink-secondary" : ""}`}
        >
          <MeetingSubject event={event} />
        </span>
        {event.you_organize_it && !event.is_cancelled && (
          <CrownSimple size={10} className="text-accent-ink shrink-0 mt-0.5" aria-label="You organize this" />
        )}
        {hasConflict && (
          <Warning
            size={10}
            className="text-warn shrink-0 mt-0.5"
            aria-label={`Overlaps with ${event.conflicts_with.join(", ")}`}
          />
        )}
      </div>
      {height >= 34 && <span className="text-zinc-500 dark:text-ink-secondary font-mono">{formatTime(event.starts_at)}</span>}

      {canAct && (
        <div className="absolute top-0.5 right-1 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 transition-opacity">
          {confirming ? (
            <span className="flex items-center gap-1 bg-white dark:bg-surface-raised rounded px-1 shadow-sm">
              <span className="text-[10px] text-zinc-500 dark:text-ink-secondary">Cancel?</span>
              <button
                onClick={(clickEvent) => {
                  clickEvent.stopPropagation();
                  onCancel(event.event_id);
                  setConfirming(false);
                }}
                disabled={cancelling}
                className="text-[10px] text-rose-600 dark:text-rose-400 font-medium"
              >
                {cancelling ? "…" : "Yes"}
              </button>
              <button
                onClick={(clickEvent) => {
                  clickEvent.stopPropagation();
                  setConfirming(false);
                }}
                className="text-[10px] text-zinc-400 dark:text-ink-secondary"
              >
                No
              </button>
            </span>
          ) : (
            <span className="flex items-center gap-1.5 bg-white dark:bg-surface-raised rounded px-1 shadow-sm">
              <button
                onClick={(clickEvent) => {
                  clickEvent.stopPropagation();
                  onMove(event);
                }}
                className="text-[10px] text-accent-ink"
              >
                Move
              </button>
              <button
                onClick={(clickEvent) => {
                  clickEvent.stopPropagation();
                  setConfirming(true);
                }}
                className="text-[10px] text-zinc-400 dark:text-ink-secondary hover:text-rose-500"
              >
                Cancel
              </button>
            </span>
          )}
        </div>
      )}
    </div>
  );
}

function MeetingSubject({ event }: { event: CalendarEvent }) {
  return <>{event.handle && <span className="font-mono text-[10px]">{event.handle} </span>}{event.subject}</>;
}

function meetingLabel(event: CalendarEvent) {
  return [event.handle, event.subject, event.project_name].filter(Boolean).join(" · ");
}
