// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowUp, CircleNotch, Microphone, Stop, WarningCircle } from "@phosphor-icons/react";
import { api, ApiError, BackendUnreachableError } from "../lib/api";
import { keys, useVoiceConfig } from "../hooks/useApi";
import type { ChatMessage, ChatSession } from "../lib/types";
import { useDictation } from "../hooks/useDictation";
import { DICTATION_ACTION } from "../lib/voiceEvents";
import { waitForModels } from "../lib/modelActivities";

interface Props {
  /** The conversation to send to. `null` means none is selected -- the first
   * message starts one and reports its id back. */
  threadId: string | null;
  onThreadStarted: (threadId: string) => void;
  /** Reported *before* `onThreadStarted`, so the owner of the live tail knows
   * the tail already belongs to the thread about to be created and does not
   * clear the message being sent. */
  onThreadClaimed: (threadId: string) => void;
  prefill: string;
  onPrefillConsumed: () => void;
  /** The task starred as current in the right pane's task list, sent with each
   * turn so the agent can resolve "this" without the user naming it. A hint
   * only: the server ignores a key it cannot resolve to an open task, which is
   * the common case once that list has moved on. */
  focusTaskKey: string | null;
  /** Owned by `ChatView`, because the stream renders these turns and this
   * panel only produces them. */
  live: ChatMessage[];
  setLive: Dispatch<SetStateAction<ChatMessage[]>>;
  sending: boolean;
  setSending: (value: boolean) => void;
  error: string | null;
  setError: (value: string | null) => void;
  /** Bump the stream's "scroll to the live end" counter. */
  onSent: () => void;
  /** Capture which instance of the live tail this send writes to, and later
   * ask whether it still is. Owned by `ChatView`, which bumps it on every
   * reset: a turn may write to the tail only if no reset happened while it
   * ran -- the same thread id being open again is not enough, because coming
   * back to a chat rebuilds the tail without the question in it. */
  claimTail: () => number;
  ownsTail: (epoch: number) => boolean;
  /** A turn for this thread started / finished. `ChatView` counts a thread
   * with a turn in flight as spoken in, since the server only records the
   * turn once it ends. */
  onTurnStarted?: (threadId: string) => void;
  onTurnEnded?: (threadId: string) => void;
}

/**
 * The composer: the error line and the box you type in.
 *
 * It used to own the transcript too. #112 moved that into the stream
 * (`components/stream/`), where a turn is interleaved with the sync runs
 * around it -- so what is left here is the half that *produces* turns. The
 * turns themselves are state in `ChatView`, which hands them to the stream;
 * this panel appends to them and never renders them.
 *
 * `POST /chat` is still the only write. The reply's `at` is the server's
 * stamp, kept on the message so the optimistic tail sorts against activity by
 * the same clock as a replayed transcript rather than by this machine's.
 */
export function ChatPanel({
  threadId,
  onThreadStarted,
  onThreadClaimed,
  prefill,
  onPrefillConsumed,
  focusTaskKey,
  setLive,
  sending,
  setSending,
  error,
  setError,
  onSent,
  claimTail,
  ownsTail,
  onTurnStarted,
  onTurnEnded,
}: Props) {
  const [input, setInput] = useState("");
  const [chatPreparation, setChatPreparation] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const pendingCaret = useRef<number | null>(null);
  const pendingChatModels = useRef<AbortController | null>(null);
  const client = useQueryClient();
  const voice = useVoiceConfig();
  const voiceEnabled = voice.data?.enabled === true;
  const voiceReason = voice.data?.enabled === false
    ? "Dictation is disabled in Settings."
    : voice.error ? "Could not read dictation settings. Retry in Settings." : "Loading dictation settings…";
  const dictation = useDictation(threadId, (text) => {
    const element = inputRef.current;
    const draft = element?.value ?? input;
    const start = element?.selectionStart;
    const end = element?.selectionEnd;
    const valid = start != null && end != null && start >= 0 && end >= start && end <= draft.length;
    const position = valid ? start : draft.length;
    const next = draft.slice(0, position) + text + draft.slice(valid ? end : draft.length);
    const caret = position + text.length;
    if (next === draft) element?.setSelectionRange(caret, caret);
    else pendingCaret.current = caret;
    setInput(next);
  });
  useLayoutEffect(() => {
    if (!voiceEnabled) dictation.cancel();
  }, [voiceEnabled, dictation.cancel]);
  useLayoutEffect(() => {
    if (pendingCaret.current === null) return;
    inputRef.current?.setSelectionRange(pendingCaret.current, pendingCaret.current);
    pendingCaret.current = null;
  }, [input]);
  useEffect(() => {
    const activate = () => {
      if (!voiceEnabled || sending || document.querySelector('[aria-modal="true"]')) return;
      inputRef.current?.focus();
      void dictation.toggle();
    };
    window.addEventListener(DICTATION_ACTION, activate);
    return () => window.removeEventListener(DICTATION_ACTION, activate);
  }, [dictation.toggle, sending, voiceEnabled]);
  useLayoutEffect(() => () => pendingChatModels.current?.abort(), [threadId]);

  useEffect(() => {
    if (prefill) {
      setInput(prefill);
      onPrefillConsumed();
    }
  }, [prefill, onPrefillConsumed]);

  async function send(): Promise<void> {
    const draft = input;
    const text = draft.trim();
    if (!text || sending || dictation.isBusy()) return;
    dictation.cancel();
    setError(null);
    // **Stamped here, with the client's clock, at the moment it is typed.**
    //
    // It used to carry no `at`, on the reasoning that only the server stamps a
    // message. The consequence was a question that moved: with no time of its
    // own, `buildStream` positions an entry by *the turn before it*, so a
    // question asked at 11:46 inherited the previous exchange's 11:43 and sorted
    // above a sync that had started at 11:46 -- then jumped below it the instant
    // the reply came back carrying a real stamp. The user saw their question
    // change places when a sync finished.
    //
    // When it was said is a fact the client already knows, and it is the fact
    // the ordering actually wants; waiting for the server to confirm it buys
    // nothing and costs the jump. Clock skew is not a concern here: the server
    // is this same machine.
    //
    // This does not weaken "the server stamps the message" -- that stamp is
    // still what gets *persisted* and what a reload replays. This one only
    // orders the bubble for the half-second it is unanswered, and for the rest
    // of this window's session.
    const at = new Date().toISOString();
    setSending(true);
    // Outside the `try`, so the error and the typing dots can be routed by the
    // same "is the user still on the chat that asked" test as the reply.
    let target = threadId;
    const epoch = claimTail();
    setChatPreparation("Preparing chat model…");
    const preparation = new AbortController();
    pendingChatModels.current = preparation;
    try {
      await waitForModels("chat", (message) => {
        if (!preparation.signal.aborted) setChatPreparation(message);
      }, preparation.signal);
      if (preparation.signal.aborted) return;
      if (pendingChatModels.current === preparation) pendingChatModels.current = null;
      setChatPreparation(null);
      setInput((current) => current === draft ? "" : current);
      setLive((prev) => [
        ...prev,
        { id: crypto.randomUUID(), role: "user", text, at },
      ]);
      onSent();
      // Claim a conversation BEFORE the turn, not after it. `POST /chat` will
      // happily create one from an empty thread id, but it only answers when
      // the model does -- so on a local model the sidebar sat unchanged for
      // ten seconds after sending, which reads as the message having gone
      // nowhere. Creating first costs one fast round-trip and puts the row on
      // screen with the keystroke.
      //
      // **With the starred task, and that is what makes it one chat per task.**
      // The server creates the session already bound to the task -- or hands
      // back the task's existing chat -- so from this moment the task has a
      // chat. Binding it only when the turn finished left a window of seconds
      // in which the task still looked chat-less, and a second draft for it
      // became a second chat.
      if (target === null) {
        const session = await api
          .createChatSession("", { taskKey: focusTaskKey })
          .catch((cause: unknown) => {
            // 422: the key no longer names an open task (it closed a moment
            // ago). Every chat is about a task, so there is nowhere for this
            // message to go; say so in plain words rather than as the API's.
            if (cause instanceof ApiError && cause.status === 422) {
              throw new ApiError(422, "That task is no longer open. Pick another task to chat about.");
            }
            throw cause;
          });
        target = session.thread_id;
        // Only if the user is still on this draft. Creating the row is a round
        // trip, and someone who has already moved on must not be yanked back
        // to it -- the turn still goes to `target`, just out of sight.
        const stillHere = ownsTail(epoch);
        // Claimed before the list below learns of the thread, so the reset
        // effect sees the tail as already belonging to it when `App`
        // re-renders onto it, and leaves the message alone.
        if (stillHere) onThreadClaimed(target);
        // The session list learns about it *now*, not after a refetch: a task
        // has a chat from this moment, so "New chat" and the rail must
        // already see it, and `App` derives the open chat from this list.
        client.setQueryData<ChatSession[]>(keys.chatSessions, (prev = []) =>
          prev.some((s) => s.thread_id === session.thread_id) ? prev : [session, ...prev],
        );
        // A chat about the starred task is found by `App` through that list
        // and must stay derived -- a pin would outlive the star if it moved by
        // itself (the task closed, the fallback picked another). Only a chat
        // about no task needs pinning to stay open.
        if (stillHere && !session.task_key) onThreadStarted(target);
        void client.invalidateQueries({ queryKey: keys.chatSessions });
      }

      // Read at send time, not at mount: starring a different task between
      // typing and sending must change what this turn is about.
      onTurnStarted?.(target);
      const reply = await api.chat(text, target, { focusTaskKey });
      // Again after the turn: the first message names the chat and the last
      // sets its place in the order, and neither is known until now.
      void client.invalidateQueries({ queryKey: keys.chatSessions });

      // **The reply belongs to the conversation it was asked in.** A turn
      // takes seconds, and starring another task in that time opens another
      // conversation -- this panel and the live tail are reused for it, so
      // appending unconditionally pasted the answer into the new chat and left
      // the one that asked with no reply at all. If the user has moved on, the
      // tail is not this turn's to write; the server has the turn, so the
      // asking thread's transcript is marked stale and replays on return.
      if (!ownsTail(epoch)) {
        void client.invalidateQueries({ queryKey: keys.chatSession(target) });
        return;
      }
      if (reply.thread_id !== target) onThreadStarted(reply.thread_id);
      setLive((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          text: reply.text,
          toolsUsed: reply.tools_used,
          webSearchStatus: reply.web_search_status,
          proposals: reply.proposals,
          routedCorrectly: reply.routed_correctly,
          at: reply.at,
        },
      ]);
    } catch (cause) {
      if (preparation.signal.aborted) return;
      // Same rule as the reply: an error belongs to the chat that asked.
      if (!ownsTail(epoch)) return;
      setError(
        cause instanceof BackendUnreachableError
          ? "Could not reach the service."
          : cause instanceof ApiError
            ? cause.detail
            : cause instanceof Error ? cause.message : "Something went wrong.",
      );
    } finally {
      if (target !== null) onTurnEnded?.(target);
      if (pendingChatModels.current === preparation) {
        pendingChatModels.current = null;
        setChatPreparation(null);
      }
      // Moving to another conversation already cleared this (`ChatView`'s
      // reset), and that conversation may since have a turn of its own in
      // flight whose typing dots this must not switch off.
      if (ownsTail(epoch)) setSending(false);
    }
  }

  return (
    <>
      {error && (
        <div role="alert" className="flex items-start gap-1.5 text-xs text-rose-600 dark:text-rose-400 px-3 pt-2">
          <WarningCircle size={14} className="mt-0.5 shrink-0" /> {error}
        </div>
      )}

      <div className="min-h-[calc(var(--shell-footer-height)-1px)] flex flex-col justify-center px-5 py-2">
        {chatPreparation && (
          <div role="status" className="mb-2 flex items-center gap-2 text-xs text-zinc-600 dark:text-ink-secondary">
            <CircleNotch size={14} className="animate-spin" aria-hidden="true" />
            {chatPreparation}
          </div>
        )}
        {!voiceEnabled && (voice.data || voice.error) && (
          <div role="status" className="mb-2 text-xs text-zinc-600 dark:text-ink-secondary">{voiceReason}</div>
        )}
        {dictation.message && (
          <div className={`mb-2 flex items-center gap-2 text-xs ${dictation.status === "error" ? "text-rose-600 dark:text-rose-400" : "text-zinc-600 dark:text-ink-secondary"}`}>
            <span role={dictation.status === "error" ? "alert" : "status"}>{dictation.message}</span>
            {dictation.canRetry && <button className="underline" onClick={() => void dictation.retry()}>Retry transcription</button>}
            {(dictation.busy || dictation.canRetry) && <button className="underline" onClick={dictation.cancel}>{dictation.canRetry ? "Discard recording" : "Cancel dictation"}</button>}
          </div>
        )}
        <div className="min-h-[62px] flex items-center gap-2 py-2">
          <input
            ref={inputRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
            placeholder="Chat about your tasks and events..."
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-zinc-400 dark:placeholder:text-ink-secondary"
          />
          <button
            type="button"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => void dictation.toggle()}
            disabled={!voiceEnabled || sending || dictation.status === "transcribing" || dictation.canRetry}
            aria-label={!voiceEnabled ? voice.data?.enabled === false ? "Dictation disabled" : "Dictation unavailable" : dictation.status === "recording" ? "Stop dictation" : dictation.status === "transcribing" ? "Transcribing dictation" : dictation.status === "waiting" || dictation.status === "starting" ? "Cancel dictation" : "Start dictation"}
            aria-pressed={dictation.status === "recording"}
            title={!voiceEnabled ? voiceReason : dictation.status === "recording" ? "Stop and transcribe" : "Dictate into this draft"}
            className="rounded p-1 text-zinc-600 dark:text-ink-secondary hover:text-accent-ink disabled:opacity-40"
          >
            {dictation.status === "recording" ? <Stop size={18} weight="fill" /> : ["waiting", "starting", "transcribing"].includes(dictation.status) ? <CircleNotch size={18} className="animate-spin" /> : <Microphone size={18} />}
          </button>
          <button
            onClick={() => void send()}
            disabled={!input.trim() || sending || dictation.busy}
            aria-label="Send"
            className="text-zinc-400 dark:text-ink-secondary hover:text-accent-ink disabled:opacity-40 disabled:hover:text-zinc-400"
          >
            <ArrowUp size={16} />
          </button>
        </div>
      </div>
    </>
  );
}
