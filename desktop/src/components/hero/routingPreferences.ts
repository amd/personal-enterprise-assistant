// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ModelAssignment, ModelStatus } from "../../lib/types";
import { JOB_ORDER, PROFILE_ORDER, type ProfileId } from "./profiles";

const STORAGE_KEY = "cos.routingProfiles.v1";
type Overrides = Partial<Record<ProfileId, Record<string, string>>>;
type AssignmentWithUnresolvedChoice = ModelAssignment & {
  error?: string | null;
  pending_model?: string | null;
};

export interface RoutingPreferences {
  selected: ProfileId;
  overrides: Overrides;
}

/**
 * The browser-owned format used before routing profiles were persisted with
 * the rest of a person's settings.  It is deliberately kept narrow here: it
 * is only an import payload now, and the server decides whether each saved
 * target can still be used when that profile becomes active.
 */
export function readStoredPreferences(): RoutingPreferences | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const stored = JSON.parse(raw);
    if (!PROFILE_ORDER.includes(stored?.selected)) return null;
    const overrides: Overrides = {};
    for (const profile of PROFILE_ORDER) {
      for (const tag of JOB_ORDER) {
        const model = stored.overrides?.[profile]?.[tag];
        if (typeof model === "string" && model) (overrides[profile] ??= {})[tag] = model;
      }
    }
    return { selected: stored.selected, overrides };
  } catch {
    return null;
  }
}

/** Remove the legacy copy only after the server acknowledges its one-time import. */
export function clearStoredPreferences(): void {
  localStorage.removeItem(STORAGE_KEY);
}

/** A null target restores the build-specific local default for this job. */
export function needsChange(row: ModelAssignment, target: string | null): boolean {
  const unresolved = row as AssignmentWithUnresolvedChoice;
  // A persisted browser choice can wait for a gateway catalogue to return.
  // Choosing the inherited live target is still an intentional correction:
  // send it so the service can clear the saved pending choice and its error.
  const needsResolution = !!(unresolved.pending_model?.trim() || unresolved.error?.trim());
  if (target === null) return !!row.overridden || needsResolution;
  return row.target !== target || needsResolution;
}

export function profileChanges(id: ProfileId, prefs: RoutingPreferences, data: ModelStatus) {
  return JOB_ORDER.flatMap((tag) => {
    const row = data.assignments.find((item) => item.tag === tag);
    const target = prefs.overrides[id]?.[tag] ?? null;
    return row && needsChange(row, target) ? [{ tag, target }] : [];
  });
}

export function readPreferences(data: ModelStatus): RoutingPreferences {
  const stored = readStoredPreferences();
  if (stored) return stored;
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
