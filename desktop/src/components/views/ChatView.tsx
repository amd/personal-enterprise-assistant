// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from "react";
import { ChatPanel } from "../ChatPanel";
import { ResyncButton } from "../ResyncButton";
import { StartFirstSync } from "../StartFirstSync";
import { Stream } from "../stream/Stream";
import { SyncStatusLine } from "../SyncStatusLine";
import { WorkerEndpoints } from "../hero/WorkerEndpoints";
import { useDemoMode } from "../../hooks/useDemoMode";
import { useStream } from "../../hooks/useStream";
import type { ChatMessage, TaskRow } from "../../lib/types";

interface Props {
  threadId: string | null;
  onThreadStarted: (threadId: string) => void;
  /** When the open draft began, or null when this is not a draft. A draft's
   * stream starts there (#20): it is a new conversation, not a window onto
   * everything that happened before it. */
  draftSince?: string | null;
  prefill: string;
  onPrefillConsumed: () => void;
  /** The starred task, resolved by `App` and forwarded to the chat panel so a
   * turn can say "this one". Passed through rather than resolved here: the
   * control that sets it lives in the side pane, a sibling subtree. */
  focusTaskKey: string | null;
  /** Clear the one-turn task override after the request leaves the client. */
  onFocusSent?: () => void;
  /** The active task -- the one open in the nav. The stream's first block
   * shows its details when this chat is a draft for it. */
  currentTaskKey: string | null;
  /** The selected row when an age filter surfaced it beyond the normal task
   * list result limit. */
  currentTask?: TaskRow | null;
}

const TODAY_FMT = new Intl.DateTimeFormat(undefined, {
  weekday: "long",
  day: "numeric",
  month: "long",
});

/**
 * The main pane: the day's header, the demo-only hero panel, one stream, and
 * the composer.
 *
 * Only the stream scrolls. `#112`
 * merged what used to be two stacked panes -- a fixed-height agent-activity
 * band and the chat transcript below it -- because they answered the same
 * question and the split was what made "a sync happened between these two
 * questions" unsayable.
 *
 * **The layout invariant that replaced the band's `h-56`.** The stream is the
 * only `flex-1 min-h-0` child and every sibling is `shrink-0`, so no amount of
 * content can displace one. That is the same guarantee the fixed height
 * bought, expressed structurally instead of as a magic number -- and `min-h-0`
 * is the load-bearing half: without it `min-height: auto` lets content grow
 * the box, which is exactly the failure #112's constraint names. jsdom
 * performs no layout, so `tests/test_design_tokens.py` reads this from the
 * source; a vitest height assertion would be `0 === 0`.
 *
 * Scope: this covers the chat column, and since #121 the column holds a hero
 * panel of its own (`WorkerEndpoints`, demo-only). #112's constraint -- "the
 * activity stream must not push the hero panel off screen" -- is therefore
 * answered *here* now rather than deferred to `App.tsx`: the panel's wrapper
 * is `shrink-0` like every other sibling, so the stream's `flex-1` can only
 * take the room nobody else claimed.
 *
 * **`live` / `sending` / `error` live here, not in `ChatPanel`.** The stream
 * has to render the just-sent message before the server answers, and the
 * composer has to render the error -- one owner, two readers.
 */
export function ChatView({
  threadId,
  onThreadStarted,
  draftSince = null,
  prefill,
  onPrefillConsumed,
  focusTaskKey,
  onFocusSent,
  currentTaskKey,
  currentTask = null,
}: Props) {
  // Read here rather than threaded down from `App`: it is a shared store, so a
  // second reader costs nothing and keeps the flag out of four prop signatures.
  const demo = useDemoMode();
  const [live, setLive] = useState<ChatMessage[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Bumped per send. A send is an explicit "I am at the live end", so it
  // scrolls even if the reader had gone back through history.
  const [sendTick, setSendTick] = useState(0);

  const { entries, isLoading, isError, error: streamError } = useStream(
    threadId,
    live,
    // Demo mode leaves the task's details card out: the hero panel and the
    // side pane's task list are what a demo shows.
    { currentTaskKey, currentTask, demo: demo.enabled, draftSince },
  );
  // Switching conversations drops the live tail: it belongs to the chat that
  // produced it, and carrying it over would show one chat's reply inside
  // another's transcript.
  //
  // Keyed on which thread the tail belongs to rather than on `threadId`
  // changing, because it changes for two different reasons. The user picking
  // another chat must clear it; `send()` claiming a thread for the message it
  // is *currently* sending must not -- that path reports the claim through
  // `onThreadClaimed` first, and without the guard the optimistic user bubble
  // is wiped the instant the new conversation is created.
  const liveThread = useRef<string>(threadId ?? `draft:${currentTaskKey ?? ""}`);
  // Which conversation the tail belongs to: the thread, or for a draft the
  // task it is a draft *for*. Two drafts both have `threadId === null`, so
  // keying on the thread alone let one draft's question, error and pending
  // send carry over into the next draft -- and a send still in flight then
  // claimed its chat as if the user had never left.
  const tailKey = threadId ?? `draft:${currentTaskKey ?? ""}`;
  // Bumped every time the tail is reset. A send captures it, and a turn may
  // write to the tail only while it is unchanged -- *not* merely while the
  // same thread is open. Leaving a chat mid-turn and coming back reopens the
  // same thread id over a tail that has already lost the question; writing
  // the answer under it there showed a reply to nothing, which then vanished
  // on the next switch because the transcript was never refetched.
  const tailEpoch = useRef(0);
  useEffect(() => {
    if (liveThread.current === tailKey) return;
    liveThread.current = tailKey;
    tailEpoch.current += 1;
    setLive([]);
    setError(null);
    // A turn still running belongs to the chat that asked it; its typing
    // dots must not follow the user into this one. Returning to that chat
    // shows them again through `inFlight` below.
    setSending(false);
  }, [tailKey]);

  const onThreadClaimed = useCallback((claimed: string) => {
    liveThread.current = claimed;
  }, []);
  const claimTail = useCallback(() => tailEpoch.current, []);
  const ownsTail = useCallback((epoch: number) => tailEpoch.current === epoch, []);
  // Turns still running, counted per thread. The server writes a turn's
  // messages when it finishes, so a chat the user left mid-turn and came back
  // to reads as empty until then -- and "empty" is what lets a star re-point
  // a chat. A count rather than a set: two turns can be in flight for one
  // thread, and the first to finish must not clear the second.
  const [inFlight, setInFlight] = useState<ReadonlyMap<string, number>>(() => new Map());
  const onTurnStarted = useCallback((id: string) => {
    setInFlight((prev) => new Map(prev).set(id, (prev.get(id) ?? 0) + 1));
  }, []);
  const onTurnEnded = useCallback((id: string) => {
    setInFlight((prev) => {
      const next = new Map(prev);
      const left = (next.get(id) ?? 1) - 1;
      if (left > 0) next.set(id, left);
      else next.delete(id);
      return next;
    });
  }, []);
  // A chat with a turn running is busy whoever started it, so coming back to
  // it mid-turn shows the dots and holds the composer rather than inviting a
  // second send over the first.
  const busy = sending || (threadId !== null && inFlight.has(threadId));
  const onSent = useCallback(() => setSendTick((n) => n + 1), []);

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* The day's header, and in demo mode a condensed version of it.

          It leads the column in both modes -- the date is the thing the pane
          is *about*, so nothing belongs above it. What changes with the demo
          panel is its weight: the panel below is 400-odd pixels of artwork
          and figures, and a 2xl heading over eight units of padding was
          competing with it for the top of the pane rather than introducing
          it. The condensed form keeps every element and its order, and only
          takes back the room.

          **The non-demo form was thinned too (#122, item 3), reversing the
          "scoped to demo mode" note that stood here.** The old reasoning was
          that with the panel off nothing competes with the masthead for the
          top of the pane, so the full `pt-8 pb-4 space-y-4` cost nothing. In
          use it did: what is below is the stream, and vertical room in the
          stream is the scarce thing in this column. The heading keeps its
          `text-2xl` weight -- the two forms are deliberately NOT identical,
          and only the padding was taken back. */}
      {/* The rule below the header is drawn in *both* modes, and #112 is why
          it is no longer demo-only. It used to be: with the panel off, what
          followed the header was the agent-activity band, which drew its own
          `border-t`, so a second rule here stacked two hairlines with nothing
          between them. #112 deleted that band. What follows the header now is
          `Stream`, whose root is `flex-1 min-h-0 overflow-y-auto` and whose
          rows are `px-6 py-2` -- neither draws a border (`stream/Stream.tsx`,
          `stream/StreamItem.tsx`). So nothing beneath supplies the rule, and
          without one the scroll surface runs content right up under fixed
          chrome with no edge to say where the fixed part stops. The composer
          marks the column's other fixed/scroll boundary with a `border-t` for
          exactly that reason; this is the same boundary at the top.
          `zinc-200/700` is this file's own divider stop, shared with the rule
          further down, rather than the panel's lighter internal one. */}
      <div
        data-pane="chrome"
        className={
          demo.enabled
            ? "shrink-0 border-b border-zinc-200 px-6 pt-3 pb-2.5 dark:border-separator"
            : "shrink-0 border-b border-zinc-200 px-8 pt-4 pb-2.5 space-y-2 dark:border-separator"
        }
      >
        <div>
          <div className="flex items-start justify-between gap-4 mb-1">
            <h1
              className={`font-semibold tracking-tight ${
                demo.enabled ? "text-lg" : "text-2xl"
              }`}
            >
              {TODAY_FMT.format(new Date())}
            </h1>
            <div className={demo.enabled ? "shrink-0" : "shrink-0 pt-1"}>
              <ResyncButton />
            </div>
          </div>
          <SyncStatusLine />
        </div>

        {/* A 404 from the sync line means no sync has run yet, which that line
            already says -- so it is not an error worth a banner.

            There is no Next Up card here any more: the task the chat is
            about is chosen in the left nav, and its details are the first
            block of the stream below. */}
      </div>

      {/* Below the date, inside the centre column only -- not a full-width
          band across the window. The left rail and the side dock keep their
          own full height either side of it.

          `shrink-0` is the load-bearing half, and #112's constraint is why:
          "the activity stream must not push the hero panel off screen". The
          stream below is `flex-1`, so without `shrink-0` here this panel is
          the thing that gives -- compressed and its bottom clipped silently,
          with no scrollbar to say so. */}
      {demo.enabled && (
        <div className="shrink-0">
          <WorkerEndpoints />
        </div>
      )}

      {/* **There is deliberately no header above the stream.** #122 item 1
          added one -- a level-2 heading plus a subtitle, mirroring
          `WorkerEndpoints`' -- and it was withdrawn on use: a label reading
          "Chat" above a chat column states what the column already is, and it
          spent a chrome pane's vertical room to do it.

          What the header was really being asked to supply was *separation*
          between the hero panel and the stream, and that is drawn where it
          belongs -- on the panel's own bottom edge
          (`hero/WorkerEndpoints.tsx`) -- rather than by a label standing
          between them. Re-adding a header here would put two separators and
          a title in the same few pixels.

          The tinted title stays on `WorkerEndpoints`' own `<h2>` (#122 item
          2); only the mirror of it is gone. */}
      <Stream
        entries={entries}
        activeTaskKey={demo.enabled ? undefined : currentTaskKey}
        isLoading={isLoading}
        isError={isError}
        error={streamError}
        sending={busy}
        sendTick={sendTick}
        emptyAction={<StartFirstSync />}
      />

      <div
        data-pane="chrome"
        className="shrink-0 border-t border-zinc-200 dark:border-separator focus-within:border-zinc-600 dark:focus-within:border-control"
      >
        <ChatPanel
          threadId={threadId}
          onThreadStarted={onThreadStarted}
          onThreadClaimed={onThreadClaimed}
          prefill={prefill}
          onPrefillConsumed={onPrefillConsumed}
          focusTaskKey={focusTaskKey}
          onFocusSent={onFocusSent}
          live={live}
          setLive={setLive}
          sending={busy}
          setSending={setSending}
          error={error}
          setError={setError}
          onSent={onSent}
          claimTail={claimTail}
          ownsTail={ownsTail}
          onTurnStarted={onTurnStarted}
          onTurnEnded={onTurnEnded}
        />
      </div>
    </div>
  );
}
