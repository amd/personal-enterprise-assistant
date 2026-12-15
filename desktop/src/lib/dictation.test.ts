// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { Recorder } from "./dictation";

beforeEach(() => {
  vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:worklet"), revokeObjectURL: vi.fn() });
});
afterEach(() => vi.unstubAllGlobals());

describe("WAV recorder lifecycle", () => {
  it("stops every track when permission arrives after discard", async () => {
    const addModule = vi.fn(async () => {});
    const close = vi.fn(async () => {});
    vi.stubGlobal("AudioContext", class {
      audioWorklet = { addModule };
      close = close;
    });
    let grant!: (stream: MediaStream) => void;
    vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: vi.fn(() => new Promise<MediaStream>((resolve) => { grant = resolve; })) } });
    const recorder = new Recorder();
    const pending = recorder.start(vi.fn());
    expect(addModule).toHaveBeenCalledOnce();
    recorder.discard();
    const first = { stop: vi.fn() };
    const second = { stop: vi.fn() };
    grant({ getTracks: () => [first, second] } as unknown as MediaStream);
    await pending;
    expect(first.stop).toHaveBeenCalledOnce();
    expect(second.stop).toHaveBeenCalledOnce();
    expect(close).toHaveBeenCalledOnce();
    expect(recorder.take().size).toBe(44);
  });

  it("closes tracks and context if worklet initialization fails", async () => {
    const track = { stop: vi.fn() };
    const close = vi.fn(async () => {});
    vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: vi.fn(async () => ({ getTracks: () => [track] })) } });
    vi.stubGlobal("AudioContext", class {
      audioWorklet = { addModule: vi.fn(async () => { throw new Error("Worklet unavailable"); }) };
      close = close;
    });
    const recorder = new Recorder();
    await expect(recorder.start(vi.fn())).rejects.toThrow("Worklet unavailable");
    expect(track.stop).toHaveBeenCalledOnce();
    expect(close).toHaveBeenCalledOnce();
  });
});
