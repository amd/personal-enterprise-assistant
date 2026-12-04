// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AlertProvider } from "../hooks/useAlerts";
import { ModelActivityListener } from "./ModelActivityListener";
import { AlertCenter } from "./chrome/AlertCenter";
import { Toasts } from "./chrome/Toasts";
import type { ModelActivity } from "../lib/modelActivities";

const state = vi.hoisted(() => ({ data: { activities: [] as ModelActivity[] }, isError: false }));
const retry = vi.hoisted(() => vi.fn(async () => ({ ready: true, activities: [] })));
vi.mock("../lib/modelActivities", () => ({
  useModelActivities: () => state,
  retryModelActivity: retry,
}));

const downloading: ModelActivity = {
  id: "Whisper-Base", model: "Whisper-Base", status: "downloading",
  percent: null, detail: null,
};

function App() {
  return <AlertProvider><ModelActivityListener /><AlertCenter /><Toasts /></AlertProvider>;
}

beforeEach(() => {
  state.data = { activities: [downloading] };
  state.isError = false;
  retry.mockClear();
});

describe("model activities in general alerts", () => {
  it("reconciles one keyed row, Unknown on disconnect, and recovery without reopening", async () => {
    const { rerender } = render(<App />);
    expect(within(screen.getByRole("region")).getByText("Whisper-Base — Downloading")).toBeTruthy();
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBeNull();
    fireEvent.keyDown(window, { key: "Escape" });
    state.isError = true;
    rerender(<App />);
    expect(screen.queryByRole("region")).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("Unknown");
    expect(screen.getByRole("button", { name: /Alerts/ }).getAttribute("aria-label")).not.toContain("active");
    state.isError = false;
    state.data = { activities: [{ ...downloading, status: "loading" }] };
    rerender(<App />);
    expect(screen.queryByRole("region")).toBeNull();
    state.data = { activities: [{ ...downloading, status: "failed", detail: "Unable to load model" }] };
    rerender(<App />);
    fireEvent.click(screen.getByRole("button", { name: /Alerts/ }));
    const region = screen.getByRole("region");
    expect(within(region).getAllByText("Whisper-Base — Failed")).toHaveLength(1);
    fireEvent.click(within(region).getByRole("button", { name: /^Whisper-Base — Failed/ }));
    await act(async () => { fireEvent.click(within(region).getByRole("button", { name: "Retry" })); });
    expect(retry).toHaveBeenCalledWith("Whisper-Base");
    expect(document.querySelector(".fixed.bottom-4")).toBeNull();
  });

  it("does not leave an infinite busy indicator when a reconnect snapshot loses the job", () => {
    const { rerender } = render(<App />);
    state.data = { activities: [] };
    rerender(<App />);
    expect(screen.getByRole("status").textContent).toContain("Unknown");
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("renders omitted optional progress fields as indeterminate, not zero percent", () => {
    state.data = { activities: [{ id: "asr", model: "Whisper-Base", status: "downloading" }] };
    render(<App />);
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBeNull();
    expect(screen.queryByText("0%")).toBeNull();
  });

  it("does not warn globally about an initial offline poll when no model consumer exists", () => {
    state.data = { activities: [] };
    state.isError = true;
    render(<App />);
    expect(screen.getByRole("status").textContent).toBe("");
    expect(screen.queryByRole("region")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Alerts/ }));
    expect(screen.getByText("Nothing to report.")).toBeTruthy();
  });

  it("labels per-file progress so the next file does not look like a model download restarting", () => {
    state.data = { activities: [{ ...downloading, percent: 95, file_index: 1, total_files: 2, file: "encoder.bin" }] };
    const { rerender } = render(<App />);
    expect(screen.getByText("file 1 of 2")).toBeTruthy();
    expect(screen.queryByText("95%")).toBeNull();
    state.data = { activities: [{ ...downloading, percent: 5, file_index: 2, total_files: 2, file: "decoder.bin" }] };
    rerender(<App />);
    expect(screen.getByText("file 2 of 2")).toBeTruthy();
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("5");
  });

  it("preserves genuine byte counts for a single-file download", () => {
    state.data = { activities: [{ ...downloading, percent: 40, bytes_downloaded: 400, bytes_total: 1_000, total_files: 1 }] };
    render(<App />);
    expect(screen.getByText("400 of 1,000 bytes")).toBeTruthy();
  });

  it.each([0, undefined])("does not invent a current file when its reported index is %s", (file_index) => {
    state.data = { activities: [{ ...downloading, percent: 40, file_index, total_files: 2 }] };
    render(<App />);
    expect(screen.getByText("2 files")).toBeTruthy();
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBeNull();
    expect(screen.queryByText("file 1 of 2")).toBeNull();
  });
});
