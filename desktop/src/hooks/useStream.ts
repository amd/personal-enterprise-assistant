// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo } from "react";
import {
  buildStream,
  exchangesFrom,
  pendingFrom,
  type StreamEntry,
} from "../lib/stream";
import type { ChatMessage } from "../lib/types";
import { useChatSession } from "./useApi";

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
        ...(pendingEntry ? [pendingEntry] : []),
      ]),
    [chatEntries, pendingEntry],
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
