// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  request,
  api,
  BackendUnreachableError,
  RequestTimeoutError,
  resetBackendReachability,
} from "./api";

vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("test-token") }));

/**
 * The cold start the logon task creates.
 *
 * The service and the app are launched together and `cos serve` takes tens of
 * seconds to bind, so the app's first requests hit a refused connection. The
 * old behaviour rendered "Could not reach the Chief of Staff service" over a
 * backend that came up seconds later -- and several hooks pass `retry: false`,
 * so the banner outlived the condition.
 *
 * Fake timers throughout: the patient window is 45 seconds and a test is not
 * going to wait for it.
 */
function refuseThenAnswer(refusals: number) {
  let calls = 0;
  return vi.fn(() => {
    calls += 1;
    if (calls <= refusals) return Promise.reject(new TypeError("Failed to fetch"));
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: calls }) });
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

describe("a backend that is still starting", () => {
  it("waits for it instead of failing the first call", async () => {
    const fetchMock = refuseThenAnswer(4);
    vi.stubGlobal("fetch", fetchMock);

    const pending = request<{ ok: number }>("/status");
    await vi.advanceTimersByTimeAsync(10_000);

    expect(await pending).toEqual({ ok: 5 });
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("gives up once the cold-start window has passed", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));

    const pending = request("/status").catch((e) => e);
    await vi.advanceTimersByTimeAsync(60_000);

    expect(await pending).toBeInstanceOf(BackendUnreachableError);
  });
});

describe("a backend that has already answered once", () => {
  it("fails fast, because by then the banner is true", async () => {
    // The distinction that makes the patience honest: a service that was up
    // and has died should surface quickly, not hang for 45 seconds.
    resetBackendReachability(true);
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));

    const pending = request("/status").catch((e) => e);
    await vi.advanceTimersByTimeAsync(4_000);

    expect(await pending).toBeInstanceOf(BackendUnreachableError);
  });

  it("an answer of any status counts as proof it is listening", async () => {
    // A 401 proves the service is there just as well as a 200 does; waiting
    // for a *successful* call would stay patient through a bad token.
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve({
          ok: false, status: 401, statusText: "Unauthorized",
          json: () => Promise.resolve({ detail: "nope" }),
        }),
      ),
    );
    await request("/status").catch(() => {});

    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    const pending = request("/status").catch((e) => e);
    await vi.advanceTimersByTimeAsync(4_000);
    expect(await pending).toBeInstanceOf(BackendUnreachableError);
  });
});

describe("a caller's own deadline", () => {
  it("wins over cold-start patience, and still says which failure it was", async () => {
    // `/usage` passes a timeout. Waiting past it to be patient about startup
    // would override an explicit instruction from the call site -- and the
    // two errors must stay distinguishable, because a refused connection says
    // `cos serve` is not there while a timeout says it is there and silent.
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));

    const pending = request("/usage", undefined, 500).catch((e) => e);
    await vi.advanceTimersByTimeAsync(60_000);

    const err = await pending;
    expect(err).toBeInstanceOf(RequestTimeoutError);
    expect(err).not.toBeInstanceOf(BackendUnreachableError);
    expect((err as Error).message).toContain("500ms");
  });
});

describe("a request that must not be replayed", () => {
  it("posts a support log export only once if the response is lost", async () => {
    const fetchMock = refuseThenAnswer(1);
    vi.stubGlobal("fetch", fetchMock);
    const pending = api.exportSupportLogs().catch((error) => error);
    await vi.advanceTimersByTimeAsync(60_000);

    expect(await pending).toBeInstanceOf(BackendUnreachableError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/\/support\/logs\/export$/),
      expect.objectContaining({ method: "POST" }),
    );
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reports a rejected fetch after one attempt when connection retries are disabled", async () => {
    const fetchMock = vi.fn(() => Promise.reject(new TypeError("Connection dropped")));
    vi.stubGlobal("fetch", fetchMock);

    const pending = api.chat("Research public security architecture examples", "one")
      .catch((error) => error);
    await vi.advanceTimersByTimeAsync(60_000);

    const error = await pending;
    expect(error).toBeInstanceOf(BackendUnreachableError);
    expect((error as Error).message).toContain("not retried");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
});
