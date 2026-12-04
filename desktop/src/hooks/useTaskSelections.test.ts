// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, beforeEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import {
  MAX_SELECTIONS,
  TASK_SELECTIONS_KEY,
  recordTaskSelection,
  resetTaskSelectionsForTests,
  useTaskSelections,
} from "./useTaskSelections";
import type { TaskSnapshot } from "../lib/upNext";

function snap(key: string): TaskSnapshot {
  return { task_key: key, title: `Task ${key}`, intent: "reply", author: "", source: "" };
}

function stored(): unknown {
  return JSON.parse(window.localStorage.getItem(TASK_SELECTIONS_KEY) ?? "null");
}

beforeEach(() => {
  // The store caches its parse at module level; without this, one test's
  // selections leak into the next even though setup clears localStorage.
  resetTaskSelectionsForTests();
});

describe("recordTaskSelection", () => {
  it("appends oldest-first and persists as JSON", () => {
    recordTaskSelection(snap("a"), new Date("2026-10-07T09:00:00Z"));
    recordTaskSelection(snap("b"), new Date("2026-10-07T09:05:00Z"));

    const value = stored() as { task: TaskSnapshot; at: string }[];
    expect(value.map((s) => s.task.task_key)).toEqual(["a", "b"]);
    expect(value[0].at).toBe("2026-10-07T09:00:00.000Z");
  });

  it("keeps only the newest MAX_SELECTIONS", () => {
    for (let i = 0; i < MAX_SELECTIONS + 3; i++) {
      recordTaskSelection(snap(`k${i}`), new Date(Date.UTC(2026, 9, 7, 9, i)));
    }

    const keys = (stored() as { task: TaskSnapshot }[]).map((s) => s.task.task_key);
    expect(keys).toHaveLength(MAX_SELECTIONS);
    expect(keys[0]).toBe("k3");
    expect(keys[keys.length - 1]).toBe(`k${MAX_SELECTIONS + 2}`);
  });
});

describe("useTaskSelections", () => {
  it("reads corrupt storage as an empty history rather than throwing", () => {
    window.localStorage.setItem(TASK_SELECTIONS_KEY, "{not json");

    const { result } = renderHook(() => useTaskSelections());

    expect(result.current).toEqual([]);
  });

  it("re-renders when a selection is recorded elsewhere", () => {
    // The writer (`useCurrentTask`) and the reader (the stream) live in
    // different subtrees, so the store must push, not wait to be re-read.
    const { result } = renderHook(() => useTaskSelections());
    expect(result.current).toEqual([]);

    act(() => recordTaskSelection(snap("a")));

    expect(result.current.map((s) => s.task.task_key)).toEqual(["a"]);
  });

  it("returns the same array across renders when nothing changed", () => {
    // `useSyncExternalStore` treats a new reference as a change; a fresh
    // parse per read would re-render forever.
    recordTaskSelection(snap("a"));
    const { result, rerender } = renderHook(() => useTaskSelections());
    const first = result.current;

    rerender();

    expect(result.current).toBe(first);
  });
});
