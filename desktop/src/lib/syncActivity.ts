// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { parseIso } from "./time";
import type { Activity, StageRow, SyncLogLine } from "./types";
import {
  connectorFailureMessage,
  connectorKey,
  connectorName,
  isAccountScopedSource,
} from "./sourceName";

export type Placement = "local" | "cloud";

/** A sync run as the stream receives it. A live run also carries its log,
 * which exists only while the run does -- nothing stores it. */
export type SyncActivity = Activity & {
  log?: SyncLogLine[];
  /** Lines older than `log`'s first, dropped by the backend's cap. */
  logDropped?: number;
};

export interface SyncEntry {
  key: string;
  count: number;
  text: string;
  // Null for work no model touched (fetch, cluster): Local/Cloud names where the model ran.
  placement: Placement | null;
  outcome: string;
}

export interface SyncGroup {
  id: string;
  startedAt: string;
  durationMs: number;
  steps: SyncEntry[][];
  /** Item and task totals for the folded one-line summary. */
  totals: SyncTotals;
  /** The live log; empty for a finished run. */
  log: SyncLogLine[];
  logDropped: number;
  indexNotice?: string;
}

interface SourceDetail {
  error?: unknown;
  items?: unknown;
  outcome?: unknown;
}

const NO_CONNECTED_SOURCES = "no_connected_sources";

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function sourceText(source: string, n: number): string {
  const key = connectorKey(source);
  const name = connectorName(source);
  const from = isAccountScopedSource(source) ? ` from ${name}` : "";
  switch (key) {
    case "gmail":
      return `Read ${plural(n, "message", "messages")} from Gmail`;
    case "outlook_mail":
      return `Processed ${plural(n, "email", "emails")}${from}`;
    case "outlook_calendar":
      return `Checked ${plural(n, "calendar event", "calendar events")}${from}`;
    case "teams":
      return `Read ${plural(n, "Teams message", "Teams messages")}`;
    case "jira":
      return `Pulled ${plural(n, "Jira issue", "Jira issues")}`;
    case "github":
      return `Checked ${plural(n, "GitHub item", "GitHub items")}`;
    case "hackernews":
      return `Found ${plural(n, "new item", "new items")} on Hacker News`;
    case "onenote":
      return `Read ${plural(n, "OneNote page", "OneNote pages")}`;
    default:
      return `Fetched ${plural(n, "item", "items")} from ${name}`;
  }
}

function fetchEntries(stage: StageRow): SyncEntry[] {
  if (stage.outcome === "failed" && stage.detail?.reason === NO_CONNECTED_SOURCES) {
    return [{
      key: `fetch:${NO_CONNECTED_SOURCES}`,
      count: 0,
      text: stage.error || "No connected sync sources.",
      placement: null,
      outcome: stage.outcome,
    }];
  }
  const sources = stage.detail?.sources;
  if (!sources || typeof sources !== "object") return [];
  const entries: SyncEntry[] = [];
  for (const [source, raw] of Object.entries(
    sources as Record<string, SourceDetail>,
  )) {
    const outcome = typeof raw?.outcome === "string" ? raw.outcome : "";
    if (outcome === "skipped") continue;
    const count = typeof raw?.items === "number" ? raw.items : 0;
    entries.push({
      key: `fetch:${source}`,
      count,
      text: outcome === "failed" && isAccountScopedSource(source)
        ? connectorFailureMessage(source, raw?.error)
        : sourceText(source, count),
      placement: null,
      outcome,
    });
  }
  return entries;
}

// Empty when no completion landed, so there is nothing truthful to show.
function modelPlacement(stage: StageRow): Placement | null {
  return stage.placement === "cloud" || stage.placement === "local"
    ? stage.placement
    : null;
}

// A stage that failed has already been dropped by the count gate below by the
// time anyone asks why nothing is shown, so these two outcomes override it. A
// `rank` whose model 404s reports `items_out: 0` and is indistinguishable from
// a `rank` that simply had nothing to rank -- which is how a run with two dead
// model tags rendered as a short, calm, entirely successful-looking list.
// `fetch` rows have always done this (see "Pulled 0 Jira issues (failed)");
// this is the same rule applied to the stages that come after them.
const FAILURE_OUTCOMES = new Set(["failed", "degraded"]);

function stageEntry(stage: StageRow): SyncEntry | null {
  const failed = FAILURE_OUTCOMES.has(stage.outcome);
  const make = (
    count: number,
    text: string,
    placement: Placement | null,
  ): SyncEntry | null =>
    count > 0 || failed
      ? { key: stage.stage, count, text, placement, outcome: stage.outcome }
      : null;
  switch (stage.stage) {
    case "cluster":
      return make(
        stage.items_in,
        `Grouped ${plural(stage.items_in, "item", "items")} into ${plural(stage.items_out, "thread", "threads")}`,
        null,
      );
    case "classify":
      return make(
        stage.items_in,
        `Triaged ${plural(stage.items_in, "thread", "threads")}`,
        modelPlacement(stage),
      );
    case "extract":
      return make(
        stage.items_out,
        `Extracted ${plural(stage.items_out, "task", "tasks")}`,
        modelPlacement(stage),
      );
    case "associate":
      return make(
        stage.items_out,
        `Filed ${plural(stage.items_out, "task", "tasks")} into projects`,
        modelPlacement(stage),
      );
    case "review":
      return make(
        stage.items_out,
        `Kicked off ${plural(stage.items_out, "code review", "code reviews")}`,
        modelPlacement(stage),
      );
    case "rank":
      return make(
        stage.items_out,
        `Ranked ${plural(stage.items_out, "task", "tasks")}`,
        modelPlacement(stage),
      );
    case "narrate":
      // Never "Wrote the briefing (partial)": there is no partial briefing --
      // either one exists or the run ended without one, and saying it was
      // written is the one thing the user can check and find false.
      if (failed)
        return make(0, "Couldn't write the briefing", modelPlacement(stage));
      return stage.items_out >= 1
        ? make(1, "Wrote the briefing", modelPlacement(stage))
        : null;
    case "index": {
      const failed =
        typeof stage.detail?.failed === "number" ? stage.detail.failed : 0;
      const base =
        stage.items_out < stage.items_in
          ? `Indexed ${stage.items_out} of ${plural(stage.items_in, "item", "items")} for search`
          : `Indexed ${plural(stage.items_in, "item", "items")} for search`;
      return make(
        stage.items_in,
        failed > 0 ? `${base}, ${failed} failed` : base,
        modelPlacement(stage),
      );
    }
    default:
      return null;
  }
}

function buildSteps(stages: readonly StageRow[]): SyncEntry[][] {
  const steps: SyncEntry[][] = [];
  let prevEnd: number | null = null;
  for (const stage of [...stages].sort((a, b) => a.seq - b.seq)) {
    if (stage.outcome === "skipped") continue;
    if (stage.stage === "fetch") {
      for (const entry of fetchEntries(stage)) steps.push([entry]);
      prevEnd = null;
      continue;
    }
    const entry = stageEntry(stage);
    if (!entry) continue;
    const start = parseIso(stage.started_at).getTime();
    // duration_ms is time spent in an interleaved stage, so start+duration bounds its first-entry window.
    if (prevEnd !== null && start < prevEnd) {
      steps[steps.length - 1].push(entry);
      prevEnd = Math.max(prevEnd, start + stage.duration_ms);
    } else {
      steps.push([entry]);
      prevEnd = start + stage.duration_ms;
    }
  }
  return steps;
}

export function summarizeSyncs(
  activities: readonly Activity[],
  limit = 5,
): SyncGroup[] {
  const groups: SyncGroup[] = [];
  const syncs = activities
    .filter((a) => a.kind === "sync")
    .sort(
      (a, b) =>
        parseIso(b.started_at).getTime() - parseIso(a.started_at).getTime(),
    );
  for (const activity of syncs) {
    if (groups.length >= limit) break;
    const steps = buildSteps(activity.stages);
    if (steps.length === 0) continue;
    groups.push({
      id: activity.id,
      startedAt: activity.started_at,
      durationMs: activity.duration_ms,
      steps,
      totals: syncTotals(activity.stages),
      log: [],
      logDropped: 0,
    });
  }
  return groups;
}

/** The run under way, whatever its steps -- `summarizeSyncs` would drop one
 * with none, which every run has for its first seconds. */
export function liveSyncGroup(live: SyncActivity): SyncGroup {
  return {
    id: live.id,
    startedAt: live.started_at,
    durationMs: live.duration_ms,
    steps: buildSteps(live.stages),
    totals: syncTotals(live.stages),
    log: live.log ?? [],
    logDropped: live.logDropped ?? 0,
  };
}

export interface SyncTotals {
  items: number | null;
  tasks: number | null;
}

/** Read from the stages rather than from any rendered text. */
export function syncTotals(stages: readonly StageRow[]): SyncTotals {
  const fetch = stages.find((s) => s.stage === "fetch");
  const extract = stages.find((s) => s.stage === "extract");
  return {
    items: fetch ? fetch.items_out : null,
    tasks: extract && extract.outcome !== "skipped" ? extract.items_out : null,
  };
}

/** `"1,204 items · 41 tasks · 1 failed, 1 partial"` -- the folded run's line. */
export function finishedSummary(group: SyncGroup): string {
  const n = (v: number) => v.toLocaleString("en-US");
  const parts: string[] = [];
  const { items, tasks } = group.totals;
  if (items !== null) parts.push(`${n(items)} ${items === 1 ? "item" : "items"}`);
  if (tasks !== null) parts.push(`${n(tasks)} ${tasks === 1 ? "task" : "tasks"}`);
  const entries = group.steps.flat();
  const failed = entries.filter((e) => e.outcome === "failed").length;
  const partial = entries.filter(
    (e) => e.outcome === "degraded" || e.outcome === "partial",
  ).length;
  const problems = [
    failed ? `${failed} failed` : "",
    partial ? `${partial} partial` : "",
  ].filter(Boolean);
  if (problems.length) parts.push(problems.join(", "));
  return parts.join(" · ");
}
