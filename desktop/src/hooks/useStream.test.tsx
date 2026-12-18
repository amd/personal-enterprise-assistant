// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import type { ChatSessionDetail, TaskRow } from "../lib/types";
import { useStream } from "./useStream";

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

function task(key: string, title: string): TaskRow {
  return {
    task_key: key,
    priority: 70,
    status: "open",
    intent: "reply",
    title,
    context: null,
  } as unknown as TaskRow;
}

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
  vi.mocked(api.tasks).mockResolvedValue([task("k1", "Review the dashboard")]);
  vi.mocked(api.chatSession).mockResolvedValue(detail());
});

describe("useStream", () => {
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

  it("shows task details only for an explicit current selection, not legacy session binding", async () => {
    vi.mocked(api.chatSession).mockResolvedValue(detail({
      session: { ...detail().session, task_key: "k1" },
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result, rerender } = renderHook(
      ({ currentTaskKey }: { currentTaskKey: string | null }) =>
        useStream("thread-1", [], { currentTaskKey }),
      { wrapper: wrapper(client), initialProps: { currentTaskKey: null as string | null } },
    );

    await waitFor(() => expect(api.chatSession).toHaveBeenCalled());
    expect(result.current.entries.some((entry) => entry.kind === "task-details")).toBe(false);

    rerender({ currentTaskKey: "k1" });
    await waitFor(() => expect(result.current.entries.some((entry) => entry.kind === "task-details")).toBe(true));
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
    expect(api.tasks).toHaveBeenCalledWith("open");
    expect(api.activity).not.toHaveBeenCalled();
    expect(api.status).not.toHaveBeenCalled();
  });
});
