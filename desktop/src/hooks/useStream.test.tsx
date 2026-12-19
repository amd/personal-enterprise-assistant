// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useSyncState } from "../components/SyncListener";
import { api } from "../lib/api";
import type { ChatSessionDetail, StageRow } from "../lib/types";
import { useStream } from "./useStream";

vi.mock("../components/SyncListener", () => ({ useSyncState: vi.fn() }));
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      activity: vi.fn(),
      chatSession: vi.fn(),
      status: vi.fn(),
      tasks: vi.fn(),
    },
  };
});


function detail(overrides: Partial<ChatSessionDetail> = {}): ChatSessionDetail {
  return {
    session: {
      thread_id: "thread-1",
      title: "Search",
      title_locked: false,
      task_key: null,
      created_at: "2026-11-20T12:00:00Z",
      updated_at: "2026-11-20T12:00:00Z",
    },
    turns: [],
    pending_proposals: [],
    ...overrides,
  } as ChatSessionDetail;
}

function wrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useSyncState).mockReturnValue({ running: false, skipped: false, lastOutcome: "", live: null });
  vi.mocked(api.chatSession).mockResolvedValue(detail());
});

describe("useStream", () => {
  it("shows the live sync even before the first stage or chat turn", () => {
    vi.mocked(useSyncState).mockReturnValue({
      running: true, skipped: false, lastOutcome: "",
      live: {
        kind: "sync", id: "run", started_at: "2026-11-20T12:00:00Z",
        duration_ms: 0, stages: [], thread_id: "",
      },
    });
    const { result } = renderHook(() => useStream(null, []), { wrapper: wrapper(new QueryClient()) });
    expect(result.current.entries).toMatchObject([{ kind: "activity", id: "run", pending: true }]);
  });

  it("shows only the sync that just finished, even with an older result cached", async () => {
    const client = new QueryClient();
    const run = {
      kind: "sync", id: "run", started_at: "2026-11-20T12:00:00Z",
      duration_ms: 100, thread_id: "",
      stages: [{ stage: "rank", seq: 1, items_in: 3, items_out: 3, outcome: "ok" } as StageRow],
    };
    client.setQueryData(["activity", 1], [{ ...run, id: "old" }]);
    vi.mocked(api.activity).mockResolvedValue([run]);
    vi.mocked(useSyncState).mockReturnValue({
      running: false, skipped: false, lastOutcome: "ok", lastRunId: "run", live: null,
    });
    const { result } = renderHook(() => useStream(null, []), { wrapper: wrapper(client) });
    expect(result.current.entries).toEqual([]);
    await waitFor(() => expect(result.current.entries).toMatchObject([{ kind: "activity", id: "run" }]));
  });

  it("preserves the recorded web-search outcome when a conversation is reopened", async () => {
    vi.mocked(api.chatSession).mockResolvedValue(detail({
      turns: [
        { role: "user", text: "Find the official site", tools_used: [], at: "2026-11-20T12:00:00Z" },
        { role: "assistant", text: "The source", tools_used: ["search_public_web"], web_search_status: "completed", at: "2026-11-20T12:00:01Z" },
      ],
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useStream("thread-1", []), { wrapper: wrapper(client) });

    await waitFor(() => expect(result.current.entries.some((entry) => entry.kind === "chat")).toBe(true));
    const chat = result.current.entries.find((entry) => entry.kind === "chat");
    if (chat?.kind !== "chat") throw new Error("Expected the reopened conversation");
    expect(chat.exchange.replies[0]?.webSearchStatus).toBe("completed");
  });

  it("keeps a reopened proposal visible during follow-up messages", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.mocked(api.chatSession).mockResolvedValue(detail({
      pending_proposals: [{ proposal_id: "p" }] as ChatSessionDetail["pending_proposals"],
    }));
    const { result } = renderHook(() => useStream("thread-1", [
      { id: "u", role: "user", text: "What time?" },
    ]), { wrapper: wrapper(client) });
    await waitFor(() => expect(result.current.entries.some(e => e.kind === "pending")).toBe(true));
  });

  it("reports a failed transcript load instead of showing a new conversation", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const error = new Error("Transcript unavailable");
    vi.mocked(api.chatSession).mockRejectedValue(error);
    const { result } = renderHook(() => useStream("thread-1", []), { wrapper: wrapper(client) });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error).toBe(error);
  });

  it("does not query activity, indexing, or status to build a chat", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useStream("thread-1", []), { wrapper: wrapper(client) });

    await waitFor(() => expect(api.chatSession).toHaveBeenCalled());
    expect(api.tasks).not.toHaveBeenCalled();
    expect(api.activity).not.toHaveBeenCalled();
    expect(api.status).not.toHaveBeenCalled();
  });
});
