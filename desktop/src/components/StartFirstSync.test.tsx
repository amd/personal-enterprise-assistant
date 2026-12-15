// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { keys } from "../hooks/useApi";
import type { ServiceStatus } from "../lib/types";
import { StartFirstSync } from "./StartFirstSync";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, triggerSync: vi.fn(), status: vi.fn(() => new Promise(() => {})) },
  };
});

import { api } from "../lib/api";

const triggerSync = vi.mocked(api.triggerSync);

function status(firstSyncStarted: boolean) {
  return { first_sync_started: firstSyncStarted } as unknown as ServiceStatus;
}

beforeEach(() => {
  vi.clearAllMocks();
  triggerSync.mockResolvedValue({ started: true, detail: "" });
});

describe("StartFirstSync", () => {
  it("is offered while the first sync is pending, and starts one", async () => {
    const onStarted = vi.fn();
    renderWithClient(<StartFirstSync onStarted={onStarted} />, [
      [keys.status, status(false)],
    ]);
    const before = vi.mocked(api.status).mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: "Start first sync", description: "Syncs the last 8 hours." }));

    expect(triggerSync).toHaveBeenCalledWith(8);
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    // Re-reads `/status`, whose flag the server has already set, so the
    // action disappears without waiting a minute for the poll.
    await waitFor(() =>
      expect(vi.mocked(api.status).mock.calls.length).toBeGreaterThan(before),
    );
  });

  it("renders nothing once the first sync has started", () => {
    renderWithClient(<StartFirstSync />, [[keys.status, status(true)]]);
    expect(screen.queryByText("Start first sync")).toBeNull();
  });

  it("renders nothing before /status has answered", () => {
    renderWithClient(<StartFirstSync />);
    expect(screen.queryByText("Start first sync")).toBeNull();
  });

  it("explains a refused first sync and keeps onboarding open for recovery", async () => {
    const onStarted = vi.fn();
    triggerSync.mockRejectedValue(
      new Error("No connected sync sources. Open Settings > Onboarding to configure or reconnect a source, then sync again."),
    );
    renderWithClient(<StartFirstSync onStarted={onStarted} />, [[keys.status, status(false)]]);
    const button = screen.getByText("Start first sync").closest("button")!;

    fireEvent.click(button);
    expect(button.disabled).toBe(true);
    await waitFor(() => expect(button.disabled).toBe(false));
    expect(screen.getByRole("alert").textContent).toContain("Settings > Onboarding");
    expect(onStarted).not.toHaveBeenCalled();
  });
});
