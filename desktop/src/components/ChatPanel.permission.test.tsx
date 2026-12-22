// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatPanel } from "./ChatPanel";
import { api } from "../lib/api";
import { renderWithClient } from "../test/renderWithClient";

vi.mock("../lib/modelActivities", () => ({
  waitForVoiceModels: vi.fn(async () => {}),
  waitForModels: vi.fn(async () => {}),
}));
vi.mock("../hooks/useApi", async (importOriginal) => ({
  ...await importOriginal<typeof import("../hooks/useApi")>(),
  useVoiceConfig: () => ({ data: { enabled: true } }),
}));
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, transcribe: vi.fn() } };
});

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:worklet"), revokeObjectURL: vi.fn() });
  vi.stubGlobal("AudioContext", class {
    audioWorklet = { addModule: async () => {} };
    close = vi.fn();
  });
  vi.stubGlobal("AudioWorkletNode", vi.fn());
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function pendingPermission() {
  let grant!: (stream: MediaStream) => void;
  const getUserMedia = vi.fn(() => new Promise<MediaStream>((resolve) => { grant = resolve; }));
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  const rendered = renderWithClient(
    <ChatPanel
      threadId="one" onThreadStarted={vi.fn()} onThreadClaimed={vi.fn()}
      prefill="" onPrefillConsumed={vi.fn()} focusTaskKey={null}
      live={[]} setLive={vi.fn()} sending={false} setSending={vi.fn()}
      error={null} setError={vi.fn()} onSent={vi.fn()}
      claimTail={() => 1} ownsTail={() => true}
    />,
  );
  const input = screen.getByPlaceholderText(/Chat about your tasks/) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: "Keep draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Start dictation" }));
  await act(async () => {});
  expect(getUserMedia).toHaveBeenCalledOnce();
  const track = { stop: vi.fn() };
  const lateGrant = async () => {
    await act(async () => { grant({ getTracks: () => [track] } as unknown as MediaStream); });
    expect(track.stop).toHaveBeenCalledOnce();
    expect(AudioWorkletNode).not.toHaveBeenCalled();
    expect(api.transcribe).not.toHaveBeenCalled();
  };
  return { ...rendered, input, lateGrant };
}

describe("bounded microphone permission", () => {
  it("reports an actionable timeout inline and releases a late permission grant", async () => {
    const { input, lateGrant } = await pendingPermission();
    await act(async () => { await vi.advanceTimersByTimeAsync(8_000); });
    expect(screen.getByRole("alert").textContent).toMatch(/microphone.*Windows/i);
    expect(input.value).toBe("Keep draft");
    expect(vi.getTimerCount()).toBe(0);
    await lateGrant();
  });

  it.each(["cancel", "unmount"])("clears the device-open timer on %s and releases a late grant", async (action) => {
    const { unmount, lateGrant } = await pendingPermission();
    if (action === "unmount") unmount();
    else fireEvent.keyDown(window, { key: "Escape" });
    await act(async () => {});
    expect(vi.getTimerCount()).toBe(0);
    await lateGrant();
  });
});
