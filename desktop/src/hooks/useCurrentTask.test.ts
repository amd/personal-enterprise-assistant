// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useCurrentTask } from "./useCurrentTask";
import type { TaskRow } from "../lib/types";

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

beforeEach(() => {
  window.localStorage.clear();
});

describe("useCurrentTask", () => {
  it("starts unselected even when a previous session stored a task", () => {
    window.localStorage.setItem("cos.currentTaskKey", "k-high");

    const { result } = renderHook(() => useCurrentTask(TASKS));

    expect(result.current.currentTaskKey).toBeNull();
  });

  it("shows only a task explicitly selected in this session", () => {
    const { result } = renderHook(() => useCurrentTask(TASKS));

    act(() => result.current.setCurrentTaskKey("k-low"));

    expect(result.current.currentTaskKey).toBe("k-low");
    expect(window.localStorage.getItem("cos.currentTaskKey")).toBeNull();
  });

  it("clears the selection when the selected task is no longer open", () => {
    const { result, rerender } = renderHook(
      ({ tasks }: { tasks: TaskRow[] }) => useCurrentTask(tasks),
      { initialProps: { tasks: TASKS } },
    );
    act(() => result.current.setCurrentTaskKey("k-low"));

    rerender({ tasks: [TASKS[1]] });

    expect(result.current.currentTaskKey).toBeNull();
  });
});
