// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendUnreachableError, api } from "./api";

vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("test-token") }));

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api.exportUsage", () => {
  it("posts once to save the workbook and returns the panel date range", async () => {
    const expected = {
      path: "C:\\Users\\Example\\Downloads\\chief-of-staff-usage-2026-10-05.xlsx",
      week_start: "2026-10-05",
      week_end: "2026-10-12",
      report_id: "report-2026-10-05",
    };
    const fetchMock = vi.fn<typeof window.fetch>().mockResolvedValue(
      new Response(JSON.stringify(expected), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.exportUsage()).resolves.toEqual(expected);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe("http://127.0.0.1:8765/usage/export");
    expect(fetchMock.mock.calls[0][1]).toEqual(expect.objectContaining({
      method: "POST",
      headers: expect.objectContaining({ Authorization: "Bearer test-token" }),
    }));
  });

  it("does not retry when the export connection is interrupted", async () => {
    const fetchMock = vi.fn<typeof window.fetch>().mockRejectedValue(
      new TypeError("connection interrupted"),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.exportUsage()).rejects.toBeInstanceOf(BackendUnreachableError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
