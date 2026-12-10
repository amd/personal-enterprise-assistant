// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useSyncExternalStore } from "react";
import type { TaskSnapshot } from "../lib/upNext";

export const TASK_SELECTIONS_KEY = "cos.taskSelections";

/** Enough to cover a working day of re-starring; the stream renders fewer. */
export const MAX_SELECTIONS = 20;

/** One "this task was made the active task" moment. */
export interface TaskSelection {
  /** Unique per selection, not per task: starring A, then B, then A again is
   * three notifications, and two of them name the same task. */
  id: string;
  at: string;
  task: TaskSnapshot;
}

// A module-level store, for the same reason as `useDemoMode.ts`: the writer
// is `useCurrentTask`'s setter, owned by `App`, and the reader is the chat
// stream several subtrees away. Two `useState` copies would simply disagree.
const listeners = new Set<() => void>();

// `useSyncExternalStore` needs a stable snapshot between changes, and a fresh
// `JSON.parse` returns a new array every call -- which React reads as "changed"
// and re-renders forever. So the parse is cached against the raw string.
let cachedRaw: string | null | undefined;
let cachedValue: TaskSelection[] = [];
// Storage disabled (a Tauri webview can run that way): fall back to memory so
// a star still produces its notification for this session.
let memory: TaskSelection[] = [];
let storageWorks = true;

function read(): TaskSelection[] {
  if (!storageWorks) return memory;
  let raw: string | null;
  try {
    raw = window.localStorage.getItem(TASK_SELECTIONS_KEY);
  } catch {
    storageWorks = false;
    return memory;
  }
  if (raw === cachedRaw) return cachedValue;
  cachedRaw = raw;
  cachedValue = parse(raw);
  return cachedValue;
}

function parse(raw: string | null): TaskSelection[] {
  if (!raw) return [];
  try {
    const value: unknown = JSON.parse(raw);
    return Array.isArray(value) ? value.filter(isSelection) : [];
  } catch {
    // A corrupt entry is a lost notification history, not a broken app.
    return [];
  }
}

function isSelection(value: unknown): value is TaskSelection {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Partial<TaskSelection>;
  return (
    typeof v.id === "string" &&
    typeof v.at === "string" &&
    typeof v.task === "object" &&
    v.task !== null &&
    typeof v.task.task_key === "string" &&
    typeof v.task.title === "string"
  );
}

/** Append a selection, keeping the newest `MAX_SELECTIONS`. */
export function recordTaskSelection(task: TaskSnapshot, at: Date = new Date()): void {
  const entry: TaskSelection = {
    id: `${at.getTime()}:${task.task_key}`,
    at: at.toISOString(),
    task,
  };
  const next = [...read(), entry].slice(-MAX_SELECTIONS);
  memory = next;
  if (storageWorks) {
    try {
      window.localStorage.setItem(TASK_SELECTIONS_KEY, JSON.stringify(next));
    } catch {
      storageWorks = false;
    }
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Every recorded selection, oldest first. */
export function useTaskSelections(): TaskSelection[] {
  return useSyncExternalStore(subscribe, read);
}

/** Tests only: forget the cached parse and the in-memory fallback. */
export function resetTaskSelectionsForTests(): void {
  cachedRaw = undefined;
  cachedValue = [];
  memory = [];
  storageWorks = true;
}
