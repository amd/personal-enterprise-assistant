// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from "react";
import type { TaskRow } from "../lib/types";
import { snapshotTask } from "../lib/upNext";
import { recordTaskSelection } from "./useTaskSelections";

const STORAGE_KEY = "cos.currentTaskKey";

/**
 * Which open task the user has starred as current in the right pane's list.
 *
 * The star itself is still view state and still lives only on this machine:
 * nothing is persisted on the *task* row, because per the PRD's invariants the
 * LLM and the resync path must never write user-owned task columns.
 *
 * What the server does keep is which task a *conversation* is about (#96).
 * `POST /chat` takes an optional `focus_task_key`, and the chat's first turn
 * binds its session to that task (`chat_sessions.task_key`, a session column,
 * never rewritten). After that the session's own task is the focus and the
 * per-turn key is only a hint for unbound threads. `App` routes a star through
 * `lib/taskChat.routeStar`, so a conversation the user has spoken in is never
 * silently re-pointed at another task. (Earlier versions of this comment said
 * no server field existed; #79 added the per-turn key and #96 the binding.)
 *
 * The stored key can go stale -- the task it names may be completed
 * or dropped by a resync -- so callers get back the highest-priority
 * task from the current open list whenever the stored key does not match one.
 * That keeps the star on something real instead of leaving the chat with no
 * task at all.
 *
 * `currentTaskKey` and `focusTaskKey` differ in exactly one window, and it is
 * the window that matters most. While the open-task list is still in flight
 * there is nothing to resolve against, so `currentTaskKey` is null even when
 * a perfectly good key sits in storage -- and a message sent in those first
 * few hundred milliseconds would carry no task at all. `focusTaskKey` falls
 * back to the stored key there. It is safe to send a key that has gone stale
 * since: the server ignores one it cannot resolve to an open task.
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

  // The fallback above is computed, not stored -- persist it back only once
  // the stale key is actually replaced, so a momentarily-empty task list
  // (still loading) does not overwrite a valid stored key with null.
  useEffect(() => {
    if (storedKey && !stored && sorted.length > 0) {
      setStoredKey(sorted[0].task_key);
    }
  }, [storedKey, stored, sorted]);

  // Starring is a user action, so it -- and only it -- leaves a notification
  // in the stream (#113). The stale-key fallback above moves the star too,
  // but nobody asked for that, so it says nothing. Re-starring the task that
  // is already current is not a change and records nothing either, and nor
  // does `{ notify: false }`: opening a conversation moves the star to the
  // task that conversation is about, which is navigation, not a selection.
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

  return { currentTaskKey, focusTaskKey: currentTaskKey ?? storedKey, setCurrentTaskKey };
}
