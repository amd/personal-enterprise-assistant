// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { revealItemInDir } from "@tauri-apps/plugin-opener";
import { api } from "../lib/api";
import { UsageBar } from "./UsageBar";

vi.mock("@tauri-apps/plugin-opener", () => ({ revealItemInDir: vi.fn() }));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, models: vi.fn(), usage: vi.fn(), exportUsage: vi.fn() },
  };
});

const REPORT = {
  days: 7,
  timezone: "UTC",
  since: "2026-10-05T00:00:00Z",
  until: "2026-10-12T00:00:00Z",
  cloud: { calls: 3, input_tokens: 40, output_tokens: 5, cached_input_tokens: 0, units: 1 },
  local: { calls: 0, input_tokens: 0, output_tokens: 0, cached_input_tokens: 0, units: 0 },
  by_tag: [],
  by_day: [],
  by_model: [],
  runs: [],
  call_metrics: null,
  cross_check: {
    available: false,
    detail: "",
    cloud_calls: 0,
    cloud_failed_calls: 0,
    cloud_input_tokens: 0,
    cloud_cached_input_tokens: 0,
    cloud_output_tokens: 0,
    local_input_tokens: 0,
    embedding_input_tokens: 0,
    cloud_input_token_delta: 0,
  },
};

const EXPORT = {
  path: "C:\\Users\\Example\\Downloads\\chief-of-staff-usage-2026-10-05.csv",
  week_start: "2026-10-05",
  week_end: "2026-10-12",
  report_id: "report-2026-10-05",
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.models).mockResolvedValue({ assignments: [], available: [] } as never);
  vi.mocked(api.usage).mockResolvedValue(REPORT as never);
});

async function openUsage() {
  renderWithClient(<UsageBar />);
  await screen.findByText("Oct 5 - Oct 12");
  fireEvent.click(screen.getByText("Tokens"));
  return screen.findByRole("dialog", { name: /Token usage/ });
}

describe("UsageBar weekly export", () => {
  it("opens from the keyboard and moves focus to the export control", async () => {
    renderWithClient(<UsageBar />);
    const trigger = await screen.findByRole("button", {
      name: "Token usage for Oct 5 - Oct 12. Open details and weekly CSV export.",
    });

    fireEvent.focus(trigger);
    const dialog = await screen.findByRole("dialog", { name: /Token usage/ });
    fireEvent.keyDown(trigger, { key: "Tab" });

    expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Export CSV" }));
  });

  it("keeps focus while saving and refuses duplicate exports across close and reopen", async () => {
    let complete: ((value: typeof EXPORT) => void) | undefined;
    vi.mocked(api.exportUsage).mockReturnValue(new Promise((resolve) => { complete = resolve; }) as never);
    const dialog = await openUsage();
    const control = within(dialog).getByRole("button", { name: "Export CSV" });

    control.focus();
    fireEvent.click(control);

    expect(api.exportUsage).toHaveBeenCalledTimes(1);
    const exporting = within(dialog).getByRole("button", { name: "Exporting…" });
    expect(exporting.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(exporting);
    fireEvent.click(exporting);
    expect(api.exportUsage).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: /Token usage/ })).toBeNull();
    fireEvent.click(screen.getByText("Tokens"));
    const reopened = await screen.findByRole("dialog", { name: /Token usage/ });
    expect(within(reopened).getByRole("button", { name: "Exporting…" }).getAttribute("aria-disabled")).toBe("true");

    complete?.(EXPORT);
    await waitFor(() => expect(revealItemInDir).toHaveBeenCalledWith(EXPORT.path));
    expect(revealItemInDir).toHaveBeenCalledTimes(1);
  });

  it("reveals the saved CSV from an icon in the title and omits the footer", async () => {
    vi.mocked(api.exportUsage).mockResolvedValue(EXPORT as never);
    const dialog = await openUsage();
    const button = within(dialog).getByRole("button", { name: "Export CSV" });
    expect(button.title).toBe("Export CSV");
    expect(button.textContent).toBe("");
    expect(button.closest("header")?.textContent).toContain("Token usage");
    expect(within(dialog).queryByText("Weekly CSV")).toBeNull();
    expect(within(dialog).queryByText(/Last completed week/)).toBeNull();
    fireEvent.click(button);
    await waitFor(() => expect(revealItemInDir).toHaveBeenCalledWith(EXPORT.path));
    expect(api.exportUsage).toHaveBeenCalledTimes(1);
    expect(within(dialog).queryByText(EXPORT.path)).toBeNull();
  });

  it("selects both files when the export includes timed calls", async () => {
    const timing_path = EXPORT.path.replace(".csv", ".timed-calls.csv");
    vi.mocked(api.exportUsage).mockResolvedValue({ ...EXPORT, timing_path });
    const dialog = await openUsage();
    fireEvent.click(within(dialog).getByRole("button", { name: "Export CSV" }));
    await waitFor(() => expect(revealItemInDir).toHaveBeenCalledWith([EXPORT.path, timing_path]));
  });

  it("keeps the saved path available if Explorer fails", async () => {
    vi.mocked(api.exportUsage).mockResolvedValue(EXPORT as never);
    vi.mocked(revealItemInDir).mockRejectedValueOnce(new Error("Explorer unavailable"));
    const dialog = await openUsage();
    fireEvent.click(within(dialog).getByRole("button", { name: "Export CSV" }));
    expect((await within(dialog).findByRole("alert")).textContent).toContain(EXPORT.path);
    expect(api.exportUsage).toHaveBeenCalledTimes(1);
  });

  it("shows an actionable error when the export cannot be saved", async () => {
    vi.mocked(api.exportUsage).mockRejectedValue(new Error("disk full"));
    const dialog = await openUsage();

    fireEvent.click(within(dialog).getByRole("button", { name: "Export CSV" }));

    expect((await within(dialog).findByRole("alert")).textContent).toBe(
      "Could not export the weekly CSV. Check Downloads before trying again.",
    );
    expect(revealItemInDir).not.toHaveBeenCalled();
  });
});
