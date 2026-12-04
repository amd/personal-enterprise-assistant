// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import {
  CheckCircle,
  CircleNotch,
  Info,
  WarningCircle,
  XCircle,
} from "@phosphor-icons/react";
import type { Alert, AlertTone } from "../../hooks/useAlerts";
import { TONE_TEXT } from "../../lib/tone";

const ICONS: Record<AlertTone, { glyph: typeof Info; className: string }> = {
  info: { glyph: Info, className: "text-zinc-600 dark:text-ink-secondary" },
  working: { glyph: CircleNotch, className: "text-accent-ink animate-spin" },
  done: { glyph: CheckCircle, className: TONE_TEXT.ok },
  warning: { glyph: WarningCircle, className: TONE_TEXT.warn },
  error: { glyph: XCircle, className: TONE_TEXT.error },
};

/**
 * One alert, as three columns: icon, message, activity.
 *
 * The third is **omitted entirely** when the task has no activity rather than
 * rendered empty. A reserved-but-blank column puts a gutter down the right of
 * every finished row and makes the list look like it failed to load
 * something.
 *
 * Shared by the dropdown and the toast so the two cannot drift. They differ
 * in where they sit and how long they stay, not in what a row looks like.
 */
export function AlertRow({
  alert,
  onClick,
  expanded,
  detailsId,
}: {
  alert: Alert;
  onClick?: () => void;
  expanded?: boolean;
  detailsId?: string;
}) {
  const { glyph: Glyph, className } = ICONS[alert.tone];
  const activity = alert.activity;
  const clickable = Boolean(onClick && alert.detail);

  return (
    <div
      onClick={clickable ? onClick : undefined}
      role={clickable ? "button" : undefined}
      tabIndex={clickable ? 0 : undefined}
      aria-expanded={clickable ? expanded : undefined}
      aria-controls={clickable ? detailsId : undefined}
      onKeyDown={clickable ? (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onClick?.();
        }
      } : undefined}
      className={`flex items-start gap-3 px-3 py-2.5 ${
        clickable ? "cursor-pointer hover:bg-zinc-50 dark:hover:bg-surface-hover" : ""
      }`}
    >
      <Glyph size={16} weight="fill" className={`shrink-0 mt-0.5 ${className}`} />

      <div className="min-w-0 flex-1">
        <p className="text-xs leading-snug text-zinc-700 dark:text-ink-primary">
          {alert.message}
        </p>
        {alert.detail && !expanded && (
          <p className="text-xs leading-snug text-zinc-600 dark:text-ink-secondary truncate">
            {alert.detail}
          </p>
        )}
      </div>

      {activity && (
        <div className="shrink-0 w-28 pt-1">
          <ActivityBar label={alert.message} percent={activity.percent ?? null} working={activity.working} />
          {activity.note && (
            <p className="mt-1 text-xs text-zinc-600 dark:text-ink-secondary tabular-nums text-right">
              {activity.note}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** Determinate when there is a real figure, indeterminate when there is not.
 *
 * `percent === null` while working is "nobody has measured this yet", which
 * is a different thing from 0% -- and they draw the same empty bar. A sweep
 * says "working"; an empty bar says "stuck". */
function ActivityBar({ label, percent, working }: { label: string; percent: number | null; working: boolean }) {
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuenow={percent ?? undefined}
      aria-valuemin={0}
      aria-valuemax={100}
      className="h-1 w-full overflow-hidden rounded-full bg-zinc-200 dark:bg-surface-hover"
    >
      {percent === null ? (
        working ? (
          <div className="h-full w-1/3 rounded-full bg-accent-ink animate-indeterminate" />
        ) : null
      ) : (
        <div
          className="h-full rounded-full bg-accent-ink transition-[width] duration-300"
          style={{ width: `${Math.min(100, Math.max(0, percent))}%` }}
        />
      )}
    </div>
  );
}
