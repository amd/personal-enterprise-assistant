// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, useState } from "react";
import { ArrowsClockwise } from "@phosphor-icons/react";
import { useQueryClient } from "@tanstack/react-query";
import { keys, useServiceStatus } from "../hooks/useApi";
import { api } from "../lib/api";
import { Button } from "./ui/Button";
import { ErrorBanner } from "./ui/ErrorBanner";

const FIRST_SYNC_HOURS = 8;

/**
 * Whether this install is still waiting for the user to start its first sync.
 *
 * `false` until `/status` has answered: offering the action over a status not
 * yet received would flash it at every existing install on launch.
 */
export function useFirstSyncPending(): boolean {
  const { data } = useServiceStatus();
  return data?.first_sync_started === false;
}

/**
 * "Start first sync" -- the one way a fresh install begins syncing (#168).
 *
 * The scheduler does nothing until the user has started a sync, so that
 * onboarding is never raced by a run over half-connected accounts. This is
 * the deliberate start. `POST /sync` sets the server's flag before it
 * answers, so re-reading `/status` afterwards is what makes this disappear.
 *
 * Renders nothing once the flag is set (or before `/status` has answered).
 */
export function StartFirstSync({ onStarted }: { onStarted?: () => void }) {
  const descriptionId = useId();
  const pending = useFirstSyncPending();
  const client = useQueryClient();
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown | null>(null);

  if (!pending) return null;

  return (
    <div className="inline-flex flex-col items-center gap-1">
      <Button
        variant="primary"
        aria-describedby={descriptionId}
        disabled={starting}
        onClick={() => {
          setStarting(true);
          setError(null);
          // A rejection leaves onboarding open, which gives the source setup
          // guidance somewhere to be read. On success this may close the host,
          // and the promise callback still invalidates the shared status cache.
          void api
            .triggerSync(FIRST_SYNC_HOURS)
            .then(() => onStarted?.())
            .catch((failure: unknown) => {
              setStarting(false);
              setError(failure);
            })
            .finally(() => void client.invalidateQueries({ queryKey: keys.status }));
        }}
      >
        <span className="inline-flex items-center gap-1.5">
          <ArrowsClockwise size={14} weight="bold" aria-hidden />
          Start first sync
        </span>
      </Button>
      <p id={descriptionId} className="text-xs text-zinc-600 dark:text-ink-secondary">
        Syncs the last {FIRST_SYNC_HOURS} hours.
      </p>
      {error !== null && (
        <div role="alert" className="w-full">
          <ErrorBanner error={error} />
        </div>
      )}
    </div>
  );
}
