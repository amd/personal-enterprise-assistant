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
  it("uses its connector name, distinguishes an outage, and clears after a success", () => {
    const source = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/onenote";
    serviceStatus.mockReturnValue(status(1085, 1085));
    sources.mockReturnValue({
      data: {
        sources: [{
          source,
          consecutive_failures: 1,
          last_successful_run_at: null,
          last_error: "OneNote discovery failed: graph HTTP 503: AADSTS50020 token expired",
        }],
      },
    } as unknown as ReturnType<typeof useSources>);

    const { container, rerender } = renderWithClient(<SyncStatusLine />);
    expect(screen.getByText("OneNote is unavailable. We'll try again next sync.")).toBeTruthy();
    expect(container.textContent).not.toContain(source);
    expect(container.textContent).not.toContain("2f8c0d33dfb514a0f4b93ce8251afcf9");

    sources.mockReturnValue({
      data: {
        sources: [{
          source,
          consecutive_failures: 0,
          last_successful_run_at: "2026-12-14T12:00:00Z",
          last_error: null,
        }],
      },
    } as unknown as ReturnType<typeof useSources>);
    rerender(<SyncStatusLine />);

    expect(screen.queryByText(/OneNote is unavailable/)).toBeNull();
    expect(screen.getByText(/All sources synced/)).toBeTruthy();
  });

  it("keeps a reconnect action distinct from an outage", () => {
    serviceStatus.mockReturnValue(status(1085, 1085));
    sources.mockReturnValue({
      data: {
        sources: [{
          source: "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/onenote",
          consecutive_failures: 1,
          last_successful_run_at: null,
          last_error: "AuthError: Graph returned 401: upstream body mentioned HTTP 503",
        }],
      },
    } as unknown as ReturnType<typeof useSources>);

    renderWithClient(<SyncStatusLine />);
    expect(screen.getByText("OneNote needs reconnecting.")).toBeTruthy();
  });
});
