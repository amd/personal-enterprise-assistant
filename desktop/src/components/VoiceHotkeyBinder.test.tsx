// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { VoiceHotkeyBinder } from "./VoiceHotkeyBinder";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useVoiceConfig } from "../hooks/useApi";
import { DICTATION_ACTION, HOTKEY_EVENT } from "../lib/voiceEvents";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn() }));
vi.mock("../hooks/useApi", () => ({ useVoiceConfig: vi.fn() }));
const raise = vi.hoisted(() => vi.fn());
vi.mock("../hooks/useAlerts", () => ({ useAlerts: () => ({ raise }) }));

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(invoke).mockResolvedValue(undefined);
  vi.mocked(listen).mockResolvedValue(vi.fn());
  vi.mocked(useVoiceConfig).mockReturnValue({
    data: { enabled: true, hotkey: "Ctrl+Shift+Space" },
  } as ReturnType<typeof useVoiceConfig>);
});

describe("the persisted composer shortcut", () => {
  it("binds the persisted key and forwards activation to the composer action", async () => {
    const action = vi.fn();
    window.addEventListener(DICTATION_ACTION, action);
    const { unmount } = render(<VoiceHotkeyBinder />);
    await act(async () => {});
    expect(invoke).toHaveBeenCalledWith("rebind_hotkey", { accelerator: "Ctrl+Shift+Space" });
    expect(listen).toHaveBeenCalledWith(HOTKEY_EVENT, expect.any(Function));
    const handler = vi.mocked(listen).mock.calls[0][1];
    act(() => { handler({} as Parameters<typeof handler>[0]); });
    expect(action).toHaveBeenCalledTimes(1);
    unmount();
    window.removeEventListener(DICTATION_ACTION, action);
  });

  it("registers no shortcut when disabled", async () => {
    vi.mocked(useVoiceConfig).mockReturnValue({
      data: { enabled: false, hotkey: "Ctrl+Shift+Space" },
    } as ReturnType<typeof useVoiceConfig>);
    render(<VoiceHotkeyBinder />);
    await act(async () => {});
    expect(invoke).toHaveBeenCalledWith("rebind_hotkey", { accelerator: "" });
  });

  it("surfaces registration failures instead of silently logging", async () => {
    vi.mocked(invoke).mockRejectedValue(new Error("Shortcut already registered"));
    render(<VoiceHotkeyBinder />);
    await act(async () => {});
    expect(raise).toHaveBeenCalledWith(expect.objectContaining({
      tone: "error",
      message: "Could not bind the dictation shortcut.",
      detail: "Error: Shortcut already registered",
    }));
  });

  it("releases a native listener that resolves after unmount", async () => {
    let resolve!: (unlisten: () => void) => void;
    vi.mocked(listen).mockReturnValue(new Promise((done) => { resolve = done; }));
    const { unmount } = render(<VoiceHotkeyBinder />);
    unmount();
    const unlisten = vi.fn();
    await act(async () => { resolve(unlisten); });
    expect(unlisten).toHaveBeenCalledOnce();
  });
});
