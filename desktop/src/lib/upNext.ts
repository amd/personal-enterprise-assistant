// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The two "what is next" facts the day revolves around -- the task the user
// starred and the next meeting on the clock -- as pure data, shared by the
// Next Up card (demo off) and the chat stream's components (#113, demo on).
//
// Pure, like `lib/stream.ts`: no React, no DOM, so choosing *which* event is
// next is tested once here rather than once per surface that draws it.

import { parseIso } from "./time";
import type { CalendarEvent, TaskRow } from "./types";

/**
 * A task as it read at one moment. A favourite-task notification is history:
 * it must still say what was starred after that task is completed or
 * dropped by a resync, so it carries its own copy of the words rather than a
 * key to look up later and find nothing behind.
 *
 * Only display fields. Nothing here is ever sent back to the server -- the
 * star itself still travels as `focus_task_key` alone (`useCurrentTask.ts`).
 */
export interface TaskSnapshot {
  task_key: string;
  title: string;
  intent: string;
  author: string;
  source: string;
}

export function snapshotTask(task: TaskRow): TaskSnapshot {
  return {
    task_key: task.task_key,
    title: task.title,
    intent: task.intent,
    author: task.context?.author ?? "",
    source: task.context?.source ?? "",
  };
}

/**
 * The first timed, uncancelled event that has not started yet.
 *
 * Compared as parsed instants, never as strings: Graph's stamps carry
 * sub-second digits only when they are nonzero, and `'.'` sorts before `'Z'`,
 * so a string compare misorders exactly the pairs a second apart.
 */
export function nextEvent(
  events: readonly CalendarEvent[],
  nowMs: number,
): CalendarEvent | null {
  let best: CalendarEvent | null = null;
  let bestMs = Number.POSITIVE_INFINITY;
  for (const event of events) {
    if (event.is_all_day || event.is_cancelled) continue;
    const ms = parseIso(event.starts_at).getTime();
    if (!Number.isFinite(ms) || ms < nowMs) continue;
    if (ms < bestMs) {
      best = event;
      bestMs = ms;
    }
  }
  return best;
}

/** Whole minutes from `nowMs` until the event starts, never negative. */
export function minutesUntil(event: CalendarEvent, nowMs: number): number {
  return Math.max(0, Math.round((parseIso(event.starts_at).getTime() - nowMs) / 60_000));
}

/** Below this, the meeting is close enough that the countdown stops being
 * information and starts being a warning. */
export const URGENT_MINUTES = 15;

/** "2:11h" with hours, "11m" without -- an hours field reading 0 is noise on
 * the only reading that matters, the one taken at a glance on the way out. */
export function countdown(minutesAway: number): string {
  const minutes = Math.max(0, minutesAway);
  const hours = Math.floor(minutes / 60);
  if (hours === 0) return `${minutes}m`;
  return `${hours}:${String(minutes % 60).padStart(2, "0")}h`;
}
