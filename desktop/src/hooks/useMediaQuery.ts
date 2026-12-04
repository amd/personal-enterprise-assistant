// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useSyncExternalStore } from "react";

/** At this viewport width and above, the task nav puts projects in a column of
 * their own beside the tasks; below it, projects are a collapsible tree. The
 * window's floor is 1024px (`tauri.conf.json`), where two columns plus the
 * chat and the calendar do not fit. */
export const WIDE_NAV_QUERY = "(min-width: 1280px)";

/**
 * Whether a media query matches, kept current as the window resizes.
 *
 * `matchMedia` is optional-chained because jsdom does not implement it; a
 * test that wants the wide layout stubs it. A missing implementation reads as
 * "does not match", which is the narrow layout every test sees by default.
 */
export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      const list = window.matchMedia?.(query);
      list?.addEventListener?.("change", onChange);
      return () => list?.removeEventListener?.("change", onChange);
    },
    [query],
  );
  return useSyncExternalStore(subscribe, () => window.matchMedia?.(query)?.matches ?? false);
}

/** The task nav's layout: two columns when wide, a tree otherwise. `App`
 * sizes the nav's grid track from this same answer. */
export function useWideNav(): boolean {
  return useMediaQuery(WIDE_NAV_QUERY);
}
