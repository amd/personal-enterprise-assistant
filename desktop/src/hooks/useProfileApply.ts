// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useSyncExternalStore } from "react";

/**
 * Whether a hero routing-profile apply is in flight, readable from anywhere.
 *
 * `WorkerEndpoints` already tracks this in its own `useState` for the segment
 * spinner, and that copy cannot be reused: the Sync button lives in
 * `ChatView`'s header, a sibling of the hero panel rather than a descendant,
 * so no prop can reach it. A module-level store is the same shape
 * `useDemoMode` uses and for the same reason -- two distant components must
 * read one value.
 *
 * **Deliberately in-memory, with no storage mirror.** `useDemoMode` persists
 * because it is a user preference; this is a liveness flag for an operation
 * that cannot survive a reload. Writing it to storage would let a window
 * closed mid-apply come back with the Sync button disabled and nothing left
 * running to re-enable it.
 */
let applying = false;
const listeners = new Set<() => void>();

/** Mark a profile apply started or finished. `WorkerEndpoints.applyProfile`
 * is the only writer, and it clears in a `finally`, so a refused tag or a
 * thrown request still releases the button. */
export function setProfileApplying(next: boolean): void {
  if (applying === next) return;
  applying = next;
  listeners.forEach((listener) => listener());
}

/** Synchronous guard shared by Settings, the demo, and individual job edits. */
export function beginProfileChange(): boolean {
  if (applying) return false;
  setProfileApplying(true);
  return true;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function snapshot(): boolean {
  return applying;
}

/** True while the hero's profile switch is still moving jobs between
 * endpoints. A sync started in that window would run against a half-applied
 * routing table -- some tags on the old endpoint, some on the new. */
export function useProfileApplying(): boolean {
  return useSyncExternalStore(subscribe, snapshot);
}
