// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, afterEach } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { setProfileApplying, useProfileApplying } from "./useProfileApply";

afterEach(() => setProfileApplying(false));

describe("useProfileApply", () => {
  it("starts false, so a fresh window never opens with the button disabled", () => {
    expect(renderHook(() => useProfileApplying()).result.current).toBe(false);
  });

  // The point of the module-level store: the writer (`WorkerEndpoints`) and
  // the reader (`ResyncButton`) are siblings, not parent and child.
  it("notifies every consumer, not just the one that wrote", () => {
    const a = renderHook(() => useProfileApplying());
    const b = renderHook(() => useProfileApplying());

    act(() => setProfileApplying(true));

    expect(a.result.current).toBe(true);
    expect(b.result.current).toBe(true);
  });

  it("releases on the clear", () => {
    const { result } = renderHook(() => useProfileApplying());

    act(() => setProfileApplying(true));
    act(() => setProfileApplying(false));

    expect(result.current).toBe(false);
  });

  // An unmounted consumer must not keep a subscription alive -- the store
  // outlives every render, so a leaked listener accumulates for the life of
  // the window.
  it("unsubscribes on unmount", () => {
    const { unmount, result } = renderHook(() => useProfileApplying());
    unmount();

    act(() => setProfileApplying(true));

    expect(result.current).toBe(false);
  });
});
