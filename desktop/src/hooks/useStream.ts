// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useState } from "react";
import {
  activitiesFrom,
  buildStream,
  taskDetailsFrom,
  exchangesFrom,
  liveActivityFrom,
  pendingFrom,
  taskSelectionsFrom,
  type StreamEntry,
} from "../lib/stream";
import type { ChatMessage, TaskRow } from "../lib/types";
import type { SyncActivity } from "../lib/syncActivity";
import { useSyncState } from "../components/SyncListener";
import { awaitingIndex } from "../lib/setupProgress";
import {
  useActivity,
  useChatSession,
  useChatSessions,
  useServiceStatus,
  useTasks,
} from "./useApi";
import { useTaskSelections } from "./useTaskSelections";

/** How many finished sync runs a chat shows: the latest only. */
const LATEST_RUNS = 1;

interface Stream {
  entries: StreamEntry[];
  isLoading: boolean;
  isError: boolean;
  error: unknown;
}

/**
 * The chat column's stream: this conversation and the syncs around it.
 *
 * Chat, syncs, pending approvals, existing index coverage, favourite-task
 * notifications and (outside demo mode) the active task's details, ordered
 * by one `buildStream` that knows about none of their producers.
 *
 * **It deliberately does not subscribe to `chat.turn_finished`.** That event
 * fires for this window's own turn on a broadcast bus, and `useChatSession`
 * carries `staleTime: Infinity` on purpose -- a refetch would re-render every
 * turn a second time, with the replayed copy stripped of the routing warning
 * and approval cards the live reply carries. `SyncListener` already handles
 * that event and invalidates `["models"]` only; leave it alone. Activity
 * refreshes the way the band's did: `sync.finished` invalidates `["activity"]`
 * there. Index coverage uses the existing status poll.
 */
export function useStream(
  threadId: string | null,
  localMessages: ChatMessage[],
  upNext: {
    /** The active task's key, resolved by `App`'s single `useCurrentTask`. */
    currentTaskKey?: string | null;
    /** The selected row when it is outside the unfiltered list's result cap. */
    currentTask?: TaskRow | null;
    /** Demo mode: the hero panel and the side pane's task list are on
     * screen, so the task's details card is left out of the stream. */
    demo?: boolean;
    /** The open draft began here (`App`). Null when no draft is open -- a
     * window with no conversation at all, which shows the recent runs. */
    draftSince?: string | null;
  } = {},
): Stream {
  const { currentTaskKey = null, currentTask = null, demo = false, draftSince = null } = upNext;
  const saved = useChatSession(threadId);
  const sessions = useChatSessions();
  const activity = useActivity(true, 50, false);
  const { live } = useSyncState();
  // Both are cache entries the shell already reads (`App` and the right pane
  // read the task list), so no extra request.
  const tasks = useTasks("open");
  const selections = useTaskSelections();
  const [lastIndexedRun, setLastIndexedRun] = useState<SyncActivity | null>(null);
  useEffect(() => {
    // Post-collect indexing is live-only in the API. Retain the last
    // reported stage for this mounted view, even across a history refetch.
    if (live?.stages.some((stage) => stage.stage === "index")) setLastIndexedRun(live);
  }, [live]);
  const { data: status } = useServiceStatus();
  const progress = useMemo(
    () => awaitingIndex(status),
    [status],
  );
  const [indexEntry, setIndexEntry] = useState<Extract<StreamEntry, { kind: "index" }> | null>(null);
  useEffect(() => {
    // Coverage has no start timestamp. Anchor once when observed, not on
    // every poll, so updates cannot move this entry past the user's messages.
    setIndexEntry((previous) => {
      if (progress) {
        const at = previous?.at ?? new Date().toISOString();
        return {
          kind: "index",
          id: `index:${at}`,
          at,
          atMs: Date.parse(at),
          progress,
        };
      }
      return null;
    });
  }, [progress, status]);
  const detail = saved.data;

  const chatEntries = useMemo(() => {
    const history: ChatMessage[] = (detail?.turns ?? []).map((turn, index) => ({
      id: `${threadId}:${index}`,
      role: turn.role,
      text: turn.text,
      toolsUsed: turn.tools_used,
      webSearchStatus: turn.web_search_status,
      at: turn.at ?? null,
    }));
    return exchangesFrom([...history, ...localMessages], detail?.session);
  }, [detail, localMessages, threadId]);

  // The thread's earliest known moment. `/activity` spans every thread and
  // every day, so without this a chat from this morning opens under a wall of
  // sync blocks that have nothing to do with it. No thread selected means no
  // conversation to clamp to, so the stream is simply the recent runs.
  const since = useMemo(() => {
    if (threadId === null) return draftSince;
    const stamped = chatEntries.find((entry) => entry.at !== null);
    return stamped?.at ?? detail?.session?.created_at ?? null;
  }, [chatEntries, detail, threadId, draftSince]);

  // The latest sync run, in every chat alike. Runs are not about any one task,
  // so clamping them to when a chat began made two tasks' chats look
  // different -- a long-running chat under a wall of runs, a fresh one with
  // none -- and made a run seen in a draft vanish when the draft was reopened.
  // The whole history is in Sync History; the live run is added below.
  const activityEntries = useMemo(
    () =>
      activitiesFrom(
        (activity.data ?? []).map((run) => {
          const index = lastIndexedRun?.stages.find((stage) => stage.stage === "index");
          return index &&
            run.id === lastIndexedRun?.id &&
            !run.stages.some((stage) => stage.stage === "index")
            ? { ...run, stages: [...run.stages, index] }
            : run;
        }),
        { limit: LATEST_RUNS },
      ),
    [activity.data, lastIndexedRun],
  );

  const liveEntry = useMemo(
    () => liveActivityFrom(live),
    [live],
  );

  // Only while this window has produced nothing of its own: once it has, the
  // reply carries its own cards and these would be the same approvals twice.
  const pendingEntry = useMemo(
    () =>
      pendingFrom(
        localMessages.length === 0 ? (detail?.pending_proposals ?? []) : [],
      ),
    [detail, localMessages],
  );

  // Scoped to the task this conversation is about -- its bound task, or for a
  // draft or an unbound chat the starred one, which is what its first message
  // will bind it to. Clamping by time alone let a star made in one chat show
  // up in every other chat started before it. A draft shows only the newest:
  // the star that opened it, not every past selection of the same task.
  // Shown in both demo modes: unlike the two blocks below it, it duplicates
  // nothing the Next Up card draws.
  // A saved chat shows its own task's notifications -- none, if it is about
  // no task. Only a draft borrows the starred task, because that is what its
  // first message will bind it to. Falling back to the star for a saved chat
  // put every star into every freeform chat opened afterwards.
  const chatTask = threadId === null ? currentTaskKey : (detail?.session?.task_key ?? null);
  // A draft speaks for the starred task only while no saved conversation
  // does; otherwise that conversation owns the task's notifications.
  const taskOwnedElsewhere =
    threadId === null &&
    (sessions.data ?? []).some((s) => s.task_key !== null && s.task_key === chatTask);
  const selectionEntries = useMemo(
    () =>
      taskOwnedElsewhere
        ? []
        : taskSelectionsFrom(
            selections.filter((s) => s.task.task_key === chatTask),
            // A draft shows the star that opened it whenever that was: its
            // `since` is when the draft appeared, which is just after the star.
            { since: threadId === null ? null : since, limit: threadId === null ? 1 : undefined },
          ),
    [selections, since, chatTask, threadId, taskOwnedElsewhere],
  );

  // The task this chat is about, shown in full as the chat's first block --
  // outside demo mode, where it replaced the Next Up card that used to sit
  // above the stream. `chatTask` already says which task that is: the
  // chat's bound task, or for a draft the active one.
  const chatTaskRow = useMemo(() => {
    if (!chatTask) return null;
    if (currentTask?.task_key === chatTask) return currentTask;
    return (tasks.data ?? []).find((task) => task.task_key === chatTask) ?? null;
  }, [tasks.data, chatTask, currentTask]);
  const detailsEntry = useMemo(
    () => taskDetailsFrom(chatTaskRow),
    // Keyed on what the card shows, so a task-list refetch that changes
    // nothing visible does not rebuild the stream.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [chatTaskRow && JSON.stringify(chatTaskRow)],
  );


  const loading = saved.isLoading || activity.isLoading;
  const entries = useMemo(
    () =>
      buildStream([
        ...chatEntries,
        ...activityEntries.map((entry, index) =>
          index === 0 && progress
            ? { ...entry, group: { ...entry.group, indexNotice: progress.text } }
            : entry,
        ),
        ...selectionEntries,
        ...(liveEntry ? [liveEntry] : []),
        ...(indexEntry && activityEntries.length === 0 ? [indexEntry] : []),
        // Held back while the history loads: the task query is usually
        // already cached, so without this the card lands first, hides
        // `Stream`'s skeleton, and the conversation then arrives below it.
        ...(detailsEntry && !loading && !demo ? [detailsEntry] : []),
        ...(pendingEntry ? [pendingEntry] : []),
      ]),
    [
      chatEntries,
      activityEntries,
      selectionEntries,
      liveEntry,
      indexEntry,
      detailsEntry,
      pendingEntry,
      progress,
      loading,
      demo,
    ],
  );

  return {
    entries,
    isLoading: loading,
    // The *activity* query only, which is the one the band's rule was about:
    // never stale runs beside an error, because a list that is quietly wrong
    // is worse than no list.
    //
    // A failed transcript fetch is deliberately not an error here. The turns
    // this window produced are in `localMessages` and are not stale or
    // doubtful -- blanking the message the user just sent because a history
    // request 500'd would lose the one thing on screen that is certainly
    // true. It renders without the replayed history instead.
    isError: activity.isError,
    error: activity.error,
  };
}
