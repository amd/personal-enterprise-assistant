// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const invoke = vi.fn();
vi.mock("@tauri-apps/api/core", () => ({ invoke: (...args: unknown[]) => invoke(...args) }));

import { TEXT_SCALE_KEY, useTextScale, useTextScaleShortcuts } from "./useTextScale";

function press(key: string, init: KeyboardEventInit = { ctrlKey: true }): void {
  act(() => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key, ...init }));
  });
}

describe("useTextScale", () => {
  beforeEach(() => {
    localStorage.clear();
    invoke.mockReset();
    invoke.mockResolvedValue(undefined);
  });

  it("defaults to 100%, which leaves Windows in charge", () => {
    renderHook(() => useTextScaleShortcuts());
    const { result } = renderHook(() => useTextScale());
    expect(result.current.percent).toBe(100);
    expect(invoke).toHaveBeenCalledWith("apply_text_scale", { percent: 100 });
  });

  it("applies and persists a larger size", () => {
    const { result } = renderHook(() => useTextScale());
    act(() => result.current.setPercent(125));
    expect(result.current.percent).toBe(125);
    expect(localStorage.getItem(TEXT_SCALE_KEY)).toBe("125");
    expect(invoke).toHaveBeenLastCalledWith("apply_text_scale", { percent: 125 });
  });

  it("going back to 100% removes the key instead of storing it", () => {
    localStorage.setItem(TEXT_SCALE_KEY, "125");
    const { result } = renderHook(() => useTextScale());
    act(() => result.current.setPercent(100));
    expect(localStorage.getItem(TEXT_SCALE_KEY)).toBeNull();
  });

  it("ignores a stored value that is not an offered size", () => {
    localStorage.setItem(TEXT_SCALE_KEY, "999");
    const { result } = renderHook(() => useTextScale());
    expect(result.current.percent).toBe(100);
  });

  it("Ctrl +/- step through the sizes, and the Settings view sees it", () => {
    renderHook(() => useTextScaleShortcuts());
    const { result } = renderHook(() => useTextScale());
    press("=");
    expect(result.current.percent).toBe(110);
    press("+");
    expect(result.current.percent).toBe(125);
    press("-");
    expect(result.current.percent).toBe(110);
  });

  it("Ctrl 0 resets, and the ends of the range do not wrap", () => {
    renderHook(() => useTextScaleShortcuts());
    const { result } = renderHook(() => useTextScale());
    press("-");
    expect(result.current.percent).toBe(100);
    press("=");
    press("0");
    expect(result.current.percent).toBe(100);
    expect(localStorage.getItem(TEXT_SCALE_KEY)).toBeNull();
  });

  it("ignores the keys without Ctrl", () => {
    renderHook(() => useTextScaleShortcuts());
    const { result } = renderHook(() => useTextScale());
    press("=", {});
    expect(result.current.percent).toBe(100);
  });
});
