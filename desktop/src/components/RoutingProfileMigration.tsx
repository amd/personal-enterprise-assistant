// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Move browser-only routing choices into the service before any view opens. */

import { useEffect, useRef } from "react";
import { useImportRoutingProfiles, useModels } from "../hooks/useApi";
import { beginProfileChange, setProfileApplying } from "../hooks/useProfileApply";
import {
  clearStoredPreferences,
  readStoredPreferences,
  type RoutingPreferences,
} from "./hero/routingPreferences";

/**
 * A hidden startup task, deliberately above Settings and Demo in the app
 * tree.  A profile selection affects the service's scheduler and CLI, so it
 * has to be imported before either surface can show a stale browser choice.
 */
export function RoutingProfileMigration() {
  const legacy = readStoredPreferences();
  return legacy ? <RoutingProfileImporter legacy={legacy} /> : null;
}

function RoutingProfileImporter({ legacy }: { legacy: RoutingPreferences }) {
  const models = useModels();
  const importer = useImportRoutingProfiles();
  const submitted = useRef(false);

  useEffect(() => {
    if (!models.data || submitted.current) return;
    const routing = models.data.routing;
    if (!routing || routing.browser_imported) return;

    // The import changes the active assignments. It shares the profile lock
    // with Settings and the demo so a click cannot race a migration that was
    // started before that surface mounted.
    if (!beginProfileChange()) return;
    submitted.current = true;
    importer.mutate(
      legacy,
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
