// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from "react";
import { useTriggerSync } from "../../hooks/useApi";
import { useProfileApplying } from "../../hooks/useProfileApply";
import { useSyncState } from "../SyncListener";
import { ErrorBanner } from "../ui/ErrorBanner";

const WINDOWS = [
  { hours: 72, label: "Last 3 days" },
  { hours: 168, label: "Last week" },
  { hours: 336, label: "Last 2 weeks" },
  { hours: 720, label: "Last 30 days" },
];

/** A one-off sync over a longer window than the Sync menu offers, for after
 * time away. It lives in Settings so that menu stays short. */
export function CatchUpSync() {
  const trigger = useTriggerSync();
  const { running, skipped } = useSyncState();
  const switching = useProfileApplying();
  const [hours, setHours] = useState(168);
  const { reset } = trigger;

  // Once the run is visible, forget the request, so "Sync started" does not
  // come back after it finishes.
  useEffect(() => {
    if (running) reset();
  }, [running, reset]);

  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <select
          aria-label="Sync further back"
          value={hours}
          onChange={(event) => {
            setHours(Number(event.target.value));
            trigger.reset();
          }}
          className="bg-transparent border border-zinc-300 dark:border-control rounded px-2 py-1 text-sm"
        >
          {WINDOWS.map((option) => (
            <option key={option.hours} value={option.hours}>{option.label}</option>
          ))}
        </select>
        <button
          type="button"
          disabled={running || switching || trigger.isPending}
          onClick={() => trigger.mutate(hours)}
          className="rounded border border-zinc-300 px-2 py-1 text-xs hover:text-accent-ink disabled:opacity-50 dark:border-control"
        >
          Sync now
        </button>
        <span role="status" className="text-xs">
          {running ? (skipped ? "Already synchronizing" : "Synchronizing") : trigger.isSuccess ? "Sync started" : ""}
        </span>
      </div>
      <p className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
        Longer periods take longer, and very busy sources may not return everything.
      </p>
      {trigger.isError && <ErrorBanner error={trigger.error} />}
    </>
  );
}
