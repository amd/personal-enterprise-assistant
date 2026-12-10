// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { CaretDown } from "@phosphor-icons/react";
import type { SetupProgress } from "../../lib/setupProgress";

/** Idle backlog only. Live indexing belongs to the sync log. */
export function IndexEntry({
  progress,
}: {
  progress: SetupProgress;
}) {
  const [open, setOpen] = useState(true);

  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="w-full flex items-baseline gap-2 rounded text-left hover:bg-zinc-200/50 dark:hover:bg-surface-hover"
      >
        <CaretDown
          size={12}
          weight="bold"
          className={`shrink-0 self-center text-zinc-400 dark:text-ink-secondary transition-transform ${open ? "rotate-180" : ""}`}
        />
        <span className="text-sm font-medium">Index</span>{" "}
        <span className="text-xs tabular-nums text-zinc-500 dark:text-ink-secondary">
          {(progress.total - progress.done).toLocaleString()} awaiting indexing
        </span>
      </button>
      {open && (
        <div className="mt-1 ml-5 rounded-md bg-zinc-100/80 dark:bg-surface-hover px-2 py-1.5 font-mono text-[11px] leading-[1.5] text-zinc-600 dark:text-ink-secondary">
          <p className="whitespace-pre-wrap break-words">{progress.text}</p>
        </div>
      )}
    </div>
  );
}
