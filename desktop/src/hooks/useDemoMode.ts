// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useSyncExternalStore } from "react";

export const DEMO_MODE_KEY = "cos.demoMode";

// A module-level listener set, as in `useTextScale.ts:8`, rather than the
// `useState` of `useTheme`/`useChatsPaneCollapsed`. The difference is not
// stylistic: the switch lives in Settings and the panel it reveals is mounted
// by `App`, so two distant components must read the *same* value. `useTheme`
// gets away with local state only because its effect is a class on
// `documentElement` -- every consumer observes the change through the DOM, not
// through React. There is no such global side effect here, so two `useState`
// copies would simply disagree, and the one in `App` would never re-render.
const listeners = new Set<() => void>();

/** Absent key means off: a fresh install does not show the demo panel.
 *
 * Unlike `useChatsPaneCollapsed`, nothing writes the resolved default on first
 * mount, so "never chose" and "chose off" stay indistinguishable. That is the
 * right trade for an off-by-default flag -- there is no later default flip to
 * protect against, and an untouched install leaves no key behind. */
function stored(): boolean {
  try {
    return window.localStorage.getItem(DEMO_MODE_KEY) === "1";
  } catch {
    // A Tauri webview can run with storage disabled (`useCurrentTask.ts:33-35`
    // wraps its own reads for the same reason). Failing to the *less* visible
    // state keeps a broken store from forcing demo content onto someone.
    return false;
  }
}

/**
 * Storage is the only source of truth, which has a consequence worth stating
 * plainly: **with storage disabled this switch is inert.** `stored()` is the
 * `getSnapshot`, so a `setItem` that throws is followed by a re-read that
 * throws too, and the UI holds at off -- the notify below changes nothing.
 * `useChatsPaneCollapsed` can promise better ("the pane still moves") only
 * because its state lives in `useState` and storage is a mirror of it.
 *
 * The alternative is a module-level copy that wins over storage, and it is
 * rejected rather than unimplemented: the app declares a second window
 * (`overlay`) on the same origin, and a copy that outranks storage would make
 * this document ignore a value the other one wrote, permanently. Two sources
 * that can disagree is a worse failure than one that can be unreadable, for a
 * flag that is off by default and reveals a preview panel.
 */
export function setDemoMode(next: boolean): void {
  try {
    if (next) window.localStorage.setItem(DEMO_MODE_KEY, "1");
    else window.localStorage.removeItem(DEMO_MODE_KEY);
  } catch {
    // Nothing to recover: the re-read below will report the unchanged value.
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Whether the demo hero panel is showing. Read it anywhere; every consumer
 * sees the same value and re-renders together. */
export function useDemoMode(): { enabled: boolean; setEnabled: (next: boolean) => void } {
  return { enabled: useSyncExternalStore(subscribe, stored), setEnabled: setDemoMode };
}
