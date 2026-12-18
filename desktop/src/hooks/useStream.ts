// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo } from "react";
import {
  buildStream,
  exchangesFrom,
  pendingFrom,
  taskDetailsFrom,
  type StreamEntry,
} from "../lib/stream";
import type { ChatMessage, TaskRow } from "../lib/types";
import { useChatSession, useTasks } from "./useApi";

interface Stream {
  entries: StreamEntry[];
  isLoading: boolean;
  isError: boolean;
  error: unknown;
}

/**
 * The main chat surface: one conversation, its pending approvals, and a task
 * the user explicitly selected. Sync runs, indexing progress and task-change
 * notices remain available in their dedicated views instead of interrupting a
 * conversation.
 */
export function useStream(
  threadId: string | null,
  localMessages: ChatMessage[],
  upNext: {
    /** A task row clicked by the user in the left pane. */
    currentTaskKey?: string | null;
    /** The selected row when it sits outside the normal list result cap. */
    currentTask?: TaskRow | null;
  } = {},
): Stream {
  const { currentTaskKey = null, currentTask = null } = upNext;
  const saved = useChatSession(threadId);
  const tasks = useTasks("open");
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

  // A task card is contextual state, not an automatic recommendation. The
  // stored conversation binding is legacy history only; opening a chat never
  // surfaces it unless the user clicks that task now.
  const chatTaskRow = useMemo(() => {
    if (!currentTaskKey) return null;
    if (currentTask?.task_key === currentTaskKey) return currentTask;
    return (tasks.data ?? []).find((task) => task.task_key === currentTaskKey) ?? null;
  }, [tasks.data, currentTaskKey, currentTask]);
  const detailsEntry = useMemo(
    () => taskDetailsFrom(chatTaskRow),
    [chatTaskRow],
  );
  const pendingEntry = useMemo(
    () => pendingFrom(localMessages.length === 0 ? (detail?.pending_proposals ?? []) : []),
    [detail, localMessages],
  );

  const loading = saved.isLoading;
  const entries = useMemo(
    () =>
      buildStream([
        ...chatEntries,
        ...(detailsEntry && !loading ? [detailsEntry] : []),
        ...(pendingEntry ? [pendingEntry] : []),
      ]),
    [chatEntries, detailsEntry, loading, pendingEntry],
  );

  return {
    entries,
    isLoading: loading,
    // A transcript fetch failure should not blank live turns the user just
    // sent. The next chat selection can retry its own session query.
    isError: saved.isError && localMessages.length === 0,
    error: saved.error,
  };
}
