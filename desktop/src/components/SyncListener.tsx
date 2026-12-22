// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useSSE } from "../hooks/useSSE";
import { keys, useServiceStatus, useSyncProgress } from "../hooks/useApi";
import { projectKeys } from "../hooks/useProjects";
import type { StageRow, SyncLogLine, SyncProgress } from "../lib/types";
import type { SyncActivity } from "../lib/syncActivity";

/** What the pipeline is doing right now. */
export interface SyncState {
  /** Whether a pass holds the backend's single-flight lock, polled from
   * `/status`. Deliberately NOT derived from the event stream -- see the
   * comment on `SyncListener`. */
  running: boolean;
  /** Set when a requested run was refused because one was already going. */
  skipped: boolean;
  /** Result of the last run that finished in this session, if any. */
  lastOutcome: string;
  lastRunId?: string;
  /** The in-flight run as of its latest `sync.progress` snapshot, with its
   * live log; null when idle. */
  live: SyncActivity | null;
}

const IDLE: SyncState = {
  running: false,
  skipped: false,
  lastOutcome: "",
  live: null,
};

function liveRun(
  id: string,
  startedAt: string,
  stages: StageRow[],
  log: LiveLog = NO_LOG,
): SyncActivity {
  return {
    kind: "sync",
    id,
    started_at: startedAt,
    duration_ms: 0,
    stages,
    thread_id: "",
    log: log.lines,
    logDropped: log.dropped,
  };
}

/** The live run's log, as merged from both of the places it arrives. */
interface LiveLog {
  runId: string;
  lines: SyncLogLine[];
  dropped: number;
}

const NO_LOG: LiveLog = { runId: "", lines: [], dropped: 0 };

/** Same cap as the backend's `LOG_MAX_LINES`, so a long run cannot grow this without bound. */
const MAX_LINES = 500;

/**
 * Fold incoming lines into the log, keyed by `seq`.
 *
 * Lines arrive by two routes -- `sync.log` deltas on the stream, and the whole
 * log on every `/sync/progress` poll -- in no guaranteed order. A poll that was
 * answered before the latest delta must not erase it, and a delta that repeats
 * what a poll already brought must not duplicate it; a union by `seq` gives
 * both. A different run id starts over rather than mixing two runs.
 */
export function mergeLog(
  prev: LiveLog,
  runId: string,
  incoming: readonly SyncLogLine[],
  dropped = 0,
): LiveLog {
  const base = runId && prev.runId && prev.runId !== runId ? NO_LOG : prev;
  if (incoming.length === 0 && dropped <= base.dropped && base.runId === runId)
    return base;
  const bySeq = new Map(base.lines.map((line) => [line.seq, line]));
  for (const line of incoming) bySeq.set(line.seq, line);
  const lines = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
  const over = Math.max(0, lines.length - MAX_LINES);
  return {
    runId: runId || base.runId,
    lines: over ? lines.slice(over) : lines,
    dropped: Math.max(base.dropped + over, dropped),
  };
}

const SyncContext = createContext<SyncState>(IDLE);

/** Read the live sync state. Safe anywhere under `SyncListener`. */
export function useSyncState(): SyncState {
  return useContext(SyncContext);
}

/**
 * Bridges the backend's event bus to the query cache, and exposes the sync
 * lifecycle to anything that wants to render it.
 *
 * `running` is polled, not listened for. **The event stream is deliberately
 * not a source of it**, and re-adding one would be a worse bug than the one
 * this shape fixes. A latched `running` set by `sync.started` has exactly one
 * path back to `false` -- a `sync.finished` that may never exist. If the
 * stream drops mid-run (`useSSE` backs off to 30s), the run finishes with no
 * subscriber attached, so the backend's `EventBus.emit` takes its cheap exit
 * and the event is never *constructed*: not lost in transit, never made.
 * Reconnecting opens a fresh queue with no backlog and no `Last-Event-ID`, so
 * nothing is replayed. The button would sit on "Syncing..." until a reload --
 * and a unit test on the `sync.finished` transition would stay green the
 * whole time. The bus queue also drops when full, which reaches the same
 * place by a second route: a 663-item index build emits per item.
 *
 * Asking `/status` is immune to all of that. It reports the backend's own
 * single-flight lock, so within one poll interval it tells the truth no
 * matter what the stream did, and a window opened mid-run -- which has no
 * event history to replay at all -- is right on its first paint.
 *
 * What the stream is still for: `skipped` and `lastOutcome`, which have no
 * other source, and *hurrying the poll along*. Every sync lifecycle event
 * invalidates `["status"]`, collapsing the 60s poll latency to one round
 * trip. That is safe in a way a latch is not, because the worst a missed
 * invalidation costs is waiting for the next poll.
 *
 * This is also where "live" comes from elsewhere: a sync finishing or a
 * proposal being applied invalidates exactly the queries that could have
 * changed, so the UI catches up within a second of the pipeline emitting the
 * event rather than on the next manual refresh.
 */
export function SyncListener({ children }: { children?: ReactNode }) {
  const client = useQueryClient();
  const { data: status } = useServiceStatus();
  const [stream, setStream] = useState<
    Omit<SyncState, "running" | "live"> & { startedAt: string }
  >({
    skipped: false,
    lastOutcome: "",
    // When `sync.started` said a run began. Held separately from the snapshot
    // because the two cover different halves of a run and neither covers it
    // alone: for the seconds between the lock being taken and the first stage
    // finishing, `/sync/progress` has nothing to report and truthfully answers
    // null, which would otherwise erase the run the event just announced and
    // leave the panel blank for the whole of start-up.
    startedAt: "",
  });
  const [log, setLog] = useState<LiveLog>(NO_LOG);

  useSSE((event) => {
    // Every lifecycle event re-asks `/status` rather than setting `running`
    // itself. `sync.started` is emitted *after* the lock is taken and
    // `sync.finished` after it is released, so a refetch issued in response
    // to either is answered by a lock state that already agrees with it.
    if (
      event.type === "sync.started" ||
      event.type === "sync.skipped" ||
      event.type === "sync.finished"
    ) {
      void client.invalidateQueries({ queryKey: ["status"] });
    }
    if (event.type === "sync.started") {
      const at =
        typeof event.data.at === "string"
          ? event.data.at
          : new Date().toISOString();
      setStream({ skipped: false, lastOutcome: "", startedAt: at });
      setLog(NO_LOG);
      // Not seeded into the query cache: the poll owns that entry and would
      // overwrite the seed with the null it correctly returns until the first
      // stage lands. `startedAt` above is what carries the run until then.
      client.removeQueries({ queryKey: keys.syncProgress });
    }
    if (event.type === "sync.progress") {
      const { run_id, started_at, stages } = event.data;
      if (typeof run_id !== "string" || !Array.isArray(stages)) return;
      // Same cache entry the poll fills; each snapshot is cumulative, so it
      // replaces. The log is not in this frame -- it arrives as `sync.log`.
      client.setQueryData<SyncProgress | null>(keys.syncProgress, (prev) => ({
        run_id,
        started_at:
          typeof started_at === "string"
            ? started_at
            : (prev?.started_at ?? new Date().toISOString()),
        stages: stages as StageRow[],
        log: prev?.log,
        log_dropped: prev?.log_dropped ?? 0,
      }));
    }
    if (event.type === "sync.log") {
      const { run_id, lines } = event.data;
      if (typeof run_id !== "string" || !Array.isArray(lines)) return;
      setLog((prev) => mergeLog(prev, run_id, lines as SyncLogLine[]));
    }
    if (event.type === "sync.skipped" && event.data.reason !== "first_sync_pending") {
      // The run we asked for did not happen -- someone else's is still going.
      // Only the label changes; whether anything is running is the poll's
      // answer either way.
      // `startedAt` is deliberately left alone: a refusal means someone else's
      // run holds the lock, so there is still a live run to show.
      //
      // Not for `first_sync_pending`: that is a scheduled job declining to run
      // on a fresh install, not a refusal because another run holds the lock,
      // and "Already synchronizing" would be untrue.
      setStream((prev) => ({ ...prev, skipped: true }));
    }
    if (event.type === "sync.finished") {
      setStream({
        skipped: false,
        lastOutcome: String(event.data.outcome ?? ""),
        lastRunId: String(event.data.run_id ?? ""),
        startedAt: "",
      });
      // Live-only by design: the log goes with the run.
      setLog(NO_LOG);
      void client.invalidateQueries({ queryKey: ["briefing"] });
      void client.invalidateQueries({ queryKey: ["tasks"] });
      // A selected task beyond the list's result limit is reconciled through
      // its detail query, which can also change status during a sync.
      void client.invalidateQueries({ queryKey: ["task"] });
      void client.invalidateQueries({ queryKey: ["calendar"] });
      void client.invalidateQueries({ queryKey: ["sources"] });
      // A run's stages are written in one flush just before this event, so this is when they appear.
      void client.invalidateQueries({ queryKey: ["activity"] });
      client.removeQueries({ queryKey: keys.syncProgress });
      // A run is the main thing that changes which model served which tag.
      void client.invalidateQueries({ queryKey: ["models"] });
    }
    if (event.type.startsWith("calendar.")) {
      void client.invalidateQueries({ queryKey: ["proposals"] });
      if (event.type === "calendar.applied" || event.type === "calendar.changed") {
        void client.invalidateQueries({ queryKey: ["calendar"] });
      }
    }
    // Chat tools mutate the same task board as its direct controls. The event
    // has no affected key, so refresh every cached task detail as well as the
    // lists and project counts. That keeps an open task card, its notes, and
    // the left board in agreement after a chat move, completion, or saved note.
    if (event.type === "tasks.changed") {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["task"] });
      void client.invalidateQueries({ queryKey: keys.briefing });
      void client.invalidateQueries({ queryKey: projectKeys.all });
    }
    // Chat runs outside a sync, and it is the one tag a sync never exercises.
    if (event.type === "chat.turn_finished") {
      void client.invalidateQueries({ queryKey: ["models"] });
    }
  });

  const running = status?.sync_running ?? false;
  const { data: progress } = useSyncProgress(running);
  // The poll's copy is the whole log so far: it is how a window opened
  // mid-run, or a stream that dropped a frame, catches up.
  useEffect(() => {
    if (progress?.log)
      setLog((prev) =>
        mergeLog(prev, progress.run_id, progress.log ?? [], progress.log_dropped ?? 0),
      );
  }, [progress]);
  // The snapshot when there is one, else the bare announcement -- see `startedAt`.
  const live = useMemo(() => {
    if (progress)
      return liveRun(
        progress.run_id,
        progress.started_at,
        progress.stages,
        !log.runId || log.runId === progress.run_id ? log : NO_LOG,
      );
    return stream.startedAt ? liveRun("", stream.startedAt, [], log) : null;
  }, [progress, stream.startedAt, log]);
  const value = useMemo<SyncState>(
    // Gated on the polled lock for the same reason `running` is: a missed `sync.finished` must not strand it.
    () => ({
      running,
      skipped: stream.skipped,
      lastOutcome: stream.lastOutcome,
      lastRunId: stream.lastRunId,
      live: running ? live : null,
    }),
    [running, stream.skipped, stream.lastOutcome, stream.lastRunId, live],
  );
  return <SyncContext.Provider value={value}>{children}</SyncContext.Provider>;
}
