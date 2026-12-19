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
import { TaskDetailsCard } from "../stream/UpNextCards";
import type { ChatMessage, TaskRow } from "../../lib/types";

interface Props {
  threadId: string | null;
  onThreadStarted: (threadId: string) => void;
  prefill: string;
  onPrefillConsumed: () => void;
  /** The starred task, resolved by `App` and forwarded to the chat panel so a
   * turn can say "this one". Passed through rather than resolved here: the
   * control that sets it lives in the side pane, a sibling subtree. */
  focusTaskKey: string | null;
  /** Clear the one-turn task override after the request leaves the client. */
  onFocusSent?: () => void;
  currentTaskKey: string | null;
  /** The selected row when an age filter surfaced it beyond the normal task
   * list result limit. */
  currentTask?: TaskRow | null;
}

/** The main pane contains only explicit task context, the conversation,
 * pending approvals, and the composer. */
export function ChatView({
  threadId,
  onThreadStarted,
  prefill,
  onPrefillConsumed,
  focusTaskKey,
  onFocusSent,
  currentTaskKey,
  currentTask = null,
}: Props) {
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
      <div data-pane="chrome" className="shrink-0 border-b border-zinc-200 px-4 py-2 dark:border-separator">
        <div className="flex items-center justify-between gap-3">
          <SyncStatusLine />
          <ResyncButton />
        </div>
      </div>
      {demo.enabled && (
        <div className="shrink-0">
          <WorkerEndpoints />
        </div>
      )}
      {currentTask && (
        <div key={currentTask.task_key} data-pane="task" className="max-h-[35%] shrink-0 overflow-y-auto border-b border-zinc-200 dark:border-separator">
          <TaskDetailsCard task={currentTask} />
        </div>
      )}
      <Stream
        entries={entries}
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
