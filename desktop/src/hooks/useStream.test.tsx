// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { keys } from "./useApi";
import { useStream } from "./useStream";
import type { ServiceStatus } from "../lib/types";
import type { SyncActivity } from "../lib/syncActivity";

const state = vi.hoisted(() => ({ live: null as SyncActivity | null }));
vi.mock("../components/SyncListener", () => ({
  useSyncState: () => ({ live: state.live }),
}));

it("preserves the recorded web-search outcome when a conversation is reopened", () => {
  state.live = null;
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, gcTime: 0 } } });
  client.setQueryData(keys.chatSession("web-thread"), {
    session: { thread_id: "web-thread", title: "Search", created_at: "2026-11-20T12:00:00Z", task_key: null },
    turns: [
      { role: "user", text: "Find the official site", tools_used: [], at: "2026-11-20T12:00:00Z" },
      { role: "assistant", text: "The source", tools_used: ["search_public_web"], web_search_status: "completed", at: "2026-11-20T12:00:01Z" },
    ],
    pending_proposals: [],
  });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result, unmount } = renderHook(() => useStream("web-thread", []), { wrapper });
  const chatEntry = result.current.entries.find((entry) => entry.kind === "chat");
  if (chatEntry?.kind !== "chat") throw new Error("Expected reopened conversation");
  expect(chatEntry.exchange.replies[0].webSearchStatus).toBe("completed");
  unmount();
  client.clear();
});

function status(embedded: number, running = false): ServiceStatus {
  return {
    version: "test", timezone: "UTC", briefing_hour: 7,
    scheduler_running: true, sync_running: running, next_briefing: "",
    briefing_due: false, first_sync_started: true,
    counts: { items: 2384, tasks: 0, runs: 1, briefings: 0, calendar_proposals: 0 },
    index: { embedded, total: 2384, model: "toy", batch_limit: 500, on_sync: true },
  };
}

describe("index status in the stream", () => {
  it("shows idle backlog, streams indexing inside sync, and clears at parity", async () => {
    state.live = null;
    const client = new QueryClient({
      defaultOptions: { queries: { enabled: false, gcTime: 0 } },
    });
    client.setQueryData(keys.status, status(2367));
    client.setQueryData(keys.activity(50), []);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result, rerender, unmount } = renderHook(() => useStream(null, []), { wrapper });
    const idle = result.current.entries.find((entry) => entry.kind === "index");
    if (idle?.kind !== "index") throw new Error("Missing backlog notice");
    expect(idle.progress.text).toBe(
      "17 items awaiting indexing. These will be indexed during the next sync.",
    );
    await act(async () => {
      state.live = {
        kind: "sync", id: "run1", thread_id: "", duration_ms: 0,
        stages: [{
          seq: 2, stage: "index", outcome: "ok", items_in: 17, items_out: 2,
          started_at: "2026-11-17T17:00:01Z", duration_ms: 0,
          model: "toy", tag: "", placement: "local", calls: 0,
          input_tokens: 0, output_tokens: 0, cached_input_tokens: 0,
          default_used: false, error: "", detail: {},
        }],
        started_at: "2026-11-17T17:00:00Z",
        log: [{ seq: 1, ms: 1000, level: "info", text: "search index: 1/17" }],
      };
      client.setQueryData(keys.status, status(2367, true));
    });
    rerender();
    await waitFor(() => expect(result.current.entries.some((e) => e.kind === "index")).toBe(false));
    let active = result.current.entries.find((entry) => entry.kind === "activity");
    if (active?.kind !== "activity") throw new Error("Missing live sync");
    expect(active.group.log[0].text).toBe("search index: 1/17");

    // A log-only delta must update even when the stage counts stay unchanged.
    state.live = {
      ...state.live!,
      log: [{ seq: 2, ms: 2000, level: "info", text: "search index: 2/17" }],
    };
    rerender();
    active = result.current.entries.find((entry) => entry.kind === "activity");
    if (active?.kind !== "activity") throw new Error("Missing live sync");
    expect(active.group.log[0].text).toBe("search index: 2/17");

    await act(async () => {
      state.live = null;
      client.setQueryData(keys.status, status(2384));
    });
    rerender();
    await waitFor(() => expect(result.current.entries).toEqual([]));

    await act(async () => {
      client.setQueryData(keys.status, status(2367));
      client.setQueryData(keys.activity(50), [{
        kind: "sync", id: "run1", thread_id: "", duration_ms: 1000,
        started_at: "2026-11-17T17:00:00Z",
        stages: [{
          seq: 1, stage: "fetch", outcome: "ok", items_out: 17,
          started_at: "2026-11-17T17:00:00Z", duration_ms: 1000,
          detail: { sources: { teams: { items: 17, outcome: "ok" } } },
        }],
      }]);
    });
    await waitFor(() => {
      const entries = result.current.entries;
      expect(entries.some((entry) => entry.kind === "index")).toBe(false);
      const finished = entries.find((entry) => entry.kind === "activity");
      if (finished?.kind !== "activity") throw new Error("Missing finished sync");
      expect(finished.group.indexNotice).toBe(
        "17 items awaiting indexing. These will be indexed during the next sync.",
      );
      expect(finished.group.steps.flat().some((step) => step.text ===
        "Indexed 2 of 17 items for search")).toBe(true);
    });
    unmount();
    client.clear();
  });
});
