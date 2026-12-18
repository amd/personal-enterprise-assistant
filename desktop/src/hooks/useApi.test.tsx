// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import type { TaskDetail } from "../lib/types";
import { keys, useSetChatRetention, useSetTaskStatus } from "./useApi";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, setTaskStatus: vi.fn(), setChatRetention: vi.fn() } };
});

function detail(status: "open" | "done"): TaskDetail {
  return {
    task: { task_key: "k-beyond", status } as TaskDetail["task"],
    evidence: [],
    history: [],
    signals: {},
    chain: null,
    review: null,
  } as TaskDetail;
}

describe("useSetTaskStatus", () => {
  beforeEach(() => vi.mocked(api.setTaskStatus).mockReset());

  it("updates and invalidates the selected task detail after Done", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(keys.task("k-beyond"), detail("open"));
    vi.mocked(api.setTaskStatus).mockResolvedValue({ task: { task_key: "k-beyond", status: "done" } } as never);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useSetTaskStatus(), { wrapper });

    await act(() => result.current.mutateAsync({ key: "k-beyond", status: "done" }));

    await waitFor(() => expect(client.getQueryData<TaskDetail>(keys.task("k-beyond"))?.task.status).toBe("done"));
    expect(client.getQueryState(keys.task("k-beyond"))?.isInvalidated).toBe(true);
  });
});

describe("useSetChatRetention", () => {
  it("persists the user acknowledgement and updates its cached setting", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.mocked(api.setChatRetention).mockResolvedValue({ enabled: true, limit: 50 });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useSetChatRetention(), { wrapper });

    await act(() => result.current.mutateAsync(true));

    expect(api.setChatRetention).toHaveBeenCalledWith(true);
    expect(client.getQueryData(keys.chatRetention)).toEqual({ enabled: true, limit: 50 });
  });
});
