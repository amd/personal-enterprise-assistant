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
  it("shows counts and durations without failure messages", async () => {
    const dialog = await openUsage({
      ...BASE_REPORT,
      call_metrics: {
        inference_calls: { count: 3, duration_ms: 1_850, failed: 1 },
        // A round-to-nearest-second carry must render as 2m 0s, never 1m 60s.
        tool_calls: { count: 1_200, duration_ms: 119_999, failed: 2 },
      },
    });

    expect(within(dialog).queryByText(/stages/i)).toBeNull();
    expect(within(dialog).getByText("Total time").title).toContain("overlap");
    const inference = within(dialog).getByRole("row", { name: /Inference 3 1\.9s/ });
    const tools = within(dialog).getByRole("row", { name: /Tools 1,200 2m 0s/ });
    expect(within(tools).getByText("2m 0s").title).toBe("119,999 ms");
    expect(within(inference).getByText("1.9s").title).toBe("1,850 ms");
    expect(within(dialog).queryByText(/failed/i)).toBeNull();
    expect(dialog.querySelector('[title*="failed" i]')).toBeNull();
    expect(within(dialog).queryByText(/model assignments are unavailable/i)).toBeNull();
  });

  it("keeps both placements and separates token records from timing coverage", async () => {
    vi.mocked(api.models).mockResolvedValue({ assignments: [{ tag: "chat" }] } as never);
    const local = { ...BASE_REPORT.local, calls: 4, input_tokens: 12345, output_tokens: 10, cached_input_tokens: 100 };
    const dialog = await openUsage({
      ...BASE_REPORT, local,
      by_tag: [
        { ...BASE_REPORT.cloud, tag: "chat", placement: "cloud", fell_through: 1 },
        { ...local, tag: "chat", placement: "local" },
      ],
      call_metrics: {
        inference_calls: { count: 2, duration_ms: 59_999, failed: 0 },
        tool_calls: { count: 0, duration_ms: 0, failed: 0 },
      },
    });
    const view = within(dialog);
    expect(view.getByRole("row", { name: "Chat Cloud 3 45" })).toBeTruthy();
    expect(view.getByRole("row", { name: "Chat Local 4 12,355" })).toBeTruthy();
    expect(view.getByText("12,355").title).toContain("12,345 input + 10 output");
    expect(view.getByRole("row", { name: "Inference 2 1m 0s" })).toBeTruthy();
    expect(view.getByRole("row", { name: "Tools 0 0ms" })).toBeTruthy();
    expect(view.getAllByText("Model calls").map(e => e.title)).toEqual([
      expect.stringContaining("token records"), expect.stringContaining("token records"),
    ]);
  });

  it("keeps the call columns visible for missing and unmeasured reports", async () => {
    const dialog = await openUsage(BASE_REPORT);
    expect(within(dialog).queryByText(/No call timings/)).toBeNull();
    expect(within(dialog).getByRole("columnheader", { name: "Total time" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: "Inference \u2014 \u2014" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: "Tools \u2014 \u2014" })).toBeTruthy();
    expect(within(dialog).queryByText("0ms")).toBeNull();
  });

  it("aligns missing task values and keeps historical zeros distinct from measurements", async () => {
    vi.mocked(api.models).mockResolvedValue({ assignments: [{ tag: "chat" }], available: [] } as never);
    const dialog = await openUsage({
      ...BASE_REPORT,
      call_metrics: null,
    });
    const row = await within(dialog).findByRole("row", { name: /Chat \u2014 \u2014 \u2014/ });
    expect(within(row).getAllByRole("cell")).toHaveLength(3);
    expect(within(dialog).getByRole("row", { name: "Inference \u2014 \u2014" })).toBeTruthy();
    expect(within(dialog).queryByText("0ms")).toBeNull();
  });
});

describe("UsageBar on-prem usage", () => {
  const spend = (input_tokens: number) => ({ ...BASE_REPORT.local, units: 1, calls: 1, input_tokens });

  it("draws on-prem as its own share, colour, column and row", async () => {
    vi.mocked(api.models).mockResolvedValue({ assignments: [{ tag: "chat" }] } as never);
    const dialog = await openUsage({
      ...BASE_REPORT, cloud: spend(1), onprem: spend(1), local: spend(1),
      by_tag: [
        { ...spend(1), tag: "chat", placement: "cloud", location: "cloud", fell_through: 0 },
        { ...spend(1), tag: "chat", placement: "cloud", location: "onprem", fell_through: 0 },
      ],
    });
    // Thirds: rounding each share alone would add up to 99%.
    const bar = screen.getByRole("img", { name: "Token usage: cloud 33%, on-prem 34%, local 33%" });
    expect([...bar.children].map((e) => /bg-amd-\w+/.exec(e.className)?.[0]))
      .toEqual([undefined, "bg-amd-teal", "bg-amd-orange"]);
    expect(within(dialog).getByRole("columnheader", { name: "On-prem" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: "Chat Cloud 1 1" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: "Chat On-prem 1 1" })).toBeTruthy();
  });

  it("leaves on-prem out until it has been used", async () => {
    const dialog = await openUsage({ ...BASE_REPORT, onprem: { ...BASE_REPORT.local } });
    expect(screen.getByRole("img", { name: "Token usage: cloud 100%, local 0%" })).toBeTruthy();
    expect(within(dialog).queryByText("On-prem")).toBeNull();
  });
});
