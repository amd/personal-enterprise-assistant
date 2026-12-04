// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from "react";

function read(key: string): Set<string> {
  try {
    const raw = window.localStorage.getItem(key);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed.filter((v) => typeof v === "string") : []);
  } catch {
    return new Set();
  }
}

/**
 * Which sections of a list are collapsed, remembered across launches.
 *
 * Stores the *collapsed* ids, so a section the list has never seen -- a new
 * project, a band that just gained its first task -- starts open. Storage
 * failures degrade to in-memory state, like every other view preference here.
 */
export function useCollapsedSet(storageKey: string): {
  isCollapsed: (id: string) => boolean;
  toggle: (id: string) => void;
  expand: (ids: string[]) => void;
} {
  const [collapsed, setCollapsed] = useState(() => read(storageKey));

  const write = useCallback(
    (next: Set<string>) => {
      try {
        window.localStorage.setItem(storageKey, JSON.stringify([...next]));
      } catch {
        // Storage disabled -- the in-memory state still changes.
      }
      return next;
    },
    [storageKey],
  );

  const toggle = useCallback(
    (id: string) =>
      setCollapsed((current) => {
        const next = new Set(current);
        if (!next.delete(id)) next.add(id);
        return write(next);
      }),
    [write],
  );

  const expand = useCallback(
    (ids: string[]) =>
      setCollapsed((current) => {
        if (!ids.some((id) => current.has(id))) return current;
        const next = new Set(current);
        ids.forEach((id) => next.delete(id));
        return write(next);
      }),
    [write],
  );

  const isCollapsed = useCallback((id: string) => collapsed.has(id), [collapsed]);
  return { isCollapsed, toggle, expand };
}
