// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, BackendUnreachableError, RequestTimeoutError, request } from "./api";
import { waitForVoiceModels } from "./modelActivities";

vi.mock("./api", async (importOriginal) => ({
  ...await importOriginal<typeof import("./api")>(),
  request: vi.fn(),
}));
const req = vi.mocked(request);
const activity = (status: string, detail: string | null = null) => ({
  id: "asr", model: "Whisper-Base", status, percent: null, detail,
});

afterEach(() => {
  vi.resetAllMocks();
  vi.useRealTimers();
});

describe("voice model readiness waiter", () => {
  it("prepares once and waits through download completion and loading", async () => {
    vi.useFakeTimers();
    req.mockResolvedValueOnce({ ready: false, activities: [activity("downloading")] })
      .mockResolvedValueOnce({ activities: [activity("loading")] })
      .mockResolvedValueOnce({ activities: [activity("ready")] });
    const waiting = vi.fn();
    const done = vi.fn();
    const promise = waitForVoiceModels(waiting, new AbortController().signal).then(done);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(done).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1_000);
    await promise;
    expect(waiting).toHaveBeenCalledWith("Waiting for Whisper-Base");
    expect(req.mock.calls.filter(([path]) => path === "/model-activities/prepare")).toHaveLength(1);
  });

  it.each(["failed", "unknown"])("rejects %s instead of releasing a waiter", async (status) => {
    req.mockResolvedValueOnce({ ready: false, activities: [activity(status, "Model unavailable")] });
    await expect(waitForVoiceModels(vi.fn(), new AbortController().signal))
      .rejects.toThrow("Model unavailable");
  });

  it("detaches a cancelled consumer without sending a cancellation request", async () => {
    vi.useFakeTimers();
    req.mockResolvedValueOnce({ ready: false, activities: [activity("downloading")] });
    const controller = new AbortController();
    const promise = waitForVoiceModels(vi.fn(), controller.signal);
    const rejection = expect(promise).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    await rejection;
    expect(req).toHaveBeenCalledTimes(1);
  });

  it("cancels immediately while the prepare response is still pending", async () => {
    req.mockReturnValueOnce(new Promise(() => {}));
    const controller = new AbortController();
    const promise = waitForVoiceModels(vi.fn(), controller.signal);
    const rejection = expect(promise).rejects.toMatchObject({ name: "AbortError" });
    controller.abort();
    await rejection;
    expect(req).toHaveBeenCalledTimes(1);
  });

  it("cancels one waiter while another consumer waits for actual readiness", async () => {
    vi.useFakeTimers();
    req.mockResolvedValueOnce({ ready: false, activities: [activity("downloading")] })
      .mockResolvedValueOnce({ ready: false, activities: [activity("downloading")] })
      .mockResolvedValueOnce({ activities: [activity("ready")] });
    const cancelled = new AbortController();
    const first = waitForVoiceModels(vi.fn(), cancelled.signal);
    const second = waitForVoiceModels(vi.fn(), new AbortController().signal);
    const rejection = expect(first).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(0);
    cancelled.abort();
    await rejection;
    await vi.advanceTimersByTimeAsync(1_000);
    await second;
    expect(req.mock.calls.filter(([path]) => path === "/model-activities")).toHaveLength(1);
  });

  it("fails explicitly if the relevant job disappears after reconnect", async () => {
    vi.useFakeTimers();
    req.mockResolvedValueOnce({ ready: false, activities: [activity("loading")] })
      .mockResolvedValueOnce({ activities: [] });
    const promise = waitForVoiceModels(vi.fn(), new AbortController().signal);
    const rejection = expect(promise).rejects.toThrow("Unknown after reconnect");
    await vi.advanceTimersByTimeAsync(1_000);
    await rejection;
  });

  it.each([
    new RequestTimeoutError("/model-activities did not answer within 10000ms"),
    new BackendUnreachableError("Could not reach the Personal Enterprise Assistant service"),
    new ApiError(503, "No reachable Lemonade."),
  ])("shows actionable readiness guidance instead of %s", async (failure) => {
    req.mockRejectedValueOnce(failure);

    await expect(waitForVoiceModels(vi.fn(), new AbortController().signal))
      .rejects.toThrow("Model status is temporarily unavailable. Check that Lemonade is running, then try again.");
  });

  it("waits for a backend recovery that completes inside the desktop deadline", async () => {
    vi.useFakeTimers();
    req.mockResolvedValueOnce({ ready: false, activities: [activity("loading")] })
      .mockImplementationOnce(() => new Promise((resolve) => {
        setTimeout(() => resolve({ activities: [activity("ready")] }), 7_500);
      }));
    const done = vi.fn();
    const promise = waitForVoiceModels(vi.fn(), new AbortController().signal).then(done);

    await vi.advanceTimersByTimeAsync(1_000);
    await vi.advanceTimersByTimeAsync(7_499);
    expect(done).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await promise;

    expect(req.mock.calls.filter(([path]) => path === "/model-activities/prepare")).toHaveLength(1);
    expect(req.mock.calls.filter(([path]) => path === "/model-activities")).toHaveLength(1);
  });
});
