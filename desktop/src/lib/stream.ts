// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The chat column's one scrollable stream: what was asked, what was answered,
// and what the agent did between those questions, in the order it happened.
//
// Pure. No React, no DOM -- the same split `lib/activity.ts` and
// `lib/syncActivity.ts` already use, and the reason retrieval has one
// implementation: a model that can only be exercised by rendering it is a
// model whose ordering rules get re-litigated in every test that touches the
// pane.
//
// The shape that matters is `buildStream(entries)` taking ONE array. Entries
// are produced by per-source adapters below; the sorter knows nothing about
// where any of them came from. #113 adds more kinds into this same stream, and
// that is what makes it an adapter plus a renderer rather than a rewrite.

import {
  liveSyncGroup,
  summarizeSyncs,
  type SyncActivity,
  type SyncGroup,
} from "./syncActivity";
import { parseIso } from "./time";
import type { SetupProgress } from "./setupProgress";
import type {
  Activity,
  CalendarEvent,
  ChatMessage,
  ChatProposal,
  ChatSession,
  TaskRow,
} from "./types";
import type { TaskSnapshot } from "./upNext";

/**
 * One prompt and **everything** the agent said in reply to it -- every
 * assistant message until the next user message, not a pair.
 *
 * `to_turns` emits one bubble per `AIMessage` that has text, so a reply that
 * narrates before a tool call ("Let me check." / `list_tasks` / "You have
 * three.") is two assistant bubbles for one question, and a turn that failed
 * is none. Pairing by position gets all of that wrong, and gets it wrong
 * *silently* -- it shifts attribution rather than erroring.
 *
 * An exchange is **one** entry, which is what makes a chat unit atomic: there
 * is no code path through which an activity entry could land between a prompt
 * and its replies, because there is nothing to insert into. The issue says
 * "there does not need to be any special logic"; this is the shape that makes
 * that true, rather than a rule someone could later delete.
 */
export interface Exchange {
  /** Normally the user's message. An assistant message that arrives with no
   * open exchange -- a transcript that somehow begins mid-reply -- becomes its
   * own exchange rather than being folded into the next question's replies,
   * where it would read as an answer to something it never saw. Renderers
   * branch on `role`, so it still draws as an assistant bubble. */
  prompt: ChatMessage;
  replies: ChatMessage[];
}

/**
 * One block in the stream.
 *
 * `at` is the ISO string the time formatters take (`lib/time.ts` takes
 * `string`, never `Date`); `atMs` is the same moment parsed **once**, in the
 * adapter, because ordering must never touch the raw string. Sub-second digits
 * appear only when they are nonzero, so a single response holds both
 * `…T14:00:03Z` and `…T14:00:03.512431Z` -- and `'.'` (0x2E) sorts before
 * `'Z'` (0x5A), so a string comparison is backwards for exactly the pairs that
 * matter. Carrying `atMs` makes that unrepresentable rather than merely
 * avoided.
 */
export type StreamEntry =
  | {
      kind: "index";
      id: string;
      at: string;
      atMs: number;
      progress: SetupProgress;
    }
  | {
      kind: "chat";
      id: string;
      at: string | null;
      atMs: number | null;
      exchange: Exchange;
    }
  | {
      kind: "activity";
      id: string;
      at: string;
      atMs: number;
      group: SyncGroup;
      /** A run still under way. Drives the working dots; see
       * `liveActivityFrom` for why a live run needs its own flag. */
      pending?: boolean;
    }
  | {
      kind: "pending";
      id: string;
      at: null;
      atMs: null;
      proposals: ChatProposal[];
    }
  | {
      /** The user starred a task (#113). A notification, not a message: it
       * is something the system did on the user's behalf, at a moment, and
       * it sorts by that moment like any other event. */
      kind: "task-selected";
      id: string;
      at: string;
      atMs: number;
      task: TaskSnapshot;
    }
  | {
      /** Everything known about the task this chat is about: what it is,
       * its project, why it ranks where it does, its evidence. The chat's
       * first block, so it is on screen the moment the task is opened from
       * the nav. State, not an event: see `buildStream`. */
      kind: "task-details";
      id: string;
      at: null;
      atMs: null;
      task: TaskRow;
    }
  | {
      /** The next meeting on the clock (#113). State, not an event. */
      kind: "next-event";
      id: string;
      at: null;
      atMs: null;
      event: CalendarEvent;
    };

// The arms, named. An adapter returns the one kind it actually produces
// rather than the whole union: a caller that has just built chat entries
// should not have to re-narrow them to read an exchange, and `Stream`'s
// renderer is the only place a genuine `StreamEntry` needs discriminating.
export type ChatStreamEntry = Extract<StreamEntry, { kind: "chat" }>;
export type ActivityStreamEntry = Extract<StreamEntry, { kind: "activity" }>;
export type PendingStreamEntry = Extract<StreamEntry, { kind: "pending" }>;
export type TaskSelectedStreamEntry = Extract<StreamEntry, { kind: "task-selected" }>;
export type TaskDetailsStreamEntry = Extract<StreamEntry, { kind: "task-details" }>;
export type NextEventStreamEntry = Extract<StreamEntry, { kind: "next-event" }>;

/**
 * The kinds that describe *now* rather than a moment: they sort after every
 * timed entry, in this order, and have no time of their own to print.
 *
 * The next event is where the day stands, so it sits at the live end of the
 * stream, directly above the composer. Pending approvals stay last: they are
 * the one tail block that asks the user to act, and the composer is where
 * they would act on a follow-up. (The task's own details are state too, but
 * they lead the stream instead -- they are what the conversation is about.)
 *
 * Ordered in one table rather than by scattered `Infinity` checks, so adding
 * a state kind is choosing its place here.
 */
export const TAIL_KINDS = ["next-event", "pending"] as const;
type TailKind = (typeof TAIL_KINDS)[number];

export function isTailEntry(
  entry: StreamEntry,
): entry is Extract<StreamEntry, { kind: TailKind }> {
  return (TAIL_KINDS as readonly string[]).includes(entry.kind);
}

/** How many finished runs the stream renders. The full record is Sync History.
 *
 * Measured, not guessed: a 50-activity response is 47 distinct runs carrying
 * 358 stage rows, because each run arrives with its whole stage list attached.
 * The band this replaces rendered exactly one run, so an uncapped stream is a
 * ~358-subtree render on every tick of a live sync. */
export const RENDERED_RUN_CAP = 10;

// Equal moments put the activity first: a sync that finished at the same
// second as a question was already running when it was asked.
// Tail kinds rank after everything timed, in `TAIL_KINDS` order. The task's
// details lead everything, including an unstamped first exchange that also
// sorts to the front.
function rankOf(entry: StreamEntry): number {
  if (entry.kind === "task-details") return -1;
  if (isTailEntry(entry)) return 2 + TAIL_KINDS.indexOf(entry.kind);
  return entry.kind === "activity" ? 0 : 1;
}

/**
 * Order entries oldest-first. The only ordering rule in the app.
 *
 * `GET /activity` answers newest-first; that is reversed here, once, rather
 * than at each call site.
 *
 * A `chat` entry with no `atMs` keeps its place rather than collapsing to an
 * end: it inherits the key of the nearest **preceding** entry in input order,
 * so an unstamped turn sits where the transcript put it. A leading run with
 * nothing before it sorts first, which is right -- it is the oldest thing in
 * the conversation we have any knowledge of. `exchangesFrom` seeds that run
 * from the session's `created_at`, so in practice a whole thread of unstamped
 * turns is positioned by when the conversation began.
 */
export function buildStream(entries: StreamEntry[]): StreamEntry[] {
  let carried = Number.NEGATIVE_INFINITY;
  const keyed = entries.map((entry, index) => {
    // Tail kinds are not events with a time -- a proposal records the thread
    // it came from and not the message, and "the current task" is a state --
    // so they sort last rather than being given a guessed position. See
    // `TAIL_KINDS` and `pendingFrom`.
    if (isTailEntry(entry)) {
      return { entry, index, key: Number.POSITIVE_INFINITY };
    }
    if (entry.kind === "task-details") {
      return { entry, index, key: Number.NEGATIVE_INFINITY };
    }
    if (entry.atMs !== null && entry.atMs !== undefined) carried = entry.atMs;
    return { entry, index, key: entry.atMs ?? carried };
  });

  // Compared, never subtracted: `Infinity - Infinity` is NaN, and two pending
  // entries would then sort by an undefined comparison.
  keyed.sort((a, b) => {
    if (a.key !== b.key) return a.key < b.key ? -1 : 1;
    const rank = rankOf(a.entry) - rankOf(b.entry);
    // Input order breaks a remaining tie explicitly rather than leaning on the
    // engine's sort being stable.
    return rank !== 0 ? rank : a.index - b.index;
  });
  return keyed.map((k) => k.entry);
}

function stampOf(exchange: Exchange): string | null {
  for (const message of [exchange.prompt, ...exchange.replies]) {
    if (message.at) return message.at;
  }
  return null;
}

/**
 * The thread's messages, grouped into exchanges and placed in time.
 *
 * `session` is the fallback anchor, and it is the common case rather than an
 * edge: on the real database most threads predate per-message stamps entirely,
 * so every turn in them reports `at: null`. Those entries still need a
 * *position* -- otherwise opening an old chat puts it at one end of the
 * stream, with every sync on the wrong side of it.
 *
 * What is inherited is the sort key only. `at` stays `null`, so the entry
 * renders no time at all. Ordering is recoverable from the session row; a
 * per-turn time is not, and the two are deliberately not traded for each
 * other -- a time borrowed from the conversation's start would look exact and
 * be wrong by hours.
 */
export function exchangesFrom(
  messages: ChatMessage[],
  session?: ChatSession | null,
): ChatStreamEntry[] {
  const exchanges: Exchange[] = [];
  for (const message of messages) {
    const open = exchanges[exchanges.length - 1];
    if (message.role === "user" || open === undefined) {
      exchanges.push({ prompt: message, replies: [] });
      continue;
    }
    open.replies.push(message);
  }

  let carried: number | null = session?.created_at
    ? parseIso(session.created_at).getTime()
    : null;
  return exchanges.map((exchange) => {
    const at = stampOf(exchange);
    if (at !== null) carried = parseIso(at).getTime();
    return {
      kind: "chat" as const,
      id: `chat:${exchange.prompt.id}`,
      at,
      atMs: carried,
      exchange,
    };
  });
}

function groupEntry(group: SyncGroup): ActivityStreamEntry {
  return {
    kind: "activity",
    id: group.id,
    at: group.startedAt,
    atMs: parseIso(group.startedAt).getTime(),
    group,
  };
}

/**
 * Finished sync runs, clamped to the conversation and capped.
 *
 * `since` is the thread's earliest known moment. Without it, `/activity`'s 50
 * runs span every thread and every day, so opening a chat from this morning
 * puts a wall of unrelated sync blocks above its first message -- which is not
 * "activity between chats", it is activity instead of them.
 *
 * Clamp first, then cap, and pass the cap **explicitly**: `summarizeSyncs`
 * defaults to 5, which is not this pane's number, and a bare call would
 * silently take it.
 */
export function activitiesFrom(
  activities: Activity[],
  opts: { since?: string | null; limit?: number } = {},
): ActivityStreamEntry[] {
  const { since = null, limit = RENDERED_RUN_CAP } = opts;
  const sinceMs = since ? parseIso(since).getTime() : null;
  const kept =
    sinceMs === null
      ? activities
      : activities.filter((a) => parseIso(a.started_at).getTime() >= sinceMs);
  return summarizeSyncs(kept, limit).map(groupEntry);
}

/**
 * The run happening right now, which `summarizeSyncs` alone would discard.
 *
 * `summarizeSyncs` drops any group whose steps come to nothing
 * (`syncActivity.ts`: `if (steps.length === 0) continue;`), and a sync that
 * has just started has exactly that. Treating the live run as an ordinary
 * entry therefore shows **nothing at all** for the first seconds of every
 * sync. `liveSyncGroup` builds the group unconditionally instead -- and its
 * sections come from the live feed too, so "Getting ready" (the model server,
 * the planned models) is on screen before the first stage has even started.
 */
export function liveActivityFrom(
  live: SyncActivity | null,
): ActivityStreamEntry | null {
  if (!live) return null;
  return {
    kind: "activity",
    // A live run is constructed with an empty id until it has one.
    id: live.id || `live:${live.started_at}`,
    at: live.started_at,
    atMs: parseIso(live.started_at).getTime(),
    group: liveSyncGroup(live),
    pending: true,
  };
}

/**
 * Approvals left over from an earlier turn of a reopened chat.
 *
 * Its own kind, and always last. A proposal records which thread it came from
 * and not which message, so there is no bubble it can honestly be attached to
 * -- and attaching it to a guessed one would be an invented attribution on the
 * calendar-approval path, which is a security boundary rather than a
 * presentation detail.
 */
export function pendingFrom(proposals: ChatProposal[]): PendingStreamEntry | null {
  if (proposals.length === 0) return null;
  return { kind: "pending", id: "pending", at: null, atMs: null, proposals };
}

/** How many favourite-task notifications the stream renders. */
export const RENDERED_SELECTION_CAP = 10;

/**
 * Favourite-task notifications, clamped to the conversation and capped --
 * the same two rules, in the same order, as `activitiesFrom`, and for the
 * same reason: the log is global across threads and days, and an old chat
 * opened today must not start under a pile of stars from last week.
 *
 * Input is oldest-first (the order the log is written); the cap keeps the
 * newest.
 */
export function taskSelectionsFrom(
  selections: readonly { id: string; at: string; task: TaskSnapshot }[],
  opts: { since?: string | null; limit?: number } = {},
): TaskSelectedStreamEntry[] {
  const { since = null, limit = RENDERED_SELECTION_CAP } = opts;
  const sinceMs = since ? parseIso(since).getTime() : null;
  const entries: TaskSelectedStreamEntry[] = [];
  for (const selection of selections) {
    const atMs = parseIso(selection.at).getTime();
    if (!Number.isFinite(atMs)) continue;
    if (sinceMs !== null && atMs < sinceMs) continue;
    entries.push({
      kind: "task-selected",
      id: `task-selected:${selection.id}`,
      at: selection.at,
      atMs,
      task: selection.task,
    });
  }
  return limit > 0 ? entries.slice(-limit) : [];
}

export function taskDetailsFrom(task: TaskRow | null): TaskDetailsStreamEntry | null {
  if (!task) return null;
  // Keyed on the task, so opening another one swaps the block rather than
  // morphing one in place under a reader's eye.
  return { kind: "task-details", id: `task-details:${task.task_key}`, at: null, atMs: null, task };
}

export function nextEventFrom(
  event: CalendarEvent | null,
): NextEventStreamEntry | null {
  if (!event) return null;
  return { kind: "next-event", id: `next-event:${event.event_id}`, at: null, atMs: null, event };
}
