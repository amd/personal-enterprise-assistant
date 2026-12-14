// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDictation } from "./useDictation";
import { api } from "../lib/api";
import { waitForVoiceModels } from "../lib/modelActivities";

const audio = vi.hoisted(() => ({
  start: vi.fn(),
  stop: vi.fn(),
  discard: vi.fn(),
  take: vi.fn(() => new Blob(["audio"])),
}));
vi.mock("../lib/dictation", () => ({
  Recorder: class {
    start = audio.start;
    stop = audio.stop;
    discard = audio.discard;
    take = audio.take;
  },
}));
vi.mock("../lib/modelActivities", () => ({ waitForVoiceModels: vi.fn() }));
vi.mock("../lib/api", () => ({ api: { transcribe: vi.fn() } }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const transcript = { text: "Dictated.", transcript: "dictated", ms: 10 };

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  vi.mocked(waitForVoiceModels).mockResolvedValue();
  audio.start.mockResolvedValue(undefined);
  vi.mocked(api.transcribe).mockResolvedValue(transcript);
});

function setup() {
  const insert = vi.fn();
  const hook = renderHook(({ id }) => useDictation(id, insert), { initialProps: { id: "one" } });
  return { ...hook, insert };
}
async function toggle(result: ReturnType<typeof setup>["result"]) {
  await act(async () => { await result.current.toggle(); });
}

describe("composer-owned dictation", () => {
  it("records then uploads exactly once despite repeated activation", async () => {
    const pending = deferred<typeof transcript>();
    vi.mocked(api.transcribe).mockReturnValue(pending.promise);
    const { result, insert } = setup();
    await toggle(result);
    expect(result.current.status).toBe("recording");
    act(() => { void result.current.toggle(); void result.current.toggle(); });
    expect(audio.stop).toHaveBeenCalledTimes(1);
    expect(api.transcribe).toHaveBeenCalledTimes(1);
    await act(async () => { pending.resolve(transcript); });
    expect(insert).toHaveBeenCalledExactlyOnceWith("Dictated.");
    expect(audio.discard).toHaveBeenCalled();
  });

  it("waits without capture and detaches cancellation from shared model preparation", async () => {
    const ready = deferred<void>();
    let signal!: AbortSignal;
    vi.mocked(waitForVoiceModels).mockImplementation((waiting, abort) => {
      waiting("Waiting for Whisper-Base");
      signal = abort!;
      return ready.promise;
    });
    const { result } = setup();
    act(() => { void result.current.toggle(); });
    expect(result.current.message).toBe("Waiting for Whisper-Base");
    expect(audio.start).not.toHaveBeenCalled();
    await toggle(result);
    expect(signal.aborted).toBe(true);
    await act(async () => { ready.resolve(); });
    expect(audio.start).not.toHaveBeenCalled();
  });

  it("reports unavailable model status without opening the microphone", async () => {
    vi.mocked(waitForVoiceModels).mockRejectedValueOnce(
      new Error("Model status is temporarily unavailable. Check that Lemonade is running, then try again."),
    );
    const { result } = setup();

    await toggle(result);

    expect(result.current.status).toBe("error");
    expect(result.current.message).toBe(
      "Model status is temporarily unavailable. Check that Lemonade is running, then try again.",
    );
    expect(audio.start).not.toHaveBeenCalled();
  });

  it("shows ready instead of starting background capture when preparation finishes", async () => {
    const ready = deferred<void>();
    vi.mocked(waitForVoiceModels).mockReturnValue(ready.promise);
    const { result } = setup();
    act(() => { void result.current.toggle(); });
    vi.mocked(document.hasFocus).mockReturnValue(false);
    await act(async () => { ready.resolve(); });
    expect(result.current.status).toBe("ready");
    expect(audio.start).not.toHaveBeenCalled();
  });

  it("does not start behind a modal that has taken the composer out of the foreground", async () => {
    const ready = deferred<void>();
    vi.mocked(waitForVoiceModels).mockReturnValue(ready.promise);
    const { result } = setup();
    act(() => { void result.current.toggle(); });
    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    document.body.append(dialog);
    try {
      await act(async () => { ready.resolve(); });
      expect(result.current.status).toBe("ready");
      expect(audio.start).not.toHaveBeenCalled();
    } finally {
      dialog.remove();
    }
  });

  it("discards a permission grant arriving after cancellation", async () => {
    const permission = deferred<void>();
    audio.start.mockReturnValue(permission.promise);
    const { result, insert } = setup();
    act(() => { void result.current.toggle(); });
    await act(async () => {});
    act(() => { result.current.cancel(); });
    await act(async () => { permission.resolve(); });
    expect(audio.discard).toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
    expect(api.transcribe).not.toHaveBeenCalled();
    expect(insert).not.toHaveBeenCalled();
  });

  it("cancels a pending microphone grant if the main window loses focus", async () => {
    const permission = deferred<void>();
    audio.start.mockReturnValue(permission.promise);
    const { result } = setup();
    act(() => { void result.current.toggle(); });
    await act(async () => {});
    act(() => { window.dispatchEvent(new Event("blur")); });
    await act(async () => { permission.resolve(); });
    expect(audio.discard).toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
    expect(api.transcribe).not.toHaveBeenCalled();
  });

  it.each(["navigation", "unmount", "cancel"])("suppresses late delivery after %s", async (action) => {
    const pending = deferred<typeof transcript>();
    vi.mocked(api.transcribe).mockReturnValue(pending.promise);
    const { result, rerender, unmount, insert } = setup();
    await toggle(result);
    act(() => { void result.current.toggle(); });
    if (action === "navigation") rerender({ id: "two" });
    else if (action === "unmount") unmount();
    else act(() => { result.current.cancel(); });
    if (action === "cancel") expect(result.current.message).toContain("may still finish");
    await act(async () => { pending.resolve(transcript); });
    expect(insert).not.toHaveBeenCalled();
    expect(audio.discard).toHaveBeenCalled();
  });

  it("keeps failed audio for retry without reopening the microphone", async () => {
    vi.mocked(api.transcribe).mockRejectedValueOnce(new Error("ASR unavailable"));
    const { result, insert } = setup();
    await toggle(result);
    await toggle(result);
    expect(result.current.message).toContain("ASR unavailable");
    expect(result.current.canRetry).toBe(true);
    expect(insert).not.toHaveBeenCalled();
    await act(async () => { await result.current.retry(); });
    expect(api.transcribe).toHaveBeenCalledTimes(2);
    expect(audio.start).toHaveBeenCalledTimes(1);
    expect(insert).toHaveBeenCalledExactlyOnceWith("Dictated.");
  });

  it("reports microphone denial and never uploads", async () => {
    audio.start.mockRejectedValueOnce(new DOMException("Permission denied", "NotAllowedError"));
    const { result } = setup();
    await toggle(result);
    expect(result.current.status).toBe("error");
    expect(result.current.message).toMatch(/microphone/i);
    expect(api.transcribe).not.toHaveBeenCalled();
  });

  it("rejects empty results without editing the draft", async () => {
    vi.mocked(api.transcribe).mockResolvedValue({ ...transcript, text: "  " });
    const { result, insert } = setup();
    await toggle(result);
    await toggle(result);
    expect(result.current.status).toBe("error");
    expect(insert).not.toHaveBeenCalled();
  });
});
