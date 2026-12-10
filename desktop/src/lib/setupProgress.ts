// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Activity, ServiceStatus, SourceState, StageRow } from "./types";

/**
 * "Is this thing working, or has it hung?" during a first install.
 *
 * The user chose to pull the whole backlog on first run rather than ship
 * half-baked answers from a partial one. On a real corporate account that is
 * 176 shared documents and 1.14 GB of network, then up to an hour of GPU. An
 * application doing that in silence is indistinguishable from one that has
 * crashed, and the honest reading of "no answers yet" is "this does not work".
 *
 * Pure, and separate from the component, because the interesting cases are
 * not the ones with a message in them. The failure that would matter most is
 * a notice that *never goes away* — a gauge stuck at 99% is worse than no
 * gauge, because it reports a fault that is not there. That case is a return
 * of `null`, and testing it through a rendered component means asserting on
 * the absence of text, which passes just as happily when the component is
 * broken.
 */

export type SetupPhase = "downloading" | "indexing";

export interface SetupProgress {
  phase: SetupPhase;
  done: number;
  total: number;
  /** Ready to render. Built here so the component holds no vocabulary. */
  text: string;
}

/** Coverage is a backlog, not evidence that an indexing worker is running. */
export function awaitingIndex(status: ServiceStatus | undefined): SetupProgress | null {
  if (!status || status.sync_running) return null;
  const { embedded, total, batch_limit: limit, on_sync: onSync } = status.index;
  const pending = Math.max(0, total - embedded);
  if (pending === 0) return null;
  const waiting = `${count(pending)} ${pending === 1 ? "item" : "items"} awaiting indexing.`;
  const next = onSync === false
    ? "Indexing during sync is disabled."
    : limit == null
      ? ""
      : limit > 0 && pending > limit
        ? `Up to ${count(limit)} will be indexed during the next sync.`
        : "These will be indexed during the next sync.";
  return {
    phase: "indexing",
    done: embedded,
    total,
    text: [waiting, next].filter(Boolean).join(" "),
  };
}

interface RunningSource {
  done?: unknown;
  total?: unknown;
  outcome?: unknown;
}

/** What a source is fetching, for the one line that names it. */
const FETCHING: Record<string, string> = {
  gmail: "Gmail messages",
  shared: "shared documents",
  files: "documents",
};

function stage(live: Activity | null, name: string): StageRow | null {
  return live?.stages?.find((s) => s.stage === name) ?? null;
}

/**
 * The source currently mid-fetch, if one is reporting its way through a long
 * pass. `briefing/collect.py` writes `outcome: "running"` for a source that
 * has started and replaces the row with its totals when it finishes, so at
 * most one of these is ever live — and a finished source can never be
 * mistaken for a running one.
 */
function downloading(live: Activity | null): SetupProgress | null {
  const sources = stage(live, "fetch")?.detail?.sources;
  if (!sources || typeof sources !== "object") return null;

  for (const [source, raw] of Object.entries(
    sources as Record<string, RunningSource>,
  )) {
    if (raw?.outcome !== "running") continue;
    const done = typeof raw.done === "number" ? raw.done : 0;
    const total = typeof raw.total === "number" ? raw.total : 0;
    if (total <= 0) continue;
    const noun = FETCHING[source] ?? "items";
    return {
      phase: "downloading",
      done,
      total,
      text: `downloading ${count(done)} of ${count(total)} ${noun}`,
    };
  }
  return null;
}

function count(n: number): string {
  return n.toLocaleString();
}

/**
 * How far the embedding pass has got.
 *
 * **From `/status` alone, and deliberately not from the live `index` stage**,
 * which publishes at 1 Hz and would make a livelier line. That stage reports
 * `len(pending)` (`search/indexer.py`), and `pending` is fetched capped at
 * `index_batch_limit` — 500. So on a first install of ~1,100 items the stage
 * says "of 500", three times, while the actual job is 1,100.
 *
 * A bar that fills to 100%, resets, fills again, and then still says answers
 * are partial is worse than a slow one: it reports the job finished when it
 * has not. `/status` counts the whole store, so it is always the real
 * denominator. The cost is that it is polled once a minute rather than every
 * second, which over an hour of embedding is not a cost worth the lie.
 *
 * It is also the only source between syncs — where most of the wait actually
 * is, for the same batching reason.
 */
function indexing(status: ServiceStatus | undefined): SetupProgress | null {
  const done = status?.index.embedded ?? 0;
  const total = status?.index.total ?? 0;
  if (total <= 0 || done >= total) return null;
  return {
    phase: "indexing",
    done,
    total,
    text: `indexed ${count(done)} of ${count(total)}. Answers will be partial until this finishes.`,
  };
}

/**
 * Whether this is the very first pass, for the two words in front.
 *
 * Read off the run count rather than off the sources, deliberately. "No
 * source has succeeded yet" is true only until the first fetch finishes,
 * which happens *within* the first run and well before its indexing does — so
 * the label would flip from "Setting up" to "Catching up" halfway through the
 * setup it is describing. The run count is stable for the whole of it.
 */
function first(status: ServiceStatus | undefined): boolean {
  return (status?.counts?.runs ?? 0) <= 1;
}

export function setupProgress(
  live: Activity | null,
  status: ServiceStatus | undefined,
  sources: SourceState[] | undefined,
): SetupProgress | null {
  // An empty store is not a store that is catching up. A fresh install before
  // its first sync, and an account with nothing configured, both land here --
  // and neither has anything to be partial about.
  if (!status || status.index.total <= 0) return null;
  // Nothing configured to sync: the index cannot catch up on sources that do
  // not exist, and a permanent "catching up" would be exactly the stuck gauge
  // this is written to avoid.
  if (sources !== undefined && sources.length === 0) return null;

  const progress = downloading(live) ?? indexing(status);
  if (!progress) return null;

  const lead = first(status) ? "Setting up" : "Catching up";
  return { ...progress, text: `${lead} — ${progress.text}` };
}
