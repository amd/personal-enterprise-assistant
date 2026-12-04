// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { CHATS_PANE_COLLAPSED_KEY, useChatsPaneCollapsed } from "./useChatsPaneCollapsed";
import { setDemoMode } from "./useDemoMode";

// `test/setup.ts` clears `localStorage` after every test, and it does so by
// calling through `Storage.prototype`. The throwing tests below patch that
// prototype, so the restore has to happen first or the clear itself throws for
// the rest of the file. Vitest runs `afterEach` hooks in reverse registration
// order, and this file registers after the setup file, so this one wins.
afterEach(() => {
  vi.restoreAllMocks();
});

describe("useChatsPaneCollapsed", () => {
  it("starts expanded when nothing is stored", () => {
    const { result } = renderHook(() => useChatsPaneCollapsed());

    expect(result.current.collapsed).toBe(false);
  });

  it("starts collapsed when the stored value says so", () => {
    // Written before the render on purpose: the initializer is lazy and reads
    // exactly once, so a value set afterwards would never be seen.
    window.localStorage.setItem(CHATS_PANE_COLLAPSED_KEY, "1");

    const { result } = renderHook(() => useChatsPaneCollapsed());

    expect(result.current.collapsed).toBe(true);
  });

  it("writes the resolved value on first mount, so an absent key means 'fresh install'", () => {
    renderHook(() => useChatsPaneCollapsed());

    expect(window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY)).toBe("0");
  });

  it("toggling from expanded collapses and persists '1'", () => {
    const { result } = renderHook(() => useChatsPaneCollapsed());

    act(() => result.current.toggle());

    // Both halves: a toggle that persists but never re-renders is a pane that
    // does not move until the next launch.
    expect(window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY)).toBe("1");
    expect(result.current.collapsed).toBe(true);
  });

  it("toggling from collapsed expands and persists '0'", () => {
    window.localStorage.setItem(CHATS_PANE_COLLAPSED_KEY, "1");
    const { result } = renderHook(() => useChatsPaneCollapsed());

    act(() => result.current.toggle());

    // Kept alongside the test above rather than folded into it: "1" means
    // collapsed and an absent key means EXPANDED, which is exactly the thing
    // that gets written backwards. (It used to be stated as an inversion of
    // `AgentActivity`'s key; #112 deleted that band, so the comparison is
    // gone and the hazard is not.)
    expect(window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY)).toBe("0");
    expect(result.current.collapsed).toBe(false);
  });

  it("leaves storage agreeing with the screen after two toggles in one cycle", () => {
    const { result } = renderHook(() => useChatsPaneCollapsed());

    act(() => {
      result.current.toggle();
      result.current.toggle();
    });

    // A `toggle` that wrote from its own closure would flip the state twice
    // and write the same value twice, leaving storage asserting the opposite
    // of what is rendered.
    expect(result.current.collapsed).toBe(false);
    expect(window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY)).toBe("0");
  });

  it("falls back to expanded when storage cannot be read", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });

    const { result } = renderHook(() => useChatsPaneCollapsed());

    expect(result.current.collapsed).toBe(false);
  });

  it("still toggles in memory when storage cannot be written", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("denied");
    });

    const { result } = renderHook(() => useChatsPaneCollapsed());
    act(() => result.current.toggle());

    expect(result.current.collapsed).toBe(true);
  });

  it("remembers the choice across a remount", () => {
    const first = renderHook(() => useChatsPaneCollapsed());
    act(() => first.result.current.toggle());
    const chosen = first.result.current.collapsed;
    first.unmount();

    const second = renderHook(() => useChatsPaneCollapsed());

    // This is what "persists across restart" means -- a fresh mount reading
    // what the previous one left behind.
    expect(second.result.current.collapsed).toBe(chosen);
  });
});

describe("demo mode", () => {
  afterEach(() => act(() => setDemoMode(false)));

  it("collapses the pane while demo is on, without recording it", () => {
    const { result } = renderHook(() => useChatsPaneCollapsed());
    expect(result.current.collapsed).toBe(false);

    act(() => setDemoMode(true));

    expect(result.current.collapsed).toBe(true);
    expect(window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY)).toBe("0");
  });

  it("gives the pane back, expanded, when demo goes off again", () => {
    // The whole point of overriding the returned value rather than writing
    // it: a demo must not look like the user collapsing the pane by hand.
    const { result } = renderHook(() => useChatsPaneCollapsed());
    act(() => setDemoMode(true));
    act(() => setDemoMode(false));

    expect(result.current.collapsed).toBe(false);
    expect(window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY)).toBe("0");
  });

  it("keeps a hand-collapsed pane collapsed after demo ends", () => {
    const { result } = renderHook(() => useChatsPaneCollapsed());
    act(() => result.current.toggle());
    act(() => setDemoMode(true));
    act(() => setDemoMode(false));

    expect(result.current.collapsed).toBe(true);
  });

  it("records a toggle made during a demo, and applies it afterwards", () => {
    const { result } = renderHook(() => useChatsPaneCollapsed());
    act(() => setDemoMode(true));
    act(() => result.current.toggle());

    expect(result.current.collapsed).toBe(true); // demo still holds the pane
    act(() => setDemoMode(false));
    expect(result.current.collapsed).toBe(true); // now the user's own choice
  });
});
