// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderWithClient } from "../test/renderWithClient";
import { SyncListener, useSyncState, type SyncState } from "./SyncListener";
import { keys } from "../hooks/useApi";
import type { ServerEvent } from "../hooks/useSSE";

// `SyncListener` used to learn `running` only from SSE (`sync.started` /
// `sync.skipped`), which a fresh mount never sees any of -- a page reload
// mid-run showed "Resync" until the next lifecycle event happened to fire.
// The fix reads the polled `sync_running` field instead, so these tests stub
// the stream out entirely and prove the state still comes through on the
// cache alone.
let captured: ((event: ServerEvent) => void) | null = null;
vi.mock("../hooks/useSSE", () => ({
  useSSE: (fn: (event: ServerEvent) => void) => {
    captured = fn;
  },
}));

// `useServiceStatus` (`../hooks/useApi`) drives its query from `api.status`.
// The cache is seeded below with everything a mount needs, but the client
// built by `renderWithClient` carries no `staleTime` override, so a seeded
// query is immediately stale and refetches in the background regardless --
// left unmocked, that refetch is a real network call this suite has no
// business making.
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    request: vi.fn(() => new Promise(() => {})),
    api: { ...actual.api, status: vi.fn(() => new Promise(() => {})) },
  };
});

beforeEach(() => {
  vi.clearAllMocks();
});

/** Renders whatever `useSyncState()` reports, so a test can read it off the
 * screen without reaching into React internals. */
function Probe() {
  const { running, skipped } = useSyncState();
  return (
    <div>
      <span data-testid="running">{String(running)}</span>
      <span data-testid="skipped">{String(skipped)}</span>
    </div>
  );
}

describe("SyncListener", () => {
  it("reports a run in progress on a fresh mount, with no SSE event delivered", () => {
    // `keys.status` is the real query key `useServiceStatus` reads -- seeding
    // a guessed key (e.g. a bare `["status"]` built by hand) would leave the
    // query cold and this test would pass for the wrong reason once the
    // key's shape ever changes.
    renderWithClient(
      <SyncListener>
        <Probe />
      </SyncListener>,
      [[keys.status, { sync_running: true }]],
    );

    expect(screen.getByTestId("running").textContent).toBe("true");
  });

  // A polled run, on its own, is "Syncing...", never "Already running" --
  // `skipped` is purely an SSE signal (`sync.skipped`) and must not be
  // inferred from the poll.
  it("does not infer skipped from a polled run alone", () => {
    renderWithClient(
      <SyncListener>
        <Probe />
      </SyncListener>,
      [[keys.status, { sync_running: true }]],
    );

    expect(screen.getByTestId("skipped").textContent).toBe("false");
  });
});

function StateProbe() {
  return <pre data-testid="state">{JSON.stringify(useSyncState())}</pre>;
}

function state(): SyncState {
  return JSON.parse(screen.getByTestId("state").textContent ?? "") as SyncState;
}

function emit(type: string, data: Record<string, unknown> = {}) {
  act(() => captured?.({ type, data }));
}

function setupLive(syncRunning: boolean) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(keys.status, { sync_running: syncRunning });
  const invalidate = vi.spyOn(client, "invalidateQueries");
  render(
    <QueryClientProvider client={client}>
      <SyncListener>
        <StateProbe />
      </SyncListener>
    </QueryClientProvider>,
  );
  return { client, invalidate };
}

const STAGE = { seq: 1, stage: "fetch", detail: { sources: {} } };

describe("SyncListener live run", () => {
  it("sync.started sets an empty live run", () => {
    setupLive(true);
    emit("sync.started", { at: "2026-10-07T09:30:00Z" });
    expect(state().live).toEqual({
      kind: "sync",
      id: "",
      started_at: "2026-10-07T09:30:00Z",
      duration_ms: 0,
      stages: [],
      thread_id: "",
      log: [],
      logDropped: 0,
    });
  });

  it("sync.progress replaces the live snapshot", async () => {
    setupLive(true);
    emit("sync.progress", {
      run_id: "r1",
      started_at: "2026-10-07T09:30:00Z",
      stages: [STAGE],
    });
    emit("sync.progress", {
      run_id: "r1",
      started_at: "2026-10-07T09:30:00Z",
      stages: [STAGE, { ...STAGE, seq: 2 }],
    });
    await waitFor(() => expect(state().live?.stages).toHaveLength(2));
    expect(state().live?.id).toBe("r1");
  });

  it("sync.log lines reach the live run, in order, without duplicates", async () => {
    setupLive(true);
    const line = (seq: number, text: string) => ({ seq, ms: seq * 1000, level: "info", text });
    emit("sync.progress", {
      run_id: "r1",
      started_at: "2026-10-07T09:30:00Z",
      stages: [],
    });
    emit("sync.log", { run_id: "r1", lines: [line(0, "a"), line(1, "b")] });
    // A repeat (the poll and the stream overlap) and an out-of-order arrival.
    emit("sync.log", { run_id: "r1", lines: [line(3, "d"), line(1, "b"), line(2, "c")] });
    await waitFor(() =>
      expect(state().live?.log?.map((l) => l.text)).toEqual(["a", "b", "c", "d"]),
    );
  });

  it("forgets the log when the run finishes -- it is live-only", async () => {
    setupLive(true);
    emit("sync.progress", { run_id: "r1", started_at: "2026-10-07T09:30:00Z", stages: [] });
    emit("sync.log", {
      run_id: "r1",
      lines: [{ seq: 0, ms: 0, level: "info", text: "a" }],
    });
    await waitFor(() => expect(state().live?.log).toHaveLength(1));
    emit("sync.finished", { outcome: "ok" });
    emit("sync.progress", { run_id: "r2", started_at: "2026-10-07T10:00:00Z", stages: [] });
    await waitFor(() => expect(state().live?.id).toBe("r2"));
    expect(state().live?.log).toEqual([]);
  });

  it("ignores a malformed sync.progress", () => {
    setupLive(true);
    emit("sync.progress", { run_id: 7, stages: [] });
    emit("sync.progress", { run_id: "r1", stages: "nope" });
    expect(state().live).toBeNull();
  });

  it("sync.skipped keeps the live run", () => {
    setupLive(true);
    emit("sync.progress", {
      run_id: "r1",
      started_at: "2026-10-07T09:30:00Z",
      stages: [],
    });
    emit("sync.skipped");
    expect(state().skipped).toBe(true);
    expect(state().live?.id).toBe("r1");
  });

  // A scheduled job declining to run on a fresh install (#168) is not a
  // refusal because another run holds the lock; "Already synchronizing"
  // would be untrue.
  it("sync.skipped for a pending first sync does not mark a refusal", () => {
    setupLive(false);
    emit("sync.skipped", { reason: "first_sync_pending" });
    expect(state().skipped).toBe(false);
  });

  it("sync.finished clears live and refetches activity", () => {
    const { invalidate } = setupLive(true);
    emit("sync.progress", {
      run_id: "r1",
      started_at: "2026-10-07T09:30:00Z",
      stages: [STAGE],
    });
    emit("sync.finished", { outcome: "ok" });
    expect(state().live).toBeNull();
    expect(state().lastOutcome).toBe("ok");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["activity"] });
  });

  it("refreshes the board, project counts, and open task context after a chat edit", () => {
    const { invalidate } = setupLive(false);

    emit("tasks.changed");

    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["tasks"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["task"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: keys.briefing });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["projects"] });
  });

  it("recovers a run the stream never delivered from /sync/progress", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    client.setQueryData(keys.status, { sync_running: true });
    client.setQueryData(keys.syncProgress, {
      run_id: "r-missed",
      started_at: "2026-10-07T09:30:00Z",
      stages: [STAGE],
    });
    render(
      <QueryClientProvider client={client}>
        <SyncListener>
          <StateProbe />
        </SyncListener>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(state().live?.id).toBe("r-missed"));
  });

  // The test above seeds the cache by hand, so it proves the *render* path and
  // not the fetch. This one leaves the cache cold and makes `useSyncProgress`
  // actually call `request`, which is the path the real app takes on a window
  // that was opened mid-run.
  it("fetches /sync/progress when the poll says a run is under way", async () => {
    const { request } = await import("../lib/api");
    vi.mocked(request).mockResolvedValue({
      run_id: "r-polled",
      started_at: "2026-10-07T09:30:00Z",
      stages: [STAGE],
    } as never);
    setupLive(true);
    await waitFor(() => expect(state().live?.id).toBe("r-polled"));
    expect(vi.mocked(request)).toHaveBeenCalledWith("/sync/progress");
  });

  // The seconds between `sync.started` and the first stage finishing: the
  // endpoint truthfully answers `null`, and that must not wipe the run the
  // event just announced, or the panel goes blank for the whole of start-up.
  it("keeps the announced run while the endpoint still answers null", async () => {
    const { request } = await import("../lib/api");
    vi.mocked(request).mockResolvedValue(null as never);
    setupLive(true);
    emit("sync.started", { at: "2026-10-07T09:30:00Z" });
    await waitFor(() => expect(vi.mocked(request)).toHaveBeenCalled());
    expect(state().live).not.toBeNull();
    expect(state().live?.started_at).toBe("2026-10-07T09:30:00Z");
  });

  it("hides a stranded live run once the polled lock says nothing is running", async () => {
    const { client } = setupLive(true);
    emit("sync.progress", {
      run_id: "r1",
      started_at: "2026-10-07T09:30:00Z",
      stages: [STAGE],
    });
    client.setQueryData(keys.status, { sync_running: false });
    await waitFor(() => expect(state().live).toBeNull());
  });
});
