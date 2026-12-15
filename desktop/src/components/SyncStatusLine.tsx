// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useServiceStatus, useSources } from "../hooks/useApi";
import { setupProgress } from "../lib/setupProgress";
import { connectorFailureMessage } from "../lib/sourceName";
import { relativeToNow } from "../lib/time";
import { useSyncState } from "./SyncListener";
import { StatusDot } from "./ui/StatusDot";

/** Ambient, one line, not a dashboard. */
export function SyncStatusLine() {
  const { data } = useSources();
  const { data: status } = useServiceStatus();
  const { live } = useSyncState();

  const setup = setupProgress(live, status, data?.sources);
  // Progress lives in the chat stream's Index entry, not in fixed chrome.
  if (setup) return null;

  if (!data) return null;

  const failing = data.sources.filter((s) => s.consecutive_failures > 0);
  const mostRecent = data.sources
    .map((s) => s.last_successful_run_at)
    .filter((v): v is string => v !== null)
    .sort()
    .at(-1);

  if (failing.length > 0) {
    return (
      <div className="flex items-center gap-2 text-xs text-zinc-500 dark:text-ink-secondary mb-3">
        <StatusDot tone="warn" />
        {failing.map((s) => connectorFailureMessage(s.source, s.last_error)).join(" ")}
      </div>
    );
  }

  return (
    <div className="flex items-center gap-2 text-xs text-zinc-500 dark:text-ink-secondary mb-3">
      <StatusDot tone="ok" />
      All sources synced {relativeToNow(mostRecent ?? null)}
    </div>
  );
}
