// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { CaretDown } from "@phosphor-icons/react";
import {
  finishedSummary,
  type SyncEntry as Entry,
  type SyncGroup,
} from "../../lib/syncActivity";
import type { SyncLogLine } from "../../lib/types";
import { TONE_TEXT } from "../../lib/tone";

/**
 * One sync run, as a block in the stream: a header line, and a plain log.
 *
 * **While it runs, it is a streaming log.** Small monospace lines, newest at
 * the bottom, in a fixed-height box that follows the end -- "teams: fetching…",
 * "teams: 61 messages (9.4s)". It is something you glance at while a sync is
 * going, so it is deliberately not a table: an earlier version laid every
 * stage out as a grid and read as a report nobody had asked for. The lines
 * are written by the backend (`stage_log.log_line`, `progress_feed`) already
 * in plain language, with errors reduced to phrases like "not connected".
 *
 * **Once it finishes, it is one line.** The log is live-only -- nothing stores
 * it -- so a finished run folds to its summary ("6m 41s · 1,204 items · 41
 * tasks · 1 failed") and opens to the step results the run's stages record,
 * in the same small type.
 *
 * Neither fold persists: per-run keys in `localStorage` would accrete one
 * entry per sync forever, and a fold is a momentary choice about a run the
 * reader is looking at. Folding cannot yank the reader to the live end:
 * `Stream`'s scroll anchoring keys on `[entries, sending]`, and the open flag
 * is local to this component.
 *
 * **Every string is plain JSX text, never `ui/Markdown`.** Log lines carry
 * people's display names, file names and source text that came from outside
 * this app; a merged "what has it been doing" stream is exactly what invites
 * someone to route it through Markdown. `ActivityLogCard` states the same rule.
 */
export const SyncEntry = memo(function SyncEntry({
  group,
  pending = false,
}: {
  group: SyncGroup;
  pending?: boolean;
}) {
  const [open, setOpen] = useState(pending);

  // An *effect*, not just the initial state: a live run keeps its `group.id`
  // when it finishes, so React reuses this component and `useState`'s initial
  // value is never consulted again. Keyed on the pending -> finished edge, so
  // a reader who re-opens a finished run is not fought with afterwards.
  const wasPending = useRef(pending);
  useEffect(() => {
    if (wasPending.current && !pending) setOpen(false);
    wasPending.current = pending;
  }, [pending]);

  const elapsed = useElapsed(group.startedAt, pending);
  const summary = pending
    ? formatClock(elapsed)
    : [
        group.durationMs > 0 ? formatDuration(group.durationMs) : "",
        finishedSummary(group),
        group.indexNotice,
      ]
        .filter(Boolean)
        .join(" · ");

  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full flex items-baseline gap-2 rounded text-left hover:bg-zinc-200/50 dark:hover:bg-surface-hover"
      >
        <CaretDown
          size={12}
          weight="bold"
          className={`shrink-0 self-center text-zinc-400 dark:text-ink-secondary transition-transform ${open ? "rotate-180" : ""}`}
        />
        <span className="text-sm font-medium">{pending ? "Syncing" : "Sync"}</span>
        <span className="min-w-0 truncate text-xs tabular-nums text-zinc-500 dark:text-ink-secondary">
          {summary}
        </span>
      </button>

      {open &&
        (pending ? (
          group.log.length > 0 ? (
            <LiveLog lines={group.log} dropped={group.logDropped} />
          ) : (
            <div className="mt-1 pl-5">
              <WorkingDots />
            </div>
          )
        ) : (
          <StepLines steps={group.steps} indexNotice={group.indexNotice} />
        ))}
    </div>
  );
});

// `ml-5` is the caret's 12px plus the `gap-2` after it, so the box starts
// under the "S" of the title.
const BOX =
  "mt-1 ml-5 rounded-md bg-zinc-100/80 dark:bg-surface-hover px-2 py-1.5 font-mono text-[11px] leading-[1.5]";

const LEVEL_TONE: Record<string, string> = {
  warn: TONE_TEXT.warn,
  error: TONE_TEXT.error,
};
const INFO_TONE = "text-zinc-600 dark:text-ink-secondary";
const MUTED = "text-zinc-500 dark:text-ink-secondary";

/**
 * The live log. Follows the newest line unless the reader has scrolled up to
 * read something, and resumes following once they scroll back to the end --
 * the usual terminal behaviour, and the only one that does not fight a reader.
 */
function LiveLog({
  lines,
  dropped,
}: {
  lines: readonly SyncLogLine[];
  dropped: number;
}) {
  const box = useRef<HTMLDivElement>(null);
  const following = useRef(true);

  useLayoutEffect(() => {
    const el = box.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [lines]);

  // Content can also grow without a new line -- the monospace face finishing
  // loading, a wrap changing with the window -- which would leave the box
  // short of the end it was following.
  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (following.current) el.scrollTop = el.scrollHeight;
    });
    for (const child of Array.from(el.children)) observer.observe(child);
    observer.observe(el);
    return () => observer.disconnect();
  }, [lines]);

  return (
    <div
      ref={box}
      role="log"
      aria-label="Sync log"
      // `role="log"` is a polite live region by default; a line every second
      // read aloud would drown everything else, so it is announced on focus only.
      aria-live="off"
      tabIndex={0}
      onScroll={(e) => {
        const el = e.currentTarget;
        // About three lines of slack: growth the reader did not cause (a font
        // finishing loading) must not read as "scrolled away to read".
        following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
      }}
      className={`${BOX} max-h-44 overflow-y-auto [overflow-anchor:none]`}
    >
      {dropped > 0 && (
        <div className={MUTED}>
          … {dropped.toLocaleString("en-US")} earlier {dropped === 1 ? "line" : "lines"}
        </div>
      )}
      {lines.map((line, index) => (
        <div
          key={line.seq}
          className={`grid grid-cols-[2.75rem_minmax(0,1fr)] gap-x-2 ${
            line.text.startsWith("search index:") &&
            index > 0 && !lines[index - 1].text.startsWith("search index:")
              ? "mt-[1.5em]" : ""
          }`}
        >
          <span className={`text-right tabular-nums ${MUTED}`}>{formatClock(line.ms)}</span>
          <span className={`whitespace-pre-wrap break-words ${LEVEL_TONE[line.level] ?? INFO_TONE}`}>
            {line.text}
          </span>
        </div>
      ))}
    </div>
  );
}

const OUTCOME_SUFFIX: Record<string, { word: string; tone: string }> = {
  failed: { word: "(failed)", tone: TONE_TEXT.error },
  degraded: { word: "(partial)", tone: TONE_TEXT.warn },
  // Source outcomes (connectors/base.py) say "partial" where stages say "degraded".
  partial: { word: "(partial)", tone: TONE_TEXT.warn },
};

/** A finished run's recorded steps, in the same small type as the live log. */
function StepLines({ steps, indexNotice }: { steps: readonly Entry[][]; indexNotice?: string }) {
  const entries = steps.flat();
  if (entries.length === 0 && !indexNotice) return null;
  return (
    <ul className={BOX}>
      {entries.map((entry, index) => {
        const suffix = OUTCOME_SUFFIX[entry.outcome];
        return (
          <li key={entry.key} className={`break-words ${INFO_TONE} ${entry.key === "index" && index > 0 ? "mt-[1.5em]" : ""}`}>
            {entry.text}
            {suffix && <span className={`ml-1 ${suffix.tone}`}>{suffix.word}</span>}
            {entry.placement && <span className={MUTED}> · {entry.placement}</span>}
          </li>
        );
      })}
      {indexNotice && (
        <li className={`break-words ${INFO_TONE} ${entries.length > 0 ? "mt-[1.5em]" : ""}`}>
          {indexNotice}
        </li>
      )}
    </ul>
  );
}

/** Milliseconds since `startedAt`, ticking once a second while `running`. */
function useElapsed(startedAt: string, running: boolean): number {
  const started = Date.parse(startedAt);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [running]);
  return Number.isFinite(started) ? Math.max(0, now - started) : 0;
}

/** `"0:04"`, `"12:03"`, `"1:02:03"` -- elapsed time, never a time of day. */
function formatClock(ms: number): string {
  const total = Math.floor(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

function formatDuration(ms: number): string {
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}m ${whole % 60}s`;
}

const DOT_FRAMES = [".", "..", "..."];

function WorkingDots() {
  const [frame, setFrame] = useState(0);
  useEffect(() => {
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    const id = window.setInterval(
      () => setFrame((f) => (f + 1) % DOT_FRAMES.length),
      400,
    );
    return () => window.clearInterval(id);
  }, []);
  return (
    <span
      role="status"
      aria-label="Working"
      className="inline-block w-6 text-sm text-zinc-500 dark:text-ink-secondary"
    >
      {DOT_FRAMES[frame]}
    </span>
  );
}
