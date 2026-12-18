// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from "react";
import type { TaskRow } from "../lib/types";
import { snapshotTask } from "../lib/upNext";
import { recordTaskSelection } from "./useTaskSelections";

const STORAGE_KEY = "cos.currentTaskKey";

/**
 * Which open task the user selected as the focus for the current chat.
 *
 * A selected task is local view state. It is sent as a hint on a chat turn,
 * while the conversation itself can continue across projects. The stored key
 * can go stale after completion or a resync, so the board falls back to the
 * highest-priority open task for display.
 *
 * `currentTaskKey` may fall back to the highest-priority open task so the
 * board has a useful selection. `focusTaskKey` only carries a stored task the
 * user selected. A passive board fallback must not turn an ambiguous chat
 * request into an edit of that task.
 *
 * `localStorage` access is wrapped in try/catch: a Tauri webview can run with
 * storage disabled, and this must degrade to in-memory state rather than
 * crash the app.
 */
export function useCurrentTask(openTasks: TaskRow[]) {
  const [storedKey, setStoredKey] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(STORAGE_KEY);
    } catch {
      return null;
    }
  });

  const sorted = [...openTasks].sort((a, b) => b.priority - a.priority);
  const stored = sorted.find((t) => t.task_key === storedKey);
  const currentTaskKey = stored?.task_key ?? sorted[0]?.task_key ?? null;

  // A user action may leave a notification in the stream. Navigation through
  // the task list passes `notify: false` and remains silent.
  const setCurrentTaskKey = useCallback(
    (key: string, opts: { notify?: boolean } = {}) => {
      setStoredKey(key);
      try {
        window.localStorage.setItem(STORAGE_KEY, key);
      } catch {
        // Storage disabled -- state above still updates in-memory.
      }
      if (key === currentTaskKey || opts.notify === false) return;
      const task = openTasks.find((t) => t.task_key === key);
      if (task) recordTaskSelection(snapshotTask(task));
    },
    [currentTaskKey, openTasks],
  );

  return {
    currentTaskKey,
    focusTaskKey: stored?.task_key ?? (sorted.length === 0 ? storedKey : null),
    setCurrentTaskKey,
  };
}
