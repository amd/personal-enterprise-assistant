// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, within } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { api } from "../lib/api";
import { UsageBar } from "./UsageBar";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, models: vi.fn(), usage: vi.fn() },
  };
});

const BASE_REPORT = {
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

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.models).mockResolvedValue({ assignments: [], available: [] } as never);
});

async function openUsage(report: object) {
  vi.mocked(api.usage).mockResolvedValue(report as never);
  renderWithClient(<UsageBar />);
  await screen.findByText("Oct 5 - Oct 12");
  fireEvent.click(screen.getByText("Tokens"));
  return screen.findByRole("dialog", { name: /Token usage/ });
}

describe("UsageBar observed calls", () => {
  it("shows observed inference and tool counts, summed duration, failures, and partial coverage", async () => {
    const dialog = await openUsage({
      ...BASE_REPORT,
      call_metrics: {
        inference_calls: { count: 3, duration_ms: 1_850, failed: 1 },
        // A round-to-nearest-second carry must render as 2m 0s, never 1m 60s.
        tool_calls: { count: 1_200, duration_ms: 119_999, failed: 2 },
        measured_stages: 2,
        unmeasured_stages: 5,
      },
    });

    expect(within(dialog).queryByText(/2 of 7 stages/)).toBeNull();
    expect(within(dialog).getByText("Timed calls").title).toBe(
      "Time spent on model and tool calls. Versions before 0.3.7 didn't record call durations.",
    );
    expect(within(dialog).getByText("Count").title).toContain("failed");
    expect(within(dialog).getByText("Total time").title).toContain("overlap");
    const inference = within(dialog).getByRole("row", { name: /Inference 3 1\.9s/ });
    const tools = within(dialog).getByRole("row", { name: /Tools 1,200 2m 0s/ });
    expect(within(inference).getByText("3").title).toContain("3 model calls");
    expect(within(tools).getByText("1,200").title).toContain("1,200 tool calls");
    expect(within(tools).getByText("2m 0s").title).toContain("119,999 ms across 1,200 tool calls");
    expect(within(inference).getByText("1.9s").title).toContain("1,850 ms across 3 model calls");
    expect(within(dialog).getByText("1 failed inference call, 2 failed tool calls included.")).toBeTruthy();
  });

  it("keeps both placements and separates token records from timing coverage", async () => {
    vi.mocked(api.models).mockResolvedValue({ assignments: [{ tag: "chat" }] } as never);
    const local = { ...BASE_REPORT.local, calls: 4, input_tokens: 12345, output_tokens: 10, cached_input_tokens: 100 };
    const dialog = await openUsage({
      ...BASE_REPORT, local,
      by_tag: [
        { ...BASE_REPORT.cloud, tag: "chat", placement: "cloud" },
        { ...local, tag: "chat", placement: "local" },
      ],
      call_metrics: {
        measured_stages: 1, unmeasured_stages: 3,
        inference_calls: { count: 2, duration_ms: 800, failed: 0 },
        tool_calls: { count: 0, duration_ms: 0, failed: 0 },
      },
    });
    const view = within(dialog);
    expect(view.getByRole("row", { name: "Chat Cloud 3 45" })).toBeTruthy();
    expect(view.getByRole("row", { name: "Chat Local 4 12,355" })).toBeTruthy();
    expect(view.getByText("12,355").title).toContain("12,345 input + 10 output");
    expect(view.getByRole("row", { name: "Inference 2 800ms" })).toBeTruthy();
    expect(view.getByRole("row", { name: "Tools 0 0ms" })).toBeTruthy();
    expect(view.getByText("Timed calls").title).toContain("Versions before 0.3.7");
    expect(view.getAllByText("Model calls").map(e => e.title)).toEqual([
      expect.stringContaining("token records"), expect.stringContaining("token records"),
    ]);
  });

  it("keeps the call columns visible for missing and unmeasured reports", async () => {
    const dialog = await openUsage(BASE_REPORT);
    expect(within(dialog).queryByText(/No call timings/)).toBeNull();
    expect(within(dialog).getByText("Timed calls").title).toBe("No call timings are available for this period. Versions before 0.3.7 didn't record call durations.");
    expect(within(dialog).getByRole("columnheader", { name: "Total time" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: "Inference \u2014 \u2014" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: "Tools \u2014 \u2014" })).toBeTruthy();
    expect(within(dialog).queryByText("0ms")).toBeNull();
  });

  it("aligns missing task values and keeps historical zeros distinct from measurements", async () => {
    vi.mocked(api.models).mockResolvedValue({ assignments: [{ tag: "chat" }], available: [] } as never);
    const dialog = await openUsage({
      ...BASE_REPORT,
      call_metrics: {
        inference_calls: { count: 0, duration_ms: 0, failed: 0 },
        tool_calls: { count: 0, duration_ms: 0, failed: 0 },
        measured_stages: 0,
        unmeasured_stages: 54,
      },
    });
    const row = await within(dialog).findByRole("row", { name: /Chat \u2014 \u2014 \u2014/ });
    expect(within(row).getAllByRole("cell")).toHaveLength(3);
    expect(within(dialog).getByRole("row", { name: "Inference \u2014 \u2014" })).toBeTruthy();
    expect(within(dialog).queryByText("0ms")).toBeNull();
  });
});
