// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ChatCircleDots, CircleNotch, Star, type Icon } from "@phosphor-icons/react";
import { isTailEntry, type StreamEntry } from "../../lib/stream";
import { EmptyState } from "../ui/EmptyState";
import { ErrorBanner } from "../ui/ErrorBanner";
import { SkeletonLines } from "../ui/Skeleton";
import { ChatExchangeEntry } from "./ChatExchangeEntry";
import { PendingProposals } from "./PendingProposals";
import { StreamItem } from "./StreamItem";
import { SyncEntry } from "./SyncEntry";
import { NextEventCard, TaskDetailsCard, TaskSelectedEntry } from "./UpNextCards";
import { IndexEntry } from "./IndexEntry";

interface Props {
  /** Already ordered by `buildStream`. This component does not sort. */
  entries: StreamEntry[];
  /** Undefined in views without a task card; null when the last task closes. */
  activeTaskKey?: string | null;
  isLoading?: boolean;
  isError?: boolean;
  error?: unknown;
  /** A turn is in flight; the typing dots follow the optimistic message. */
  sending?: boolean;
  /** Bumped by the composer on every send. A send is an explicit "I am at the
   * live end", so it scrolls to the bottom even if the reader had scrolled up. */
  sendTick?: number;
  /** Shown under the empty state only -- the parent decides what, so this
   * component stays presentation-only. Today: "Start first sync". */
  emptyAction?: ReactNode;
}

/**
 * The chat column's one scrollable surface: the conversation and what the
 * agent did between its questions, oldest at the top.
 *
 * Presentation only -- it takes entries and does not fetch. That is what lets
 * the empty, loading and error states be tested without a query client, and it
 * is why the band's three fetching tests restate here as three prop cases.
 *
 * It knows nothing about chat or sync beyond which renderer to pick, so a new
 * block kind (#113) is a case in the switch below plus an adapter upstream.
 */
export function Stream({
  entries,
  activeTaskKey,
  isLoading = false,
  isError = false,
  error,
  sending = false,
  sendTick = 0,
  emptyAction,
}: Props) {
  const box = useRef<HTMLDivElement>(null);
  const previousTask = useRef({ key: activeTaskKey, hasTask: activeTaskKey != null });
  const [changingTask, setChangingTask] = useState(false);
  useLayoutEffect(() => {
    const previous = previousTask.current;
    previousTask.current = {
      key: activeTaskKey,
      hasTask: activeTaskKey !== undefined && (previous.hasTask || activeTaskKey !== null),
    };
    // Initial hydration can change null to a key. Only a task already shown
    // can be replaced, and background updates to the same task stay silent.
    if (!previous.hasTask || activeTaskKey === undefined || previous.key === activeTaskKey) {
      setChangingTask(false);
      return;
    }
    setChangingTask(true);
    const timer = window.setTimeout(() => setChangingTask(false), 250);
    return () => window.clearTimeout(timer);
  }, [activeTaskKey]);
  // Maintained by the scroll handler rather than measured at commit time.
  // There is no `getSnapshotBeforeUpdate` in a function component, and by
  // `useLayoutEffect` the new content is already laid out -- so `scrollHeight`
  // has grown and the gap reads as past threshold for exactly the large
  // entries where it matters most.
  const atBottom = useRef(true);
  // Where the state blocks begin; `buildStream` puts them all last.
  const firstTail = entries.findIndex(isTailEntry);
  const tailStart = firstTail === -1 ? entries.length : firstTail;

  const onScroll = useCallback(() => {
    const el = box.current;
    if (!el) return;
    atBottom.current =
      el.scrollHeight - el.scrollTop - el.clientHeight <= BOTTOM_SLACK;
  }, []);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    // Only when the reader was already at the live end. With sync runs in the
    // same list, scrolling unconditionally yanks someone out of history every
    // time a background sync finishes -- which is the regression this change
    // would otherwise introduce, not one it inherits.
    if (!atBottom.current) return;
    el.scrollTo?.({
      top: el.scrollHeight,
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
  }, [entries, sending, changingTask]);

  useLayoutEffect(() => {
    if (sendTick === 0) return;
    const el = box.current;
    if (!el) return;
    atBottom.current = true;
    el.scrollTo?.({
      top: el.scrollHeight,
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
  }, [sendTick]);

  return (
    <div
      ref={box}
      onScroll={onScroll}
      data-pane="stream"
      className="flex-1 min-h-0 overflow-y-auto"
    >
      {isError ? (
        // Never stale entries beside an error -- the same rule the band and
        // `ActivityLogCard` hold: a list that is wrong is worse than no list.
        <div className="px-6 py-3">
          <ErrorBanner error={error} />
        </div>
      ) : !changingTask && isLoading && entries.length === 0 ? (
        <div className="px-6 py-3">
          <SkeletonLines />
        </div>
      ) : !changingTask && entries.length === 0 && !sending ? (
        // The copy this replaces -- "No syncs yet. What the agent does on each
        // sync will appear here." -- was true of a pane that held only syncs.
        // This one holds the conversation too, so an empty one is empty of
        // both and has to say so.
        <EmptyState
          icon={ChatCircleDots}
          title="Nothing here yet"
          detail="Your chat and what the agent does on each sync both appear here, oldest first."
          action={emptyAction}
        />
      ) : (
        <ol className="py-2">
          {changingTask && (
            <li className="px-6 py-2">
              <div role="status" className="flex min-h-20 items-center justify-center text-zinc-600 dark:text-ink-secondary">
                <CircleNotch size={24} aria-hidden="true" className="motion-safe:animate-spin" />
                <span className="sr-only">Changing active task</span>
              </div>
            </li>
          )}
          {entries.map((entry, index) => changingTask && entry.kind === "task-details" ? null : (
            <Fragment key={entry.id}>
              {sending && index === tailStart && <TypingDots />}
              <StreamItem
                kind={entry.kind}
                at={entry.at}
                icon={ENTRY_ICON[entry.kind]}
                timeRow={!SELF_LABELLED.has(entry.kind)}
              >
                <EntryBody entry={entry} />
              </StreamItem>
            </Fragment>
          ))}
          {sending && tailStart === entries.length && <TypingDots />}
        </ol>
      )}
    </div>
  );
}

/**
 * The reply is coming. Drawn *before* the tail blocks rather than after
 * them, so the dots sit under the message they answer instead of under the
 * next-event card.
 */
function TypingDots() {
  return (
    <li className="px-6 py-2">
      <div className="flex items-center gap-1.5 text-xs text-zinc-400 dark:text-ink-secondary pl-1">
        <span className="w-1 h-1 rounded-full bg-zinc-400 dark:bg-mark animate-bounce [animation-delay:-0.3s]" />
        <span className="w-1 h-1 rounded-full bg-zinc-400 dark:bg-mark animate-bounce [animation-delay:-0.15s]" />
        <span className="w-1 h-1 rounded-full bg-zinc-400 dark:bg-mark animate-bounce" />
      </div>
    </li>
  );
}

/** Within 48px of the end still counts as "at the end". */
const BOTTOM_SLACK = 48;

/** State cards that carry their own label and never a time or an icon, so
 * the shared time row above them would be blank space. `pending` is not one:
 * its heading is inside the body, but it keeps the row's rhythm. */
const SELF_LABELLED: ReadonlySet<StreamEntry["kind"]> = new Set(["task-details", "next-event"]);

function prefersReducedMotion(): boolean {
  return (
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false
  );
}

/**
 * The leading glyph each kind of entry carries, or `null` for the kinds that
 * deliberately carry none. One table, keyed by the union's discriminant.
 *
 * **`satisfies Record<StreamEntry["kind"], Icon | null>` is the deliverable,
 * not decoration.** Adding a kind to `lib/stream.ts` is a *compile error here*
 * naming the kind nobody gave an icon to -- so #113's new kinds cannot ship
 * having silently inherited an iconless row that looks like a chat message.
 * A lookup with a fallback (`ENTRY_ICON[kind] ?? null`) or a ternary would
 * typecheck against a wider union and only the pixels would be wrong; this is
 * the same reason `SyncEntry.tsx`'s `PLACEMENT_MARKER` is a table rather than
 * a boolean fork.
 *
 * It lives beside `EntryBody` on purpose: a new kind stays "one adapter
 * upstream plus one case here", which is what this file's docstring promises,
 * rather than one case here and one edit in a component three files away.
 *
 * **Most kinds are `null`, and the slot is still load-bearing.** The table's
 * job is to force the *decision*, and "no icon" is a decision this file
 * records for every kind but one. `task-selected` -- #113's favourite-task
 * notification -- is the slot's first real consumer: it is a thing the system
 * did on the user's behalf, and the glyph is what separates it from a chat
 * message. (#113's wording, "like the activity entries in #112", is stale:
 * activity entries carry none, for the reason given beside `activity`.)
 */
export const ENTRY_ICON = {
  // The title already identifies this as background indexing activity.
  index: null,
  // **None, and this one was tried the other way first.** An activity entry
  // briefly carried `ArrowsClockwise` here, on the reasoning that a glyph is
  // what separates "the system did something" from "you said something". In
  // use that was redundant: the entry's own title already reads *Sync*, so the
  // glyph restated the title one slot to its left, and it made the time row of
  // an activity entry sit differently from every other kind's for no
  // information gained. The rule it leaves behind is the useful part -- a kind
  // earns an icon only when nothing else in the entry already says what it is.
  activity: null,
  // **Deliberately none.** A question the user typed is not the system
  // notifying them of anything. Giving `chat` an icon destroys the exact
  // distinction #113 relies on -- "so the user can tell the system did
  // something for them and this is a notification, not a chat message" -- and
  // it destroys it for every future kind at once, not just this one.
  chat: null,
  // Also none, and for a reason that outlives the current markup: the pending
  // block already announces itself in words ("Still awaiting you") and draws
  // its own `ApprovalCard`s, so a glyph in the time row would be a third
  // statement of the same fact. An approval glyph would be defensible if that
  // heading ever went away; today it would just be noise.
  pending: null,
  // The one kind with a glyph. A star the system recorded for the user, so
  // the star it was set with: the headline under it is the task's own title,
  // which says *what* but not that anything happened.
  "task-selected": Star,
  // None: each card opens with its own label ("Active task", "Next event"),
  // so a glyph would restate it -- the rule `activity` left behind. They are
  // where the day stands, not something that just happened.
  "task-details": null,
  "next-event": null,
} satisfies Record<StreamEntry["kind"], Icon | null>;

function EntryBody({ entry }: { entry: StreamEntry }) {
  switch (entry.kind) {
    case "index":
      return <IndexEntry progress={entry.progress} />;
    case "chat":
      return <ChatExchangeEntry exchange={entry.exchange} />;
    case "activity":
      return <SyncEntry group={entry.group} pending={entry.pending} />;
    case "pending":
      return <PendingProposals proposals={entry.proposals} />;
    case "task-selected":
      return <TaskSelectedEntry task={entry.task} />;
    case "task-details":
      return <TaskDetailsCard task={entry.task} />;
    case "next-event":
      return <NextEventCard event={entry.event} />;
  }
}
