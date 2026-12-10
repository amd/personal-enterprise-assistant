// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DEMO_MODE_KEY, useDemoMode } from "./useDemoMode";

describe("useDemoMode", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("is off when nothing is stored", () => {
    const { result } = renderHook(() => useDemoMode());
    expect(result.current.enabled).toBe(false);
  });

  it("turns on and persists", () => {
    const { result } = renderHook(() => useDemoMode());
    act(() => result.current.setEnabled(true));
    expect(result.current.enabled).toBe(true);
    expect(localStorage.getItem(DEMO_MODE_KEY)).toBe("1");
  });

  it("turning off removes the key rather than storing a falsy one", () => {
    localStorage.setItem(DEMO_MODE_KEY, "1");
    const { result } = renderHook(() => useDemoMode());
    act(() => result.current.setEnabled(false));
    expect(result.current.enabled).toBe(false);
    expect(localStorage.getItem(DEMO_MODE_KEY)).toBeNull();
  });

  it("reads only the exact stored value, so a stray one stays off", () => {
    localStorage.setItem(DEMO_MODE_KEY, "true");
    const { result } = renderHook(() => useDemoMode());
    expect(result.current.enabled).toBe(false);
  });

  // The reason this hook is not a `useState`: Settings holds the switch and
  // `App` holds the panel, and only a shared store makes the second one move.
  it("a second, independent consumer sees the change", () => {
    const settings = renderHook(() => useDemoMode());
    const app = renderHook(() => useDemoMode());
    act(() => settings.result.current.setEnabled(true));
    expect(app.result.current.enabled).toBe(true);
  });

  // Storage is the sole source of truth, so with it disabled the switch is
  // inert rather than in-memory-only. That is the documented trade in
  // `useDemoMode.ts`; this pins it, so a module-level copy that outranks
  // storage would fail here instead of quietly contradicting the comment.
  it("is inert, not merely silent, when storage is unavailable", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage disabled");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("storage disabled");
    });
    const { result } = renderHook(() => useDemoMode());
    expect(result.current.enabled).toBe(false);
    act(() => result.current.setEnabled(true)); // must not raise
    expect(result.current.enabled).toBe(false);
  });
});
