// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, resetBackendReachability } from "./api";

vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("test-token") }));

function taskResponse(_input: RequestInfo | URL, _init?: RequestInit) {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve([]),
  });
}

beforeEach(() => resetBackendReachability(true));
afterEach(() => vi.unstubAllGlobals());

describe("task age requests", () => {
  it("leaves the default All time request unchanged", async () => {
    const fetchMock = vi.fn(taskResponse);
    vi.stubGlobal("fetch", fetchMock);

    await api.tasks("open");

    expect(fetchMock.mock.calls[0][0]).toBe(
      "http://127.0.0.1:8765/tasks?status_filter=open&limit=200",
    );
  });

  it("sends a selected maximum age as max_age_days", async () => {
    const fetchMock = vi.fn(taskResponse);
    vi.stubGlobal("fetch", fetchMock);

    await api.tasks("open", 5);

    expect(fetchMock.mock.calls[0][0]).toBe(
      "http://127.0.0.1:8765/tasks?status_filter=open&limit=200&max_age_days=5",
    );
  });
});
