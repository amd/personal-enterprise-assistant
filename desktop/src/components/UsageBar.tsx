// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from "react";
import { useModels, useUsage } from "../hooks/useApi";
import { PLACEMENT_FILL, activityLabel } from "./ModelPanel";
import { HoverCard } from "./ui/HoverCard";
import type { UsageByTag, UsageReport, UsageTotals } from "../lib/types";

/**
 * How the window's token spend split between the cloud and this machine.
 *
 * One strip, always visible, directly under the model rows -- the same pairing
 * `ChatsPane` already explains: which model ran a thing and what it cost are
 * the same question asked twice. The rows say where each tag runs; this says
 * what that choice actually added up to.
 *
 * The strip names its measure, its window, and both shares in words, and
 * nothing else. Every per-side and per-tag figure lives in the hover, for the
 * same reason the model rows carry no prose: this rail is 264px, and a
 * sentence in it pushes the thing it describes off its own line.
 *
 * Words, not colour. The two series colours were `zinc-400` against
 * `emerald-500` -- a deltaE of 5.0 under deuteranopia, which is to say
 * indistinguishable -- so a bare `0%` / `100%` pair tinted in them identified
 * each figure by the one channel a colour-blind reader does not have. The
 * figures are ordinary text ink now and each is preceded by its own name; the
 * dot beside the name is a cross-reference to the segment above it, never the
 * thing that says which is which.
 *
 * The AMD brand restyle moved `local` from emerald to AMD orange, which
 * separates the two series far better under deuteranopia -- `lib/tone` carries
 * the measurement. **That does not reinstate colour as the carrier.** The
 * ruling above is about not identifying a figure by hue at all, which holds
 * for any pair of hues; a wider gap only means the cross-reference now works
 * for more readers.
 *
 * No badge-and-text heading, unlike **Chats** and **Jobs**. Those head lists
 * of rows that need announcing; this is a single derived figure, and a third
 * 28px badge would give more chrome to the strip than the strip has content.
 * "Tokens" in caption ink is its title.
 */
export function UsageBar() {
  const { data, isLoading, isError, refetch, isFetching } = useUsage();

  // Three rows exactly as tall as each other, whatever the state, so nothing
  // below the strip moves when it loads, fails, or recovers.
  if (isError) {
    return (
      <Frame>
        <Header window="--" />
        <Track cloudPct={0} localPct={0} />
        <div className="flex items-center justify-between gap-2 mt-1 text-xs">
          <span className="text-zinc-400 dark:text-ink-secondary truncate">Usage unavailable</span>
          <button
            onClick={() => void refetch()}
            disabled={isFetching}
            className="shrink-0 text-accent-ink hover:underline disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      </Frame>
    );
  }

  if (isLoading || !data) {
    // Not a spinner: an empty track with no window yet to name. The all-zero
    // case renders the same shape with a real label, which is the point --
    // "nothing spent" and "not asked yet" differ only in whether we can say
    // which days we mean.
    return (
      <Frame>
        <Header window="--" />
        <Track cloudPct={0} localPct={0} />
        <Caption cloudPct={0} localPct={0} />
      </Frame>
    );
  }

  const cloud = tokens(data.cloud);
  const local = tokens(data.local);
  const total = cloud + local;
  // Zero total leaves both at 0%, which draws the empty track rather than
  // dividing by zero or quietly calling it 100% of nothing.
  const cloudPct = total === 0 ? 0 : Math.round((cloud / total) * 100);
  const localPct = total === 0 ? 0 : 100 - cloudPct;
  const label = windowLabel(data);

  return (
    <HoverCard
      title={`Token usage -- ${data.days} day${data.days === 1 ? "" : "s"}`}
      width={380}
      className="block"
      trigger={
        <Frame>
          <Header window={label} />
          <Track cloudPct={cloudPct} localPct={localPct} />
          <Caption cloudPct={cloudPct} localPct={localPct} />
        </Frame>
      }
    >
      <UsageDetail report={data} />
    </HoverCard>
  );
}

function Frame({ children }: { children: ReactNode }) {
  return <div className="px-1 py-1.5">{children}</div>;
}

/** What is being counted, and over which days.
 *
 * Nothing on the strip said "tokens" before, which left a green bar measuring
 * an unnamed quantity. The window sits on the same line rather than its own,
 * because a 264px rail affords three rows here and the shares need one. */
function Header({ window: label }: { window: string }) {
  return (
    <div className="flex items-baseline justify-between gap-2 text-xs">
      <span className="shrink-0 text-zinc-500 dark:text-ink-secondary">Tokens</span>
      <span className="truncate text-zinc-400 dark:text-ink-secondary">{label}</span>
    </div>
  );
}

/**
 * The bar. Both segments are rendered whatever their share, so the zero side
 * is a 0px segment rather than an absent one -- which is why the caption
 * carries the words: a cloud total of zero (the state this ships in) must
 * still read as "cloud, nothing" and not as "cloud is not a thing here".
 */
function Track({ cloudPct, localPct }: { cloudPct: number; localPct: number }) {
  // A 2px bite of the track between the two fills, so the boundary is a seam
  // and not a colour change -- the one cue a deuteranope does get. Only when
  // both sides are drawn: at 0/100 it would be a notch at the end of a bar
  // with nothing on the other side of it.
  const split = cloudPct > 0 && localPct > 0;
  return (
    // One label on the whole bar rather than one per segment: a zero-width
    // segment is still in the accessibility tree, so per-segment labels read
    // out a thing that is not drawn, and the split only means anything as a
    // pair anyway.
    <div
      role="img"
      aria-label={`Token usage: cloud ${cloudPct}%, local ${localPct}%`}
      className="flex h-3 w-full mt-1 rounded-full overflow-hidden bg-zinc-200 dark:bg-surface-hover"
    >
      <span style={{ width: `${cloudPct}%` }} className={PLACEMENT_FILL.cloud} />
      <span
        style={{ width: `${localPct}%` }}
        className={`${PLACEMENT_FILL.local} ${
          split ? "border-l-2 border-zinc-200 dark:border-separator" : ""
        }`}
      />
    </div>
  );
}

function Caption({ cloudPct, localPct }: { cloudPct: number; localPct: number }) {
  return (
    <div className="flex items-center justify-between gap-2 mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
      {/* Cloud first, matching the segment order above, so each label sits on
          the side its fill grows from. */}
      <Share placement="cloud" label="Cloud" pct={cloudPct} />
      <Share placement="local" label="Local" pct={localPct} />
    </div>
  );
}

/** One side's share, named.
 *
 * The dot is `aria-hidden`: the word beside it already says which side this
 * is, and a screen reader announcing a colour swatch adds nothing the text
 * does not carry. The figure is text ink, not the series colour -- see the
 * module docstring. */
function Share({
  placement,
  label,
  pct,
}: {
  placement: "cloud" | "local";
  label: string;
  pct: number;
}) {
  return (
    <span className="flex shrink-0 items-center gap-1">
      <span
        aria-hidden
        className={`h-1.5 w-1.5 shrink-0 rounded-full ${PLACEMENT_FILL[placement]}`}
      />
      {label} <span className="tabular-nums">{pct}%</span>
    </span>
  );
}

/** What the strip is counting.
 *
 * `cached_input_tokens` is reported beside `input_tokens` and never subtracted
 * from it (see `UsageTotals` in the schema), so adding it here would count the
 * cached share twice. It is shown in the hover as its own figure instead. */
function tokens(totals: UsageTotals): number {
  return totals.input_tokens + totals.output_tokens;
}

/** The window, in the timezone the report was bucketed in.
 *
 * `timezone` is not decoration: the days are local days, so rendering the
 * bounds in the browser's zone would label a report by a boundary it was not
 * cut on. */
function windowLabel(report: UsageReport): string {
  const format = new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    timeZone: report.timezone,
  });
  const since = format.format(new Date(report.since));
  const until = format.format(new Date(report.until));
  return since === until ? since : `${since} - ${until}`;
}

/**
 * Two labelled blocks, divided by a rule: the window's figures whole, then the
 * same window cut by task.
 *
 * Both are tables with a header row, which is the structure this card did not
 * have. The totals were two lists side by side in a bare `grid-cols-2`, so
 * every measure was printed twice -- `Calls` against `Calls`, `Input` against
 * `Input` -- with nothing but a gap between the columns, and the eye reads
 * across a gap and pairs the wrong things. Naming each side once, in a header
 * cell over its own column, deletes the duplicated measure names and answers
 * "which side is which" in words rather than by position.
 *
 * No vertical rule between the two value columns. Right-aligned `tabular-nums`
 * under a header already separate them, and a rule between two narrow number
 * columns is the noise the rest of this rail has had stripped out three times.
 */
function UsageDetail({ report }: { report: UsageReport }) {
  return (
    <div className="text-xs">
      <Section title="Totals">
        <Totals report={report} />
      </Section>
      <Section title="Observed calls" className="border-t border-zinc-100 dark:border-separator">
        <CallMetrics metrics={report.call_metrics} />
      </Section>
      <Section title="By task" className="border-t border-zinc-100 dark:border-separator">
        <TagTable report={report} />
      </Section>
    </div>
  );
}

function Section({
  title,
  className = "",
  children,
}: {
  title: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={`px-3 py-2 ${className}`}>
      <h3 className="mb-1 font-medium text-zinc-500 dark:text-ink-secondary">{title}</h3>
      {children}
    </section>
  );
}

/** The window's figures, both sides, zeros included.
 *
 * A cloud column of all zeros is the correct answer today, not a missing one,
 * so it renders its figures rather than collapsing to a dash -- the dash is
 * reserved for a value the payload genuinely does not carry. */
function Totals({ report }: { report: UsageReport }) {
  return (
    <table className="w-full">
      <thead>
        <tr className="border-b border-zinc-100 dark:border-separator">
          {/* The measure column needs no name -- each of its cells is one --
              but the header row must still have a cell over it to align. */}
          <th scope="col" className="text-left font-normal">
            <span className="sr-only">Measure</span>
          </th>
          <SideHead placement="cloud" label="Cloud" />
          <SideHead placement="local" label="Local" />
        </tr>
      </thead>
      <tbody className="text-zinc-600 dark:text-ink-secondary">
        <Figure
          term="Calls in token records"
          cloud={report.cloud.calls}
          local={report.local.calls}
          description="Successful calls recorded with token usage. Observed calls also include failures and responses without token counts."
        />
        <Figure term="Input" cloud={report.cloud.input_tokens} local={report.local.input_tokens} />
        {/* Zero means "not reported" at least as often as "nothing cached" --
            the schema says so -- which is why it is a line of its own and is
            never netted off Input. */}
        <Figure
          term="Cached input"
          cloud={report.cloud.cached_input_tokens}
          local={report.local.cached_input_tokens}
        />
        <Figure term="Output" cloud={report.cloud.output_tokens} local={report.local.output_tokens} />
      </tbody>
    </table>
  );
}

/**
 * Per-invocation measurements, distinct from the token ledger above.
 *
 * This is deliberately a separate block because its numbers answer a different
 * question. `UsageTotals.calls` comes from responses carrying token metadata;
 * the observed-call counters are timings around every invocation, including a
 * failed call or a response that reports no tokens. Historical stages lack
 * these counters, so absence is reported as absence instead of as zero time.
 *
 * Duration is additive by invocation. Tool calls can run in parallel, so the
 * total can exceed the enclosing stage's wall-clock time. Time between calls
 * is intentionally excluded.
 */
function CallMetrics({ metrics }: { metrics: UsageReport["call_metrics"] }) {
  if (!metrics || metrics.measured_stages === 0) {
    return (
      <p className="text-zinc-500 dark:text-ink-secondary">
        No call measurements are available for this period.
      </p>
    );
  }

  const failures: Array<[string, number]> = [];
  if (metrics.inference_calls.failed > 0) failures.push(["inference", metrics.inference_calls.failed]);
  if (metrics.tool_calls.failed > 0) failures.push(["tool", metrics.tool_calls.failed]);

  return (
    <div>
      <table className="w-full">
        <thead>
          <tr className="border-b border-zinc-100 dark:border-separator text-zinc-500 dark:text-ink-secondary">
            <th scope="col" className="py-1 text-left font-medium">
              Kind
            </th>
            <th scope="col" className="py-1 pl-3 text-right font-medium">
              Calls
            </th>
            <th scope="col" className="py-1 pl-3 text-right font-medium">
              Summed time
            </th>
          </tr>
        </thead>
        <tbody className="text-zinc-600 dark:text-ink-secondary">
          <CallMetricRow label="Inference" metric={metrics.inference_calls} />
          <CallMetricRow label="Tools" metric={metrics.tool_calls} />
        </tbody>
      </table>
      <p className="mt-1 text-zinc-500 dark:text-ink-secondary">
        Observed in {metrics.measured_stages} stage{metrics.measured_stages === 1 ? "" : "s"}.
        {metrics.unmeasured_stages > 0 && (
          <>
            {" "}
            {metrics.unmeasured_stages} stage{metrics.unmeasured_stages === 1 ? " has" : "s have"} no
            {" "}call measurement.
          </>
        )}
      </p>
      {failures.length > 0 && (
        <p className="mt-1 text-warn">
          {failures
            .map(([kind, count]) => `${count} failed ${kind} call${count === 1 ? "" : "s"}`)
            .join(", ")} included.
        </p>
      )}
      <p className="mt-1 text-zinc-500 dark:text-ink-secondary">
        Time sums each observed call. Parallel calls can overlap and gaps are excluded.
      </p>
    </div>
  );
}

function CallMetricRow({
  label,
  metric,
}: {
  label: string;
  metric: NonNullable<UsageReport["call_metrics"]>["inference_calls"];
}) {
  return (
    <tr>
      <th scope="row" className="py-0.5 text-left font-normal text-zinc-500 dark:text-ink-secondary">
        {label}
      </th>
      <td className="py-0.5 pl-3 text-right tabular-nums">{metric.count.toLocaleString()}</td>
      <td
        className="py-0.5 pl-3 text-right tabular-nums"
        title={`${metric.duration_ms.toLocaleString()} ms total`}
      >
        {duration(metric.duration_ms)}
      </td>
    </tr>
  );
}

function duration(value: number): string {
  if (value < 1_000) return `${value}ms`;
  if (value < 60_000) return `${(value / 1_000).toFixed(1)}s`;
  let minutes = Math.floor(value / 60_000);
  let seconds = Math.round((value % 60_000) / 1_000);
  // Rounding can carry a value such as 119,999ms into the next minute.
  // Carry it explicitly so the UI never renders the impossible "1m 60s".
  if (seconds === 60) {
    minutes += 1;
    seconds = 0;
  }
  return `${minutes}m ${seconds}s`;
}

/** A side's column header: the word, with its series colour as a mark beside
 * it rather than as the ink of the word. Same ruling as the strip's caption --
 * the colour cross-references the bar above and carries nothing on its own,
 * which is what makes the header readable without it. (`zinc-400` against
 * `emerald-500` was indistinguishable under deuteranopia; `lib/tone` records
 * why AMD orange is better and why that does not change this rule.) */
function SideHead({ placement, label }: { placement: "cloud" | "local"; label: string }) {
  return (
    <th scope="col" className="py-1 pl-4 font-medium text-zinc-500 dark:text-ink-secondary">
      <span className="flex items-center justify-end gap-1">
        <span
          aria-hidden
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${PLACEMENT_FILL[placement]}`}
        />
        {label}
      </span>
    </th>
  );
}

function Figure({
  term,
  cloud,
  local,
  description,
}: {
  term: string;
  cloud: number;
  local: number;
  description?: string;
}) {
  return (
    <tr>
      <th
        scope="row"
        title={description}
        aria-label={description ? `${term}. ${description}` : undefined}
        className="py-0.5 text-left font-normal text-zinc-500 dark:text-ink-secondary"
      >
        {term}
      </th>
      <td className="py-0.5 pl-4 text-right tabular-nums">{compact(cloud)}</td>
      <td className="py-0.5 pl-4 text-right tabular-nums">{compact(local)}</td>
    </tr>
  );
}

/**
 * Spend per tag, against the tags that actually have assignments.
 *
 * The two sides disagree and both disagreements are real, so neither is
 * smoothed over:
 *
 * - An assigned tag with no row in `by_tag` has **not run** in this window.
 *   It reads "no usage recorded", not 0 -- zero would claim it ran and cost
 *   nothing, which is a different and wrong statement.
 * - A row whose tag matches no assignment is kept and marked. `dictate` is
 *   live here today and exists in no `Tag` enum in this repo; it arrives from
 *   concurrent voice work. Dropping it would under-report real spend to make
 *   the table tidy.
 *
 * Matching is on the raw wire string. There is no enum to narrow it to that
 * would survive the backend growing a tag before the UI is regenerated.
 */
function TagTable({ report }: { report: UsageReport }) {
  const models = useModels();
  const assigned = (models.data?.assignments ?? []).map((row) => row.tag);
  const byTag = new Map(report.by_tag.map((row) => [row.tag, row]));
  const extra = report.by_tag.filter((row) => !assigned.includes(row.tag));

  return (
    <div>
      <table className="w-full">
        {/* The same answer the totals table gives: name each column once in a
            header rather than per row. It also names the last one -- the token
            figure was a bare number with nothing saying what it counted -- and
            lets the calls column drop the word "calls" it was repeating on
            every row, so this is less ink on screen, not more. */}
        <thead>
          <tr className="border-b border-zinc-100 dark:border-separator text-zinc-500 dark:text-ink-secondary">
            <th scope="col" className="py-1 text-left font-medium">
              Task
            </th>
            <th scope="col" className="py-1 pl-3 text-left font-medium">
              Runs on
            </th>
            <th scope="col" className="py-1 pl-3 text-right font-medium">
              Calls
            </th>
            <th scope="col" className="py-1 pl-3 text-right font-medium">
              Tokens
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-zinc-100 dark:divide-separator">
          {assigned.map((tag) => (
            <TagRow key={tag} tag={tag} row={byTag.get(tag)} />
          ))}
          {extra.map((row) => (
            <TagRow key={row.tag} tag={row.tag} row={row} unassigned />
          ))}
        </tbody>
      </table>
      {/* The assignments are what names the tags; with `GET /models` down
          there is no list to lay the rows against, so say that rather than
          presenting `by_tag` alone as if it were the whole set. */}
      {assigned.length === 0 && (
        <p className="mt-1 text-zinc-500 dark:text-ink-secondary">
          Assignments unavailable -- showing only tasks that ran.
        </p>
      )}
    </div>
  );
}

function TagRow({
  tag,
  row,
  unassigned = false,
}: {
  tag: string;
  row: UsageByTag | undefined;
  unassigned?: boolean;
}) {
  return (
    <tr className="align-baseline">
      <th scope="row" className="py-0.5 text-left font-normal text-zinc-600 dark:text-ink-secondary">
        {activityLabel(tag)}
        {unassigned && (
          <span className="ml-1 text-zinc-400 dark:text-ink-secondary" title="No model assignment for this task">
            (unassigned)
          </span>
        )}
      </th>
      {row ? (
        <>
          {/* Dot-then-word, matching the totals header and the strip, so the
              placement column reads the same way in all three places. */}
          <td className="py-0.5 pl-3 text-zinc-600 dark:text-ink-secondary">
            <span className="flex items-center gap-1">
              <span
                aria-hidden
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${PLACEMENT_FILL[row.placement]}`}
              />
              {row.placement === "cloud" ? "Cloud" : "Local"}
            </span>
          </td>
          <td className="py-0.5 pl-3 text-right tabular-nums text-zinc-500 dark:text-ink-secondary">
            {compact(row.calls)}
          </td>
          <td className="py-0.5 pl-3 text-right tabular-nums">
            {compact(row.input_tokens + row.output_tokens)}
            {/* Only when it happened. A fall-through is the router not
                dispatching where the policy said, so it is spend on the wrong
                model -- worth a word; a zero is just the normal case. */}
            {row.fell_through > 0 && (
              <span
                className="ml-1 text-warn"
                title={`${row.fell_through} call(s) fell through to the default model`}
              >
                !{row.fell_through}
              </span>
            )}
          </td>
        </>
      ) : (
        <td colSpan={3} className="py-0.5 text-right text-zinc-400 dark:text-ink-secondary">
          no usage recorded
        </td>
      )}
    </tr>
  );
}

export function compact(value: number): string {
  if (value < 1000) return String(value);
  return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(
    value,
  );
}
