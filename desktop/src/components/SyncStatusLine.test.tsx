// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { SyncStatusLine } from "./SyncStatusLine";
import { useSyncState } from "./SyncListener";
import { useServiceStatus, useSources } from "../hooks/useApi";

vi.mock("./SyncListener", () => ({ useSyncState: vi.fn() }));
vi.mock("../hooks/useApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../hooks/useApi")>();
  return { ...actual, useServiceStatus: vi.fn(), useSources: vi.fn() };
});

const syncState = vi.mocked(useSyncState);
const serviceStatus = vi.mocked(useServiceStatus);
const sources = vi.mocked(useSources);

function status(embedded: number, total: number, runs = 1) {
  return {
    data: {
      version: "0.1.25", timezone: "UTC", briefing_hour: 7,
      scheduler_running: true, sync_running: false, next_briefing: "",
      briefing_due: false, first_sync_started: true,
      counts: { items: total, tasks: 0, runs, briefings: 0, calendar_proposals: 0 },
      index: { embedded, total, model: "toy" },
    },
    // Only `data` is read, so the rest of react-query's result shape is
    // not worth constructing; `unknown` is the honest way to say so.
  } as unknown as ReturnType<typeof useServiceStatus>;
}

function bar(): HTMLElement | null {
  // The track is the only `aria-hidden` element this component renders --
  // `StatusDot` is `rounded-full` too but carries no such attribute, so the
  // pair is unambiguous. Matched on `h-1 w-full` as well, because the app
  // around it does render `aria-hidden` dots (`UsageBar`, `ModelPanel`) and a
  // looser selector would start matching those the day this is asserted
  // against a fuller tree. Its fill is the first element child.
  return document.querySelector("[aria-hidden='true'].h-1.w-full");
}

beforeEach(() => {
  syncState.mockReturnValue({ running: false, skipped: false, lastOutcome: "", live: null });
  sources.mockReturnValue({
    data: { sources: [{ source: "shared", consecutive_failures: 0, last_successful_run_at: null }] },
  } as unknown as ReturnType<typeof useSources>);
});

describe("while setup is running", () => {
  it("leaves indexing progress to the chat stream", () => {
    serviceStatus.mockReturnValue(status(320, 1085));
    const { container } = renderWithClient(<SyncStatusLine />);
    expect(container.textContent).toBe("");
    expect(bar()).toBeNull();
  });
});

describe("when there is nothing to report", () => {
  it("shows no bar once the index has caught up", () => {
    serviceStatus.mockReturnValue(status(1085, 1085));
    renderWithClient(<SyncStatusLine />);
    expect(bar()).toBeNull();
    expect(screen.getByText(/All sources synced/)).toBeTruthy();
  });
});

describe("when an account-scoped source fails", () => {
  const source = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/onenote";

  function setError(error: string | null) {
    sources.mockReturnValue({
      data: { sources: [{
        source,
        consecutive_failures: error ? 1 : 0,
        last_successful_run_at: error ? null : "2026-12-14T12:00:00Z",
        last_error: error,
      }] },
    } as unknown as ReturnType<typeof useSources>);
  }

  it("names the connector and clears its warning after a success", () => {
    serviceStatus.mockReturnValue(status(1085, 1085));
    setError("unavailable. We'll try again next sync.");
    const { container, rerender } = renderWithClient(<SyncStatusLine />);
    expect(screen.getByText("OneNote is unavailable. We'll try again next sync.")).toBeTruthy();
    expect(container.textContent).not.toContain(source);
    expect(container.textContent).not.toContain("2f8c0d33dfb514a0f4b93ce8251afcf9");

    setError(null);
    rerender(<SyncStatusLine />);
    expect(screen.queryByText(/OneNote is unavailable/)).toBeNull();
    expect(screen.getByText(/All sources synced/)).toBeTruthy();
  });

  it("keeps a reconnect action distinct from an outage", () => {
    serviceStatus.mockReturnValue(status(1085, 1085));
    setError("not connected");
    renderWithClient(<SyncStatusLine />);
    expect(screen.getByText("OneNote needs reconnecting.")).toBeTruthy();
  });
});
