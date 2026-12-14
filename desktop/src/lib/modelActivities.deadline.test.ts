// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetBackendReachability } from "./api";
import { waitForVoiceModels } from "./modelActivities";

vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("test-token") }));

const loading = {
  ready: false,
  activities: [{ id: "asr", model: "Whisper-Base", status: "loading", percent: null, detail: null }],
};
const ready = { activities: [{ ...loading.activities[0], status: "ready" }] };

function reply(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    json: () => Promise.resolve(body),
  } as Response;
}

function waitForAbort(init?: RequestInit): Promise<Response> {
  return new Promise((_resolve, reject) => {
    init?.signal?.addEventListener("abort", () => {
      reject(new DOMException("The operation was aborted", "AbortError"));
    }, { once: true });
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  resetBackendReachability(false);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("model readiness request deadline", () => {
  it("keeps waiting through a backend recovery that finishes before ten seconds", async () => {
    const fetchMock = vi.fn((url: RequestInfo | URL): Promise<Response> => {
      if (String(url).endsWith("/prepare")) return Promise.resolve(reply(loading));
      return new Promise((resolve) => {
        setTimeout(() => resolve(reply(ready)), 7_500);
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const done = vi.fn();
    const pending = waitForVoiceModels(vi.fn(), new AbortController().signal).then(done);

    await vi.advanceTimersByTimeAsync(1_000);
    await vi.advanceTimersByTimeAsync(7_499);
    expect(done).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await pending;

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("shows recovery guidance when the actual ten-second request deadline expires", async () => {
    const fetchMock = vi.fn((_url: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      if (fetchMock.mock.calls.length === 1) return Promise.resolve(reply(loading));
      return waitForAbort(init);
    });
    vi.stubGlobal("fetch", fetchMock);
    const pending = waitForVoiceModels(vi.fn(), new AbortController().signal).catch((error) => error);

    await vi.advanceTimersByTimeAsync(1_000);
    await vi.advanceTimersByTimeAsync(10_000);

    await expect(pending).resolves.toMatchObject({
      message: "Model status is temporarily unavailable. Check that Lemonade is running, then try again.",
    });
  });

  it("detaches cancellation immediately and makes no further readiness calls", async () => {
    const fetchMock = vi.fn((_url: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      if (fetchMock.mock.calls.length === 1) return Promise.resolve(reply(loading));
      return waitForAbort(init);
    });
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const pending = waitForVoiceModels(vi.fn(), controller.signal);

    await vi.advanceTimersByTimeAsync(1_000);
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
