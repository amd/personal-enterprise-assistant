// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ModelAssignment, ModelStatus } from "../../lib/types";
import { JOB_ORDER, PROFILE_ORDER, type ProfileId } from "./profiles";

const STORAGE_KEY = "cos.routingProfiles.v1";
type Overrides = Partial<Record<ProfileId, Record<string, string>>>;

export interface RoutingPreferences {
  selected: ProfileId;
  overrides: Overrides;
}

/** A null target restores the build-specific local default for this job. */
export function needsChange(row: ModelAssignment, target: string | null): boolean {
  if (target === null) return !!row.overridden;
  return row.target !== target;
}

export function profileChanges(id: ProfileId, prefs: RoutingPreferences, data: ModelStatus) {
  return JOB_ORDER.flatMap((tag) => {
    const row = data.assignments.find((item) => item.tag === tag);
    const target = prefs.overrides[id]?.[tag] ?? null;
    return row && needsChange(row, target) ? [{ tag, target }] : [];
  });
}

export function readPreferences(data: ModelStatus): RoutingPreferences {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const stored = JSON.parse(raw);
      if (PROFILE_ORDER.includes(stored?.selected)) {
        const overrides: Overrides = {};
        for (const profile of PROFILE_ORDER) {
          for (const tag of JOB_ORDER) {
            const model = stored.overrides?.[profile]?.[tag];
            if (typeof model === "string" && model) (overrides[profile] ??= {})[tag] = model;
          }
        }
        return { selected: stored.selected, overrides };
      }
    }
  } catch {
    // Malformed or unavailable storage: derive the initial state from what the backend serves.
  }
  const selected = "balanced";
  const overrides: Overrides = {};
  for (const row of data.assignments) {
    if (row.overridden && JOB_ORDER.includes(row.tag)) {
      (overrides[selected] ??= {})[row.tag] = row.target;
    }
  }
  return { selected, overrides };
}

export function savePreferences(prefs: RoutingPreferences) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
}
