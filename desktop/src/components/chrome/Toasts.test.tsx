// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AlertProvider, useAlerts } from "../../hooks/useAlerts";
import { Toasts } from "./Toasts";

function Producer() {
  const { raise } = useAlerts();
  return <>
    <button onClick={() => raise({ id: "sync", tone: "info", message: "Sync started" })}>Start</button>
    <button onClick={() => raise({ id: "sync", tone: "info", message: "Sync updated" })}>Update</button>
  </>;
}

afterEach(() => vi.useRealTimers());

describe("ordinary reusable notifications", () => {
  it("expires once despite keyed progress updates and never reannounces the same id", async () => {
    vi.useFakeTimers();
    render(<AlertProvider><Producer /><Toasts /></AlertProvider>);
    fireEvent.click(screen.getByText("Start"));
    expect(screen.getByText("Sync started")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
    fireEvent.click(screen.getByText("Update"));
    expect(screen.getByText("Sync updated")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
    expect(screen.queryByText("Sync updated")).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(12_000); });
    expect(screen.queryByText("Sync updated")).toBeNull();
  });
});
