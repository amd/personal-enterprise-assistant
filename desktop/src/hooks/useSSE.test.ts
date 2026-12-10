// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { useSSE, type ServerEvent } from "./useSSE";

vi.mock("../lib/auth", () => ({ getApiToken: vi.fn(() => Promise.resolve("t")) }));
vi.mock("../lib/api", () => ({ BASE_URL: "http://127.0.0.1:8770" }));

/** Serves `chunks` as one response body, then holds the connection open so the
 * hook's reconnect loop cannot re-enter and replay them. */
function streamOf(chunks: string[]): void {
  const encoder = new TextEncoder();
  vi.stubGlobal(
    "fetch",
    vi.fn(() => {
      let i = 0;
      return Promise.resolve({
        body: {
          getReader: () => ({
            read: () =>
              i < chunks.length
                ? Promise.resolve({ value: encoder.encode(chunks[i++]), done: false })
                : new Promise(() => {}),
          }),
        },
      });
    }),
  );
}

function collect(): { events: ServerEvent[] } {
  const events: ServerEvent[] = [];
  renderHook(() => useSSE((e) => events.push(e)));
  return { events };
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => vi.unstubAllGlobals());

describe("useSSE frame parsing", () => {
  // Verbatim from a real `cos serve --verbose` log (2026-10-07). `sse_starlette`
  // terminates with CRLF, and an `indexOf("\n\n")` finds no boundary in it at
  // all -- so every event was silently dropped while the connection looked
  // perfectly healthy. This is the regression pin for that.
  it("parses CRLF frames, which is what the server actually sends", async () => {
    streamOf([
      'event: sync.started\r\ndata: {"at": "2026-10-08T01:39:08.496557Z", "trigger": "manual"}\r\n\r\n',
      'event: sync.progress\r\ndata: {"run_id": "run-9776bd7dc22b", "stages": []}\r\n\r\n',
    ]);
    const { events } = collect();
    await waitFor(() => expect(events).toHaveLength(2));
    expect(events[0]).toEqual({
      type: "sync.started",
      data: { at: "2026-10-08T01:39:08.496557Z", trigger: "manual" },
    });
    expect(events[1].data.run_id).toBe("run-9776bd7dc22b");
  });

  it("still parses bare-LF frames", async () => {
    streamOf(['event: sync.finished\ndata: {"outcome": "ok"}\n\n']);
    const { events } = collect();
    await waitFor(() => expect(events).toHaveLength(1));
    expect(events[0]).toEqual({ type: "sync.finished", data: { outcome: "ok" } });
  });

  it("reassembles a frame split across reads", async () => {
    streamOf(['event: sync.progress\r\ndata: {"run_id": "r1"', ', "stages": []}\r\n\r\n']);
    const { events } = collect();
    await waitFor(() => expect(events).toHaveLength(1));
    expect(events[0].data.run_id).toBe("r1");
  });

  it("drops heartbeats and comment frames without calling back", async () => {
    streamOf([
      ": ping - 2026-10-08 01:39:20.362391+00:00\r\n\r\n",
      "event: ping\r\ndata: {}\r\n\r\n",
      'event: sync.skipped\r\ndata: {"reason": "already_running"}\r\n\r\n',
    ]);
    const { events } = collect();
    await waitFor(() => expect(events).toHaveLength(1));
    expect(events[0].type).toBe("sync.skipped");
  });
});
