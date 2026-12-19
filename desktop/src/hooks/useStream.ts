// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo } from "react";
import {
  activitiesFrom,
  buildStream,
  liveActivityFrom,
  exchangesFrom,
  pendingFrom,
  type StreamEntry,
} from "../lib/stream";
import type { ChatMessage } from "../lib/types";
import { useSyncState } from "../components/SyncListener";
import { useActivity, useChatSession } from "./useApi";

interface Stream {
  entries: StreamEntry[];
  isLoading: boolean;
  isError: boolean;
  error: unknown;
}

export function useStream(
  threadId: string | null,
  localMessages: ChatMessage[],
): Stream {
  const saved = useChatSession(threadId);
  const detail = saved.data;
  const { live, running, lastRunId } = useSyncState();
  const showFinished = !running && !!lastRunId;
  const activity = useActivity(showFinished, 1, false);
  const syncEntries = useMemo(() => {
    const current = liveActivityFrom(live);
    if (current) return [current];
    const latest = activity.data?.[0];
    return showFinished && latest && latest.id === lastRunId ? activitiesFrom([latest]) : [];
  }, [live, showFinished, lastRunId, activity.data]);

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

  const pendingEntry = useMemo(() => {
    const shown = new Set(localMessages.flatMap(m => m.proposals?.map(p => p.proposal_id) ?? []));
    return pendingFrom((detail?.pending_proposals ?? []).filter(p => !shown.has(p.proposal_id)));
  }, [detail, localMessages]);

  const loading = saved.isLoading;
  const entries = useMemo(
    () =>
      buildStream([
        ...chatEntries,
        ...syncEntries,
        ...(pendingEntry ? [pendingEntry] : []),
      ]),
    [chatEntries, pendingEntry, syncEntries],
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
