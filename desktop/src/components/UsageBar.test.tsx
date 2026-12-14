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
  await screen.findByRole("img", { name: "Token usage: cloud 100%, local 0%" });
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

    expect(within(dialog).getByRole("heading", { name: "Observed calls" })).toBeTruthy();
    expect(within(dialog).getByRole("columnheader", { name: "Summed time" })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: /Inference 3 1\.9s/ })).toBeTruthy();
    expect(within(dialog).getByRole("row", { name: /Tools 1,200 2m 0s/ })).toBeTruthy();
    expect(within(dialog).getByTitle("119,999 ms total")).toBeTruthy();
    expect(within(dialog).getByText("Observed in 2 stages. 5 stages have no call measurement.")).toBeTruthy();
    expect(within(dialog).getByText("1 failed inference call, 2 failed tool calls included.")).toBeTruthy();
    expect(
      within(dialog).getByText("Time sums each observed call. Parallel calls can overlap and gaps are excluded."),
    ).toBeTruthy();
    expect(within(dialog).getByText("Calls in token records")).toBeTruthy();
    expect(
      within(dialog).getByTitle(
        "Successful calls recorded with token usage. Observed calls also include failures and responses without token counts.",
      ),
    ).toBeTruthy();
  });

  it("labels a period with only older records as unavailable instead of reporting zero duration", async () => {
    const dialog = await openUsage(BASE_REPORT);

    expect(within(dialog).getByText("No call measurements are available for this period.")).toBeTruthy();
    expect(within(dialog).queryByRole("columnheader", { name: "Summed time" })).toBeNull();
    expect(within(dialog).queryByText("0ms")).toBeNull();
  });
});
