// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Move browser-only routing choices into the service before any view opens. */

import { useEffect, useRef } from "react";
import { useImportRoutingProfiles, useModels } from "../hooks/useApi";
import { beginProfileChange, setProfileApplying } from "../hooks/useProfileApply";
import {
  clearStoredPreferences,
  readStoredPreferences,
} from "./hero/routingPreferences";
import { PROFILE_ORDER } from "./hero/profiles";
import type { ModelStatus } from "../lib/types";

interface RoutingState {
  enabled: boolean;
  browser_imported?: boolean;
}

function routingState(status: ModelStatus): RoutingState | null {
  const routing = (status as ModelStatus & { routing?: RoutingState }).routing;
  return routing?.enabled ? routing : null;
}

/**
 * A hidden startup task, deliberately above Settings and Demo in the app
 * tree.  A profile selection affects the service's scheduler and CLI, so it
 * has to be imported before either surface can show a stale browser choice.
 */
export function RoutingProfileMigration() {
  const models = useModels();
  const importer = useImportRoutingProfiles();
  const submitted = useRef(false);

  useEffect(() => {
    if (!models.data || submitted.current) return;
    const routing = routingState(models.data);
    const legacy = readStoredPreferences();
    if (!routing || routing.browser_imported || !legacy) return;

    // The import changes the active assignments. It shares the profile lock
    // with Settings and the demo so a click cannot race a migration that was
    // started before that surface mounted.
    if (!beginProfileChange()) return;
    submitted.current = true;
    const overrides = Object.fromEntries(
      PROFILE_ORDER.flatMap((profile) => {
        const saved = legacy.overrides[profile];
        return saved ? [[profile, saved]] : [];
      }),
    );
    importer.mutate(
      { selected: legacy.selected, overrides },
      {
        onSuccess: () => {
          clearStoredPreferences();
          setProfileApplying(false);
        },
        onError: () => {
          // Keep the browser copy and retry only after a later successful
          // model refresh. Retrying immediately would turn an offline service
          // into a tight request loop.
          submitted.current = false;
          setProfileApplying(false);
        },
      },
    );
  }, [models.dataUpdatedAt]);

  return null;
}
