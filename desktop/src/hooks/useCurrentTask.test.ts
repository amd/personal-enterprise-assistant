// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, beforeEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { useCurrentTask } from "./useCurrentTask";
import { resetTaskSelectionsForTests, useTaskSelections } from "./useTaskSelections";
import type { TaskRow } from "../lib/types";

const STORAGE_KEY = "cos.currentTaskKey";

/**
 * The first-load window, where the star is real but the task list is not.
 *
 * `currentTaskKey` is resolved against the open list, so it is `null` for as
 * long as that query is in flight -- a second or two on every cold open, and
 * longer on a slow backend. Sending `""` through that window would make the
 * very first question of a session the one that silently loses its subject,
 * which is exactly when the user is most likely to ask one.
 *
 * `focusTaskKey` is the value the wire wants: the resolved key when there is
 * one, the key `localStorage` still holds when there is not. It is allowed to
 * be stale -- the server drops a key it does not recognise -- and that is the
 * trade this field exists to make. A null answer is never better than a stale
 * one here, because a stale one costs nothing and a null one loses the turn.
 */
function task(key: string, priority: number): TaskRow {
  return {
    task_key: key,
    priority,
    status: "open",
    title: `Title ${key}`,
    intent: "reply",
    context: null,
  } as unknown as TaskRow;
}

const TASKS = [task("k-low", 10), task("k-high", 90)];

function selections() {
  return renderHook(() => useTaskSelections()).result.current;
}

beforeEach(() => {
  window.localStorage.clear();
  resetTaskSelectionsForTests();
});

describe("useCurrentTask", () => {
  it("falls back to the stored key while the open list is still loading", () => {
    window.localStorage.setItem(STORAGE_KEY, "k-stored");

    const { result } = renderHook(() => useCurrentTask([]));

    expect(result.current.currentTaskKey).toBeNull();
    expect(result.current.focusTaskKey).toBe("k-stored");
  });

  it("is null only when nothing has ever been starred", () => {
    const { result } = renderHook(() => useCurrentTask([]));

    expect(result.current.focusTaskKey).toBeNull();
  });

  it("agrees with the resolved key once the list has arrived", () => {
    window.localStorage.setItem(STORAGE_KEY, "k-low");

    const { result } = renderHook(() => useCurrentTask(TASKS));

    expect(result.current.currentTaskKey).toBe("k-low");
    expect(result.current.focusTaskKey).toBe("k-low");
  });

  it("still falls back to the highest-priority task when the stored key is stale", () => {
    // Unchanged behaviour, pinned here because `focusTaskKey` must not
    // reintroduce the stale key the resolution step just discarded.
    window.localStorage.setItem(STORAGE_KEY, "k-gone");

    const { result } = renderHook(() => useCurrentTask(TASKS));

    expect(result.current.currentTaskKey).toBe("k-high");
    expect(result.current.focusTaskKey).toBe("k-high");
  });

  it("moves both keys when the user stars something else", () => {
    const { result } = renderHook(() => useCurrentTask(TASKS));
    expect(result.current.currentTaskKey).toBe("k-high");

    act(() => result.current.setCurrentTaskKey("k-low"));

    expect(result.current.currentTaskKey).toBe("k-low");
    expect(result.current.focusTaskKey).toBe("k-low");
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe("k-low");
  });
});

// Starring leaves a notification in the stream (#113); only a user's change
// of star may do so, or the stream fills with moves nobody made.
describe("useCurrentTask selections", () => {
  it("records one selection, with the task's title, when a different task is starred", () => {
    const { result } = renderHook(() => useCurrentTask(TASKS));

    act(() => result.current.setCurrentTaskKey("k-low"));

    const recorded = selections();
    expect(recorded).toHaveLength(1);
    expect(recorded[0].task.task_key).toBe("k-low");
    expect(recorded[0].task.title).toBe("Title k-low");
  });

  it("records nothing when the already-current task is starred again", () => {
    const { result } = renderHook(() => useCurrentTask(TASKS));
    expect(result.current.currentTaskKey).toBe("k-high");

    act(() => result.current.setCurrentTaskKey("k-high"));

    expect(selections()).toEqual([]);
  });

  it("records nothing when a stale stored key falls back on its own", () => {
    // The star moves to k-high here, but no one moved it.
    window.localStorage.setItem(STORAGE_KEY, "k-gone");

    const { result } = renderHook(() => useCurrentTask(TASKS));

    expect(result.current.currentTaskKey).toBe("k-high");
    expect(selections()).toEqual([]);
  });
});
