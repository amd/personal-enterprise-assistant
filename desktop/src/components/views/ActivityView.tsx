// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { Cloud, Desktop, CaretDown, ArrowsClockwise } from "@phosphor-icons/react";
import { useActivity } from "../../hooks/useApi";
import { ErrorBanner } from "../ui/ErrorBanner";
import { PLACEMENT_TEXT } from "../ModelPanel";
import type { Activity, StageRow } from "../../lib/types";

/**
 * Where each sync's time went, stage by stage.
 *
 * `runs.latency_ms` has always said a sync took four minutes. This says which
 * stage spent them, over how many items, on which model -- which is the
 * question anyone actually brings to a slow morning.
 *
 * **Syncs only.** Chat turns are still recorded -- `GET /activity` can return
 * them, and `run_stages` holds each turn's duration, round count and tool
 * list, which live nowhere else -- but they are not shown here. A turn is a
 * single stage, so there is no breakdown to read: the row said "chat, 9.6s"
 * and stopped, which is not what a view built to answer "where did the time
 * go" is for. Per-turn cost still has a home in `/usage`, by tag.
 *
 * **The bar is the whole point of the row.** Seven durations as digits is a
 * table nobody reads twice; seven bars share one scale and the long one is
 * visible before any of them is read. Everything else on the row is there to
 * explain the bar once it has been noticed.
 *
 * The scale is per activity, not global, and the longest stage in *this*
 * activity is full width. A global scale would make every stage of an ordinary
 * sync a sliver beside one pathological run, which hides exactly the
 * comparison the view exists for.
 *
 * Duration is time *spent in* a stage, summed across its visits -- `classify`
 * and `extract` interleave over the same loop of clusters -- so the stage bars
 * do not quite fill the activity's own elapsed time. The difference is the
 * deterministic work between stages, and the header says "in stages" rather
 * than "total" so the two are not read as the same number.
 *
 * An empty `model` is rendered as a dash rather than hidden: `fetch` and
 * `cluster` spend wall-clock without spending tokens, and on a real sync
 * `fetch` is often the longest stage. A view that only showed model stages
 * would omit the usual answer.
 *
 * **`items_in`/`items_out` are deliberately not rendered**, though the API
 * still carries them. They are meaningful per stage and meaningless as a
 * column: every row counts a different noun -- `fetch` counts sources then
 * items, `cluster` counts items then clusters, `narrate` counts tasks then one
 * briefing -- so `100 -> 1` and `183 -> 151` sit under the same heading while
 * measuring nothing in common, and `100 -> 1` reads as a 99% loss rather than
 * as a change of unit. Nothing on screen could say which noun was meant
 * without a legend per row. Every remaining column is comparable down the
 * list, which is what makes the list scannable. Do not add it back without
 * solving the unit problem first.
 */
export function ActivityView() {
  const { data, isLoading, isError, error, refetch, isFetching } = useActivity(true);

  if (isError) {
    // `error` used to be dropped on the floor here, and the copy was a flat
    // "Could not load activity." -- so a server error and a dead backend were
    // the same sentence in this view, which is the view issue #35 was reported
    // against. `ErrorBanner` is the component that already knows the
    // difference: it names `cos serve` for a `BackendUnreachableError` and
    // otherwise shows what the backend actually said, which for a 500 is now
    // the `message` out of its `{"detail": ...}` body rather than nothing.
    return (
      <div className="px-6 py-8 space-y-3">
        <ErrorBanner error={error} />
        <div className="flex justify-center">
          <button
            onClick={() => void refetch()}
            disabled={isFetching}
            className="text-sm text-accent hover:underline disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (isLoading) return <Empty>Loading...</Empty>;

  if (!data?.length) {
    // "Nothing has run" and "runs predate stage timing" land here together,
    // and the second is the likelier one on an existing install, so the copy
    // names a sync rather than claiming the app has never done anything.
    return <Empty>No syncs recorded yet. Stage timing starts at the next sync.</Empty>;
  }

  return (
    <div className="px-6 py-4 space-y-2">
      {data.map((activity) => (
        <ActivityRow key={`${activity.kind}-${activity.id}`} activity={activity} />
      ))}
    </div>
  );
}

function ActivityRow({ activity }: { activity: Activity }) {
  // Collapsed by default: the list is scanned for the slow one, and seven
  // expanded stage tables would bury the thing being scanned for.
  const [open, setOpen] = useState(false);
  // One scale per activity -- see the component docstring.
  const longest = Math.max(1, ...activity.stages.map((s) => s.duration_ms));

  return (
    <div className="rounded-lg border border-zinc-200 dark:border-separator overflow-hidden">
      <button
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full flex items-center gap-2.5 px-3 py-2 text-left hover:bg-zinc-50 dark:hover:bg-surface-hover"
      >
        <CaretDown
          size={12}
          weight="bold"
          className={`shrink-0 text-zinc-400 dark:text-ink-secondary transition-transform ${open ? "rotate-180" : ""}`}
        />
        <ArrowsClockwise size={14} className="shrink-0 text-zinc-400 dark:text-ink-secondary" />
        <span className="text-sm font-medium truncate">Sync</span>
        <span className="text-xs text-zinc-400 dark:text-ink-secondary truncate font-mono">{activity.id}</span>
        <span className="ml-auto shrink-0 text-xs text-zinc-500 dark:text-ink-secondary tabular-nums">
          {ms(activity.duration_ms)} in {activity.stages.length} stage
          {activity.stages.length === 1 ? "" : "s"}
        </span>
        <span className="shrink-0 text-xs text-zinc-400 dark:text-ink-secondary tabular-nums w-28 text-right">
          {when(activity.started_at)}
        </span>
      </button>

      {open && (
        <div className="border-t border-zinc-200 dark:border-separator divide-y divide-zinc-100 dark:divide-separator">
          {activity.stages.map((stage) => (
            <StageLine key={stage.seq} stage={stage} longest={longest} />
          ))}
        </div>
      )}
    </div>
  );
}

function StageLine({ stage, longest }: { stage: StageRow; longest: number }) {
  const width = Math.max(1, Math.round((stage.duration_ms / longest) * 100));
  // `note` before `reason`: a stage that ran and wants to explain its own
  // numbers beats one explaining why it did not run, and no stage sets both.
  // Without it, `review` reads "10 in, 0 out" on a pass where every pull
  // request was already reviewed -- indistinguishable from one that broke.
  const note =
    stage.error ||
    String(stage.detail?.note ?? "") ||
    String(stage.detail?.reason ?? "");

  return (
    <div className="px-3 py-1.5 grid grid-cols-[90px_1fr_132px_92px] gap-3 items-center text-xs">
      <span className="truncate font-medium">{stage.stage}</span>

      <div className="flex items-center gap-2 min-w-0">
        <div className="flex-1 h-1.5 rounded-full bg-zinc-100 dark:bg-surface-hover overflow-hidden">
          <div className={`h-full ${OUTCOME_FILL[stage.outcome] ?? OUTCOME_FILL.ok}`} style={{ width: `${width}%` }} />
        </div>
        <span className="shrink-0 tabular-nums text-zinc-500 dark:text-ink-secondary w-16 text-right">
          {ms(stage.duration_ms)}
        </span>
      </div>

      <span className="flex items-center gap-1.5 min-w-0">
        {stage.placement === "cloud" && (
          <Cloud size={11} className={`${PLACEMENT_TEXT.cloud} shrink-0`} aria-label="Cloud" />
        )}
        {stage.placement === "local" && (
          <Desktop size={11} className={`${PLACEMENT_TEXT.local} shrink-0`} aria-label="Local" />
        )}
        <span className="truncate text-zinc-500 dark:text-ink-secondary" title={stage.model}>
          {/* Was `dark:text-zinc-600` to read as fainter than the model name.
              On the AMD ramp that measures 1.55:1, which is not faint but
              invisible -- the ramp is darker through its middle than
              Tailwind's, and nothing dimmer than zinc-300 clears AA on this
              ground. The dash is self-evidently a placeholder without being
              dimmed, so legibility wins the trade. */}
          {stage.model || <span className="text-zinc-400 dark:text-ink-secondary">--</span>}
        </span>
        {/* A fall-through is spend on a model nobody assigned, and it is the
            failure that produces a good-looking answer from the wrong model.
            It gets a word, not a colour. */}
        {stage.default_used && (
          <span className="shrink-0 text-warn" title="Fell through to the default model">
            default
          </span>
        )}
      </span>

      <span className="tabular-nums text-right truncate text-zinc-500 dark:text-ink-secondary" title={note || undefined}>
        {stage.calls
          ? `${compact(stage.input_tokens)}/${compact(stage.output_tokens)}`
          : note || "--"}
      </span>
    </div>
  );
}

/** Outcome as the bar's own colour, so a degraded stage is visible without
 * expanding anything. `skipped` is deliberately faint: it did not run, and a
 * full-strength bar for no work would be the loudest thing on the row. */
const OUTCOME_FILL: Record<string, string> = {
  ok: "bg-accent",
  degraded: "bg-warn",
  failed: "bg-rose-500",
  skipped: "bg-zinc-300 dark:bg-mark",
};

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div className="px-6 py-8 flex items-center justify-center gap-2 text-sm text-zinc-500 dark:text-ink-secondary">
      {children}
    </div>
  );
}

function ms(value: number): string {
  if (value < 1000) return `${value}ms`;
  if (value < 60_000) return `${(value / 1000).toFixed(1)}s`;
  const minutes = Math.floor(value / 60_000);
  return `${minutes}m ${Math.round((value % 60_000) / 1000)}s`;
}

/** Thousands as `48.2k`. Token counts run to six figures on a chat turn and
 * the column is 92px; the exact figure is in `/usage`, which is the view built
 * to be read as a ledger. */
function compact(value: number): string {
  if (value < 1000) return String(value);
  if (value < 1_000_000) return `${(value / 1000).toFixed(1)}k`;
  return `${(value / 1_000_000).toFixed(1)}M`;
}

function when(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  return at.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
