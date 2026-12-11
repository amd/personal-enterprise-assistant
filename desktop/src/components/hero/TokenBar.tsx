// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { activityLabel } from "../ModelPanel";
import { compact } from "../UsageBar";
import { HoverCard } from "../ui/HoverCard";
import { TIER_FILL, TIER_MARK_EDGE, TIER_META, TIER_ORDER, type Tier } from "./tiers";
import type { ModelAssignment, UsageByTag } from "../../lib/types";

/** One tier's share, and the jobs that make it up. */
interface Section {
  tier: Tier;
  total: number;
  jobs: { tag: string; tokens: number }[];
  /** How many jobs are assigned to this tier at all, spend or none.
   *
   * `jobs` only holds the ones with non-zero spend, so on its own an empty
   * tier is ambiguous in exactly the way that matters: "nothing runs here" and
   * "things run here but not in this window" are different answers and the
   * detail card must not merge them into one blank. */
  assigned: number;
}

interface Props {
  byTag: readonly UsageByTag[] | undefined;
  assignments: readonly ModelAssignment[];
  /**
   * Which column a tag's spend is attributed to, supplied by the caller
   * rather than computed here.
   *
   * This bar stays a dumb renderer on purpose: resolving a tag's column now
   * means asking whether a routing *profile* is active (`displayTier` in
   * `profiles.ts`), because a profile can route a tag to Agent Hub even
   * though its model is indistinguishable from the laptop's own at the API
   * (`tiers.ts`). Importing that profile logic into this file would make a
   * presentational bar depend on routing-table semantics it has no other use
   * for; a function prop keeps that dependency at the call site
   * (`WorkerEndpoints.tsx`) instead.
   */
  tierFor: (tag: string) => Tier | undefined;
  /** The usage window, in days, so the caption can say what it is counting. */
  days: number;
}

/**
 * Tokens per tag, folded into one figure.
 *
 * **Summed across placements, which `ModelPanel.tsx:51-53` does not do.** That
 * code keys a `Map` by `tag` alone, so when one tag has spend under both
 * `local` and `cloud` inside the window -- which is exactly what happens the
 * day someone moves a tag from one to the other, i.e. the day they use this
 * panel -- the second row silently replaces the first and the earlier spend
 * vanishes. Not fixed there, because that file is nobody's this run; not
 * replicated here, because a bar that loses a segment on the day it is used
 * is worse than no bar.
 */
function tokensByTag(rows: readonly UsageByTag[]): Map<string, number> {
  const totals = new Map<string, number>();
  for (const row of rows) {
    const spend = row.input_tokens + row.output_tokens;
    totals.set(row.tag, (totals.get(row.tag) ?? 0) + spend);
  }
  return totals;
}

/**
 * Where the tokens went, as one bar under the four columns.
 *
 * **What this number is, and what it is not.** `UsageByTag` carries no model
 * and no target -- `tag`, `placement`, `units`, `calls` and the token counts,
 * nothing else -- so the only way to put historical spend into the columns
 * is to resolve each tag's *current* column via `tierFor` (which a caller
 * builds from the live assignments, and the active routing profile where one
 * matches). Which means: **this bar attributes past spend to the present
 * assignment.** Move `summarize` from the cloud to the on-prem box this
 * morning and all of last week's cloud spend for it immediately appears in
 * the on-prem column, even though none of it ran there.
 *
 * That is the same class of mis-attribution AGENTS.md's hard constraint #28
 * records for Lemonade's own usage log, which reports the model and never the
 * calling tag. It is stated here rather than hidden because the alternative is
 * a confident, wrong per-tier figure -- and the caption says so on screen, not
 * only in this comment.
 *
 * The exact fix exists and is a backend change, so it is out of scope: the
 * ledger carries `route_to` per call, but `GET /usage` does not expose it per
 * tag. Until it does, this is the honest shape.
 *
 * The top-level `cloud` / `local` totals (`api/routes/usage.py:299-302`)
 * cannot be used instead. They are binary, so on-prem spend is already folded
 * into `cloud` there and no three-way split can be recovered from them.
 */
export function TokenBar({ byTag, assignments, tierFor, days }: Props) {
  // Undefined while usage is loading or down -- a dash, never a false zero.
  if (!byTag) return null;

  const totals = tokensByTag(byTag);
  const sections: Section[] = TIER_ORDER.map((tier) => ({
    tier,
    total: 0,
    jobs: [],
    assigned: 0,
  }));
  const index = new Map(sections.map((s) => [s.tier, s]));

  for (const row of assignments) {
    const tier = tierFor(row.tag);
    const section = tier ? index.get(tier) : undefined;
    if (!section) continue;
    // Counted before the zero check, not after: a job assigned here that spent
    // nothing is still a job assigned here, and that is the distinction the
    // card's empty state turns on.
    section.assigned += 1;
    const tokens = totals.get(row.tag) ?? 0;
    if (tokens === 0) continue;
    section.total += tokens;
    section.jobs.push({ tag: row.tag, tokens });
  }

  const grand = sections.reduce((sum, s) => sum + s.total, 0);
  // Largest job first inside a tier. This used to order the bar's sub-segments
  // as well; now it orders the hover card's table only, which is the one place
  // the per-job split is shown.
  for (const section of sections) section.jobs.sort((a, b) => b.tokens - a.tokens);

  const share = (n: number) => (grand > 0 ? (n / grand) * 100 : 0);
  const label = sections
    .map((s) => `${TIER_META[s.tier].name} ${Math.round(share(s.total))} percent`)
    .join(", ");

  return (
    // `pb-3` rather than `pb-1`: this strip is the last thing in the panel, so
    // its bottom padding is the gap between the legend and the section's own
    // border -- not an inter-element gap like the `pt-1.5` above it. At 4px the
    // legend text sat on the rule.
    <div className="px-6 pb-3 pt-1.5">
      {/* The same disclosure the rail's `UsageBar` has, on the same primitive
          and with the same title shape -- hovering a token bar opens its
          figures, wherever the bar is. The trigger is the track *and* its
          legend, not the 12px track alone: the legend is the bar's own label,
          and a target that thin opens the card only by accident.

          The window label is inside the legend below, not on a line of its
          own above: it is one piece of context, and at ~250px per column a
          whole row for two words is space the panel does not have. */}
      <HoverCard
        title={`Token usage -- ${days} day${days === 1 ? "" : "s"}`}
        width={380}
        className="block"
        trigger={
          <>
            <Track sections={sections} share={share} label={label} grand={grand} days={days} />
            <Legend sections={sections} share={share} days={days} />
          </>
        }
      >
        <TierDetail sections={sections} share={share} />
      </HoverCard>

      {/* The attribution caveat used to live here, as a second line under the
          bar. It is gone from the strip and kept in the hover card only --
          the card is where someone goes to scrutinise a number, which is the
          moment the caveat matters, and a permanent two-line disclaimer under
          a six-figure bar was reading as noise rather than as a warning. The
          figures on the strip are already labelled by tier and by job, so
          nothing on screen now asserts something the card contradicts. */}
    </div>
  );
}

/** The bar itself: one solid segment per tier, and nothing finer.
 *
 * It used to subdivide each tier into one sliver per job, stepped down in
 * opacity. That was dropped: at ~250px per column seven tags render as seven
 * slivers inside three segments, which is a texture rather than a reading, and
 * the question this bar answers is "how is compute split across the three
 * machines". The per-job breakdown is not lost -- it is in the hover card's
 * `TierDetail`, with exact figures and shares, which is where a breakdown
 * belongs: asked for rather than always on. */
function Track({
  sections,
  share,
  label,
  grand,
  days,
}: {
  sections: readonly Section[];
  share: (n: number) => number;
  label: string;
  grand: number;
  days: number;
}) {
  return (
    <div
      className="flex h-3 overflow-hidden rounded-md bg-zinc-100 dark:bg-surface-hover"
      role="img"
      aria-label={
        grand > 0
          ? `Compute share over the last ${days} days: ${label}`
          : `No model spend recorded in the last ${days} days`
      }
    >
      {sections.map((section) => (
        // The hairline sits on the tier segment now that there are no job
        // slivers to carry it. It is still load-bearing: two tier colours
        // meeting edge to edge read as one wider band, and the separator is
        // the page's own ground rather than a line of its own.
        //
        // Keep fills opaque: dimming the neutral Cloud segment made it
        // disappear into the charcoal track (below the 3:1 graphic floor).
        <div
          key={section.tier}
          className={`h-full border-r border-zinc-50 last:border-r-0 dark:border-surface-reading ${TIER_FILL[section.tier]}`}
          style={{ width: `${share(section.total)}%` }}
        />
      ))}
    </div>
  );
}

/** The bar's label: each tier's name, total and share, with its jobs trailing.
 *
 * The job list is `truncate`d, and that is what the hover card is for -- the
 * legend answers "roughly how is this split" at a glance and the card answers
 * "what exactly", which is the same division of labour `UsageBar` draws
 * between its 264px strip and its own hover. */
function Legend({
  sections,
  share,
  days,
}: {
  sections: readonly Section[];
  share: (n: number) => number;
  days: number;
}) {
  return (
    // A legend, not a summary. It names which colour is which machine and
    // what share that machine took -- nothing else.
    //
    // It used to carry the tier's absolute total and then every job inside it
    // with its own figure, which restated the rows directly above it: a
    // reader who wanted "Searching 111.1K" had already read it in the column.
    // Those figures are not lost, they are in the hover card, which is where
    // a breakdown belongs -- asked for rather than always on.
    //
    // The window label shares this line rather than sitting on its own above
    // the bar. At ~250px per column the panel has no horizontal space to
    // spend on a line holding two words.
    <ul className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-zinc-500 dark:text-ink-secondary">
      <li className="whitespace-nowrap">
        Last {days} days
        {/* A real divider rather than a bullet: the window label is a
            different kind of thing from the three tiers after it, and a
            bullet would read as a fourth item in the list. */}
        {/* Inherits the list's ink rather than naming its own stop. An
            earlier draft dimmed it with a dark-mode zinc stop from the middle
            of the ramp, which measures 1.55:1 on black;
            `tests/test_design_tokens.py` caught it and the frontend build
            could not. Opacity dims it without introducing a colour anything
            has to measure -- and note that scan is TEXTUAL, so naming the
            offending utility even inside a comment re-trips it. */}
        <span aria-hidden="true" className="mx-1 opacity-50">
          |
        </span>
      </li>
      {sections.map((section) => (
        <li key={section.tier} className="flex items-center gap-1.5 whitespace-nowrap">
          <span
            aria-hidden="true"
            className={`inline-block h-2.5 w-2.5 shrink-0 rounded-[2px] ${TIER_MARK_EDGE} ${TIER_FILL[section.tier]}`}
          />
          <span className="font-medium text-zinc-800 dark:text-ink-heading">
            {TIER_META[section.tier].name}
          </span>
          <span>{Math.round(share(section.total))}%</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The hover's contents: the window's spend, cut THREE ways.
 *
 * **Written here rather than reusing `UsageBar`'s `UsageDetail`, and the
 * reason is not that the function is unexported.** That card is built on the
 * backend's `placement`, which is `Literal["local", "cloud"]` and has to stay
 * binary because it answers a privacy question (`hero/tiers.ts`). On-prem
 * spend is already folded into `cloud` there, so rendering it under this bar
 * would put a two-column breakdown beneath a three-column bar whose middle
 * segment appears in neither column -- the exact mis-reading the three-way
 * split exists to stop. Nothing about the Instinct box is recoverable from
 * those totals; the tier is derived in the UI from the registry prefix, and
 * only this component has it.
 *
 * One block per tier, always all four, in `TIER_ORDER` -- the card's rows
 * stand in the same order as the bar's segments and the panel's columns, so a
 * segment is found by position and not by matching a colour.
 *
 * Shares are of the GRAND total, in both the tier heading and every job row.
 * A per-tier share would make a job that is 90% of a 2% tier read as the
 * biggest line in the card.
 */
function TierDetail({
  sections,
  share,
}: {
  sections: readonly Section[];
  share: (n: number) => number;
}) {
  return (
    <div className="text-xs">
      {sections.map((section) => (
        <section
          key={section.tier}
          className="border-b border-zinc-100 px-3 py-2 dark:border-separator"
        >
          <h3 className="flex items-baseline gap-2">
            <span
              aria-hidden="true"
              className={`inline-block h-2 w-2 shrink-0 translate-y-px rounded-[2px] ${TIER_MARK_EDGE} ${TIER_FILL[section.tier]}`}
            />
            <span className="font-medium text-zinc-800 dark:text-ink-heading">
              {TIER_META[section.tier].name}
            </span>
            <span className="ml-auto shrink-0 tabular-nums text-zinc-600 dark:text-ink-secondary">
              {compact(section.total)} · {Math.round(share(section.total))}%
            </span>
          </h3>
          {/* The sub-line the columns above carry, repeated here on purpose:
              the card is portalled to `document.body` and can be read with the
              panel scrolled out of view, so "on the enterprise network" has to travel
              with the figure rather than sit next to where it came from. */}
          <p className="mt-0.5 text-zinc-500 dark:text-ink-secondary">
            {TIER_META[section.tier].where}
          </p>

          {section.jobs.length > 0 ? (
            <table className="mt-1.5 w-full">
              <thead>
                <tr className="border-b border-zinc-100 dark:border-separator text-zinc-500 dark:text-ink-secondary">
                  <th scope="col" className="py-1 text-left font-medium">
                    Job
                  </th>
                  <th scope="col" className="py-1 pl-3 text-right font-medium">
                    Tokens
                  </th>
                  <th scope="col" className="py-1 pl-3 text-right font-medium">
                    Share
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-separator">
                {section.jobs.map((job) => (
                  <tr key={job.tag} className="align-baseline">
                    <th
                      scope="row"
                      className="py-0.5 text-left font-normal text-zinc-600 dark:text-ink-secondary"
                    >
                      {activityLabel(job.tag)}
                    </th>
                    <td className="py-0.5 pl-3 text-right tabular-nums text-zinc-800 dark:text-ink-heading">
                      {compact(job.tokens)}
                    </td>
                    <td className="py-0.5 pl-3 text-right tabular-nums text-zinc-500 dark:text-ink-secondary">
                      {Math.round(share(job.tokens))}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            // Two different facts, never collapsed into one blank -- and
            // neither of them is a zero. "No jobs assigned" says the machine
            // is idle by configuration; "no spend recorded" says jobs point
            // here and none of them ran in the window. A `0` would claim they
            // ran and cost nothing, which is a third statement and a false one.
            <p className="mt-1.5 text-zinc-500 dark:text-ink-secondary">
              {section.assigned === 0
                ? "No jobs assigned to this machine."
                : "No spend recorded in this window."}
            </p>
          )}
        </section>
      ))}

      {/* Repeated from the strip's caption rather than left to it, and the
          duplication is deliberate: this card is where someone comes to
          scrutinise a figure, which makes it the worst place to omit what the
          figure is not. It also renders in a portal on `document.body`, so it
          can be read with the panel -- and its caption -- scrolled out of
          sight entirely. */}
      {/* No `border-t` of its own: every section above carries a `border-b`
          and this is no longer the last child, so one would double the rule. */}
      <p className="px-3 py-2 text-zinc-500 dark:text-ink-secondary">
        Counted against each job&rsquo;s current model — spend from before a job moved is shown
        against the machine it runs on now.
      </p>
    </div>
  );
}
