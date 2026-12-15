// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useRef, useState } from "react";
import { ArrowsClockwise } from "@phosphor-icons/react";
import { useTriggerSync } from "../hooks/useApi";
import { useProfileApplying } from "../hooks/useProfileApply";
import { useSyncState } from "./SyncListener";
import { ErrorBanner } from "./ui/ErrorBanner";

// The scheduled 7am run uses the standard window (24h, 72h on Mondays). A
// mid-day resync is a different question -- "what has landed since I last
// looked" -- so it asks for an explicit lookback rather than reusing that.
const WINDOWS = [
  { hours: 1, label: "Last hour" },
  { hours: 8, label: "Last 8 hours" },
  { hours: 24, label: "Last 24 hours" },
] as const;

/**
 * How long the optimistic flag may survive without the server ever confirming
 * a run.
 *
 * The case it uniquely covers is **`/status` itself failing**, and it is worth
 * being precise about that, because the obvious justification is wrong and
 * invites deleting this. "The POST was accepted but the run died before
 * acquiring the lock" does NOT need a ceiling: the poll keeps answering, and
 * an answer of `false` leaves `requested` to be cleared by the rules below.
 * The hole is when there are no answers at all. If the backend dies or the
 * route starts erroring after the POST landed, the query's data never
 * advances, no event fires, the poll never returns the confirming `true` that
 * rule 1 keys on, and nothing else can clear the flag -- the button stays
 * disabled until the window is reloaded. This timer is the only cover for
 * that, which is why it is not redundant with the poll.
 *
 * It MUST exceed `STATUS_REFETCH_MS`, and that is an inequality rather than a
 * chosen number: a ceiling shorter than the poll expires while the cache can
 * still be holding the pre-click `false`, re-enabling the button in the
 * middle of a run -- the exact bug this component is being fixed for. At 90s
 * a poll issued after the lock was taken is guaranteed to have landed first,
 * with 30s of margin. A test asserts the comparison, so changing either
 * number re-checks it.
 */
export const CEILING_MS = 90_000;

/**
 * Pull everything again now, without waiting for the morning run.
 *
 * Two sources feed "busy", and the split exists because neither covers the
 * whole interval alone:
 *
 * - `useSyncState().running` is the backend's single-flight lock, polled. It
 *   is the authority, and the only one that survives a reload or a dropped
 *   event stream.
 * - `requested` covers the gap *before* that lock exists. `POST /sync`
 *   answers `{started: true}` immediately -- the background task has not run,
 *   let alone acquired -- and the run then spends a Lemonade probe and a
 *   router build before it does. Without a local flag the button renders idle
 *   for that whole stretch, which is what made a click look like it did
 *   nothing.
 *
 * `requested` is sticky on purpose and must never be derived from
 * `trigger.isPending`: the mutation settles in milliseconds, long before any
 * other source is true.
 */
export function ResyncButton() {
  const trigger = useTriggerSync();
  const { running: confirmed, skipped } = useSyncState();
  /**
   * The hero's routing profile is still moving jobs between endpoints.
   *
   * A third busy source, kept separate from the two above rather than folded
   * into `running`, because it is a different claim: no sync is in flight,
   * the *routing table* is. Starting a run here would fetch with some tags
   * already on the new endpoint and the rest still on the old one -- and
   * `applyProfile` issues one `PUT` per tag sequentially, each of which may
   * have to load a model, so that window is seconds long rather than
   * instantaneous. The label below says so in its own words for the same
   * reason: "Syncing..." would be a lie here.
   */
  const switching = useProfileApplying();
  const hintId = useId();
  const [open, setOpen] = useState(false);
  const [requested, setRequested] = useState(false);
  const [error, setError] = useState<unknown | null>(null);
  // One timer, re-armed rather than stacked. A `setTimeout` per click lets an
  // older timer clear a newer flag -- click at t=0 and again at t=25, and the
  // first fires at t=90 against a 65-second-old request -- and fires after
  // unmount besides.
  const ceiling = useRef<ReturnType<typeof setTimeout> | null>(null);

  function disarm(): void {
    if (ceiling.current !== null) {
      clearTimeout(ceiling.current);
      ceiling.current = null;
    }
  }

  // Rule 1: the poll has taken over, so the optimistic flag has done its job.
  // Deliberately keyed on a *positive* confirmation and never on an SSE
  // event. Clearing on `sync.finished` looks equivalent and is not: run A
  // ends while the run this click asked for is still queued, A's event clears
  // the flag, and the button reads "Resync" for the whole of B's start-up --
  // which is this bug, reintroduced by its own fix.
  useEffect(() => {
    if (confirmed) {
      disarm();
      setRequested(false);
    }
  }, [confirmed]);

  useEffect(() => disarm, []);

  function start(hours: number): void {
    setOpen(false);
    setRequested(true);
    setError(null);
    disarm();
    ceiling.current = setTimeout(() => setRequested(false), CEILING_MS);
    trigger.mutate(hours, {
      // Rule 2: the request never landed, so no run will ever confirm it.
      onError: (failure) => {
        disarm();
        setRequested(false);
        setError(failure);
      },
    });
  }

  const running = confirmed || requested;
  const busy = running || switching;
  // `running` first: a sync already in flight is the more specific state, and
  // a profile apply cannot start one.
  const hint = running
    ? skipped
      ? "Already synchronizing"
      : "Synchronizing"
    : switching
      ? "Switching profile"
      : "Ready to sync";

  return (
    // The tooltip is on the WRAPPER, not the button, and that is the whole
    // reason this div carries a `title` at all: a disabled control fires no
    // pointer events in Chromium, so a `title` on the button itself is
    // unreadable in exactly the two states worth explaining.
    <div className="relative" title={hint}>
      <button
        onClick={() => {
          setError(null);
          setOpen((v) => !v);
        }}
        disabled={busy}
        // Every state is announced here rather than in the label, because the
        // label never changes (see below) and a disabled button with no
        // explanation says nothing to a screen reader. `title` on the wrapper
        // covers the pointer; this covers the accessibility tree. Pointed at
        // an `sr-only` span rather than set as `aria-label`, which would
        // REPLACE the accessible name -- the name must stay "Sync" in every
        // state, which is the point of this whole revision.
        aria-describedby={hintId}
        className="flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-md border border-zinc-300 dark:border-control hover:bg-zinc-100 dark:hover:bg-surface-hover disabled:opacity-60 transition-colors"
      >
        {/* Spinning is the ONE thing that moves, and only for a real sync --
            not for a profile apply, which has its own spinner on the segment
            the user clicked (`hero/WorkerEndpoints.tsx`). */}
        <ArrowsClockwise size={13} className={running ? "animate-spin" : ""} />
        {/* **The label is a constant on purpose.** It read "Syncing..." /
            "Already running" / "Switching profile...", and each of those
            re-flowed the header beside it and made the control look like a
            different button in each state. State belongs in the tooltip and
            in the enabled/disabled appearance; the word does not change. */}
        Sync
      </button>
      <span id={hintId} className="sr-only">
        {hint}
      </span>
      {error !== null && (
        <div
          role="alert"
          className="absolute right-0 top-full z-30 mt-2 w-80 rounded-md border border-zinc-200 bg-white p-2 shadow-lg dark:border-separator dark:bg-surface-raised"
        >
          <ErrorBanner error={error} />
        </div>
      )}

      {/* Also closed by a profile apply that begins while the menu is open --
          otherwise the lookback entries stay clickable behind a disabled
          trigger, which is the whole hole being fixed. */}
      {open && !busy && (
        <>
          {/* Click-away, so the menu does not need a document listener. */}
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-1 z-20 rounded-md border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-lg py-1 min-w-[140px]">
            {WINDOWS.map(({ hours, label }) => (
              <button
                key={hours}
                onClick={() => start(hours)}
                className="block w-full text-left text-xs px-3 py-1.5 hover:bg-zinc-100 dark:hover:bg-surface-hover"
              >
                {label}
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
