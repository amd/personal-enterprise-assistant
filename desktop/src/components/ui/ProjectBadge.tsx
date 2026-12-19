// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

export function ProjectBadge({ handle }: { handle: string }) {
  return (
    <span
      aria-label={`Project ID ${handle}`}
      className="inline-block shrink-0 rounded bg-zinc-200 px-1 font-mono text-xs font-normal text-zinc-700 dark:bg-surface-raised dark:text-ink-secondary"
    >
      {handle}
    </span>
  );
}
