// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { ArrowsClockwise, Lightning, Lock, Scales, Warning } from "@phosphor-icons/react";
import { useAssignModel, useModels, useUsage } from "../../hooks/useApi";
import { setProfileApplying } from "../../hooks/useProfileApply";
import { useSyncState } from "../SyncListener";
import { activityLabel } from "../ModelPanel";
import { Select, type SelectOption } from "../ui/Select";
import { SkeletonLines } from "../ui/Skeleton";
import { ActivityLights } from "./ActivityLights";
import { TokenBar } from "./TokenBar";
import { useFlicker } from "./useFlicker";
import { MachineArt } from "./art";
import {
  activeProfile,
  displayTier,
  endpointModels,
  isFallbackOnly,
  JOB_ORDER,
  modelForTier,
  PROFILE_ORDER,
  PROFILES,
  type ProfileId,
} from "./profiles";
import {
  TIER_FILL,
  TIER_MARK_EDGE,
  TIER_META,
  TIER_ORDER,
  TIER_WASH,
  runningTags,
  tierOf,
  type Tier,
} from "./tiers";
import type { AvailableModel, ModelAssignment } from "../../lib/types";

/** One failed tag from `applyProfile`, carrying the server's own sentence
 * rather than a generic one -- see `refusalReason` at the bottom of this
 * file for why. */
interface ApplyFailure {
  tag: string;
  message: string;
}

/** Matches `useUsage`'s own default. Named because the caption says it out
 * loud, and a window the caption lies about is worse than no caption. */
const USAGE_DAYS = 7;

/** One phosphor glyph per profile, matching the mockup's lock/balance/bolt. */
const PROFILE_ICON: Record<ProfileId, typeof Lock> = {
  private: Lock,
  balanced: Scales,
  turbo: Lightning,
};

/**
 * Group the live assignments into the four columns, by `displayTier` rather
 * than `tierOf` alone.
 *
 * This used to be `tiers.ts`'s `groupByTier`, keyed on `tierOf` directly --
 * removed because that can never place a job under Agent Hub (`tiers.ts`
 * explains why `tierOf` must not be taught to). `displayTier` is the one
 * function that knows an active profile can route a tag to `"agenthub"` even
 * though its model is indistinguishable from `"local"` at the API.
 *
 * A tier with no jobs still gets its entry, so the panel always renders four
 * columns. Dropping an empty column would make the layout jump when the last
 * job leaves it, and would quietly hide the fact that nothing runs there.
 */
function groupByDisplayTier(
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
  /** The profile being applied right now, if any -- see `displayTier`'s own
   * `override` doc for why the columns must answer from it rather than from
   * assignments that are still moving. */
  override?: ProfileId | null,
): Record<Tier, ModelAssignment[]> {
  const groups = {} as Record<Tier, ModelAssignment[]>;
  for (const tier of TIER_ORDER) groups[tier] = [];
  for (const row of assignments) {
    const tier = displayTier(row.tag, assignments, cloudProvider, override);
    if (tier) groups[tier].push(row);
  }
  return groups;
}

/**
 * The hero band: three machines, and which job is running on each.
 *
 * This replaces reading a flat list of task tags and mentally joining each
 * one to a model name to work out where it runs. The question people actually
 * have is the privacy one -- what is leaving this laptop right now -- and a
 * list ordered by tag cannot answer it at a glance no matter how it is
 * styled. Three columns answer it by being three columns.
 *
 * Everything here is derived from the live assignments (`tiers.ts`), never
 * from a fixed table: a user can move any job to any model, from the profile
 * row above the columns or the per-job picker in the JOBS section below,
 * either of which re-sorts the columns under their hand.
 *
 * **An endpoint can be unreachable, and this file must survive that rather
 * than route around it.** `PUT /models/{tag}` 422s for any model missing
 * from Lemonade's catalogue (`models/assignments.py:_reject_unassignable`),
 * which is correct server behaviour. The on-prem tier spent a day in exactly
 * that state -- `instinct-coder` is published under a CA `lemond` cannot
 * verify, so it discovered nothing and every on-prem assignment was refused;
 * `tiers.ts: ON_PREM_PROVIDER` carries the measurements and the switch to
 * `amdonprem`. The same can happen to any tier at any time, so this file's
 * job is to apply whatever it can and say clearly what it could not --
 * `applyProfile`'s
 * per-tag failure collection and `isFallbackOnly`'s `Unavailable` state both
 * exist for that one fact.
 */
export function WorkerEndpoints() {
  const { data, isLoading, error } = useModels();
  const usage = useUsage(USAGE_DAYS);
  const sync = useSyncState();
  const assign = useAssignModel();
  const [applying, setApplying] = useState(false);
  const [applyFailures, setApplyFailures] = useState<ApplyFailure[]>([]);
  /**
   * The profile the user last asked for, and the shipped default until they
   * ask for one.
   *
   * A fallback, never the answer: `activeProfile` still wins wherever the
   * live assignments match a table, so the control reports what is actually
   * assigned rather than what was last clicked. This only covers the case
   * that used to render nothing pressed at all -- assignments matching no
   * table, which happens after a per-job picker change or a profile apply
   * that some tags refused (this machine refuses every on-prem one; see the
   * module doc). Showing the profile the user asked for there is better than
   * showing none: the warning beside the control already says which jobs did
   * not move, so the two together read as "you asked for this, and this part
   * of it did not land".
   *
   * `"balanced"` is the seed because it is what the shipped config already
   * assigns -- on a fresh install `activeProfile` returns it anyway, so this
   * agrees with the derivation rather than overriding it.
   */
  const [chosen, setChosen] = useState<ProfileId>("balanced");
  /** Which tag `applyProfile` is waiting on right now, or null. One at a
   * time by construction -- the loop is sequential -- so this is a single
   * value rather than a set. */
  const [pendingTag, setPendingTag] = useState<string | null>(null);

  if (isLoading) return <SkeletonLines count={4} />;
  // Same rule as `ModelPanel`: a models outage must not take the pane down.
  if (error || !data) return null;

  /**
   * The profile whose routing the panel should DRAW right now, while its
   * assignments are still being moved -- or null when nothing is in flight.
   *
   * **This is what makes the columns gray out on the click rather than on the
   * last `PUT`.** `applyProfile` walks eight tags one request at a time and a
   * model that has to load first makes a single one take seconds; for all of
   * that time the live assignments still match the profile being left, so
   * every derivation below -- which column a job sits in, and therefore which
   * columns are active -- reported the OLD machines as the lit ones. A user
   * clicking Turbo watched the laptop and on-prem columns stay bright for the
   * length of the whole loop.
   *
   * Set from `chosen`, which `applyProfile` records BEFORE its first request
   * goes out, so the first render after the click already carries it.
   */
  const pendingProfile = applying ? chosen : null;
  const groups = groupByDisplayTier(data.assignments, data.cloud_provider, pendingProfile);
  const running = runningTags(sync.live?.stages);
  const profile = pendingProfile ?? activeProfile(data.assignments, data.cloud_provider) ?? chosen;
  const endpointCount = TIER_ORDER.filter((tier) => groups[tier].length > 0).length;

  /** Move every tag to the profile's routing, one assignment at a time.
   *
   * Sequential and awaited: `useAssignModel`'s response rewrites the whole
   * models cache (`onSuccess` in `useApi.ts`), so firing all eight at once
   * would have each response's cache write race the others. `data` is read
   * once per tag rather than refetched between steps, which is safe because
   * each tag's own current target cannot change from a *different* tag's
   * assignment landing.
   *
   * **Every tag is attempted, never aborted on the first refusal.** This
   * used to be one `try` wrapping the whole loop, so a single 422 from an
   * unreachable endpoint (see this file's module doc) threw and skipped
   * every tag after it in `JOB_ORDER`.
   * Measured consequence: Private and Balanced differ only in `rank`/
   * `code_review`/`chat`, which sort after `summarize`, so both profiles
   * died on `summarize`'s refusal and produced visibly identical state.
   * Each tag now gets its own `try`, and failures are collected rather than
   * thrown so the loop keeps going. */
  async function applyProfile(id: ProfileId): Promise<void> {
    // Recorded before the first request, not after the last: if some tags
    // refuse, the live assignments will match no table and `activeProfile`
    // will answer null, and this is then the only record of what was asked
    // for.
    setChosen(id);
    setApplying(true);
    // Published outside this component as well as held locally: the Sync
    // button is `ChatView`'s, a sibling of this panel, and it must not start
    // a run against a routing table that is half-moved. See
    // `hooks/useProfileApply.ts`.
    setProfileApplying(true);
    const failures: ApplyFailure[] = [];
    try {
      const routing = PROFILES[id].routing;
      for (const tag of JOB_ORDER) {
        const target = modelForTier(
          routing[tag],
          data!.available,
          data!.assignments,
          data!.cloud_provider,
        );
        const row = data!.assignments.find((a) => a.tag === tag);
        if (!target || !row || row.target === target) continue;
        // Announced per tag, not once for the whole run. A model that has to
        // be loaded before it can answer makes a single `PUT` take seconds,
        // and the loop is sequential, so without this the panel sits still
        // for the length of up to eight of them with nothing moving. The
        // JOBS row for this tag shows a spinner where its model name is --
        // which is also the row whose value is about to change, so the wait
        // is marked on the thing being waited for.
        setPendingTag(tag);
        try {
          await assign.mutateAsync({ tag, model: target });
        } catch (err) {
          failures.push({ tag, message: refusalReason(err, tag) });
        }
      }
    } finally {
      setPendingTag(null);
      setApplying(false);
      // Outside React's state, so this releases the Sync button even if this
      // panel has unmounted meanwhile -- demo mode can be switched off
      // mid-apply, and the loop above keeps running regardless.
      setProfileApplying(false);
      setApplyFailures(failures);
    }
  }

  return (
    <section
      // `shrink-0` so the panel keeps its own height inside `ChatView`'s
      // column flex, and the artwork rather than the transcript below absorbs
      // a short window. See the height note further down for the other half.
      //
      // **The bottom rule is a region boundary, not a row divider, and it is
      // the only `border-b-2` in the app on purpose.** This is the one line
      // separating the hero panel from the stream below it; everything else
      // that draws a rule here is separating two rows of the same thing.
      //
      // Light keeps its original rule; dark uses the essential boundary token.
      // This region boundary stays stronger than the decorative row separators.
      // Contrast is checked against the current reading surface by the tests.
      className="shrink-0 border-b-2 border-zinc-300 dark:border-control"
      aria-label="Worker Endpoints"
    >
      {/* `pt-4` rather than `pt-3`: the control grew from ~24px to ~40px
          tall, and at the old padding it sat hard against the window chrome
          above it. The header below keeps its own `pt-3`, so the gap under
          the control is unchanged. */}
      <div className="flex items-center justify-center gap-1.5 px-6 pt-4">
        <ProfileRow
          active={profile}
          applying={applying}
          pending={pendingProfile}
          onChoose={applyProfile}
        />
        {/* Same icon-plus-tooltip pattern `JobsRow`'s own `refusalReason` used,
            but naming every stranded tag rather than a generic sentence: a
            profile apply can refuse some tags and still land the rest (see
            `applyProfile` above), so "could not apply profile" would hide
            which jobs actually stayed put. */}
        {applyFailures.length > 0 && (
          <span
            role="img"
            className="shrink-0 text-warn"
            aria-label={describeApplyFailures(applyFailures)}
            title={describeApplyFailures(applyFailures)}
          >
            <Warning size={12} aria-hidden="true" />
          </span>
        )}
      </div>

      {/* `text-accent-ink`, not a hand-picked tint, and not a brand colour
          used directly as ink (a scan in `tests/test_design_tokens.py`
          forbids that outright, and forbids naming it here too -- only a
          line *starting* with a comment marker reads as prose to it).
          Brand gold is 2.30:1 on the light ground and illegible there, and
          darkening it to compensate is the one move the brand sheet forbids
          (`docs/design_language.md`). `--color-accent-ink` is the permitted
          form of the same idea -- a *tint of black* resolved per appearance,
          true gold on the dark ground and `#1F1F1F` on the light one. This
          column carries no background of its own (`App.tsx`'s `<main>`), so
          the ground here is the body's: 16.48:1 light, 9.14:1 dark, both
          pinned by `tests/test_design_tokens.py`. `ChatView`'s stream header
          uses the same classes for the same reason. */}
      <header className="flex items-baseline gap-2.5 px-6 pb-2.5 pt-3">
        <h2 className="text-[13px] font-bold uppercase tracking-[0.06em] text-accent-ink">
          Worker Endpoints
        </h2>
        <p className="text-xs text-zinc-500 dark:text-ink-secondary">
          {PROFILES[profile].subtitle}
        </p>
      </header>

      <div className="grid grid-cols-4 items-stretch">
        {TIER_ORDER.map((tier) => (
          <Column
            key={tier}
            tier={tier}
            rows={groups[tier]}
            available={data.available}
            assignments={data.assignments}
            cloudProvider={data.cloud_provider}
            running={running}
          />
        ))}
      </div>

      <JobsSection
        assignments={data.assignments}
        available={data.available}
        cloudProvider={data.cloud_provider}
        running={running}
        endpointCount={endpointCount}
        pendingTag={pendingTag}
        pendingProfile={pendingProfile}
      />

      <TokenBar
        byTag={usage.data?.by_tag}
        assignments={data.assignments}
        tierFor={(tag) => displayTier(tag, data.assignments, data.cloud_provider, pendingProfile)}
        days={USAGE_DAYS}
      />
    </section>
  );
}

/** The centered segmented control above the header: Private | Balanced |
 * Turbo, exactly one pressed when the live assignments match its table. */
function ProfileRow({
  active,
  applying,
  pending,
  onChoose,
}: {
  // Never null: the caller falls back to the last profile the user asked
  // for, seeded to the shipped default, so exactly one segment is always
  // pressed.
  active: ProfileId;
  applying: boolean;
  /**
   * The profile being applied right now, or null -- which segment spins.
   *
   * Still separate from `active` even though the caller now reports the
   * clicked profile as active for the length of an apply (see
   * `pendingProfile`): "which segment is pressed" and "which segment is
   * working" are different questions, and only the second one ends when the
   * loop does.
   */
  pending: ProfileId | null;
  onChoose: (id: ProfileId) => void;
}) {
  return (
    // A TRACK with a chip sliding in it, not three cells sharing borders.
    // That is the whole structural difference from the first version: the
    // segments no longer carry `border-l` dividers, because the selected
    // state is now a filled chip with its own rounded edges and a divider
    // beside it reads as a seam through the chip. The track's `p-1` is what
    // lets the chip sit *inside* rather than flush, which is what makes the
    // selection look like an object rather than a shaded cell.
    <div
      role="group"
      aria-label="Routing profile"
      className="inline-flex gap-1 rounded-xl border border-zinc-200 bg-zinc-100 p-1 dark:border-separator dark:bg-surface-recessed"
    >
      {PROFILE_ORDER.map((id) => {
        // The spinner REPLACES the profile's own glyph rather than sitting
        // beside it, so the chip neither grows nor reflows its label when a
        // run starts. Same icon and `animate-spin` as the JOBS rows and the
        // Sync button -- one appearance for "working" across the app.
        const Icon = pending === id ? ArrowsClockwise : PROFILE_ICON[id];
        const pressed = active === id;
        return (
          <button
            key={id}
            type="button"
            aria-pressed={pressed}
            disabled={applying}
            onClick={() => onChoose(id)}
            // Light keeps the inverted chip; dark uses a softer fill and an
            // accessible ring so selection stays distinct from pointer hover.
            className={`flex items-center gap-2 rounded-lg px-4 py-1.5 text-sm font-semibold transition-colors disabled:pointer-events-none disabled:opacity-60 ${
              pressed
                ? "bg-zinc-900 text-white dark:bg-surface-hover dark:text-ink-primary dark:ring-1 dark:ring-control"
                : "text-zinc-600 hover:bg-white dark:text-ink-secondary dark:hover:bg-surface-hover"
            }`}
          >
            <Icon
              size={15}
              aria-hidden="true"
              className={pending === id ? "animate-spin" : ""}
            />
            {PROFILES[id].label}
          </button>
        );
      })}
    </div>
  );
}

/** The column wash, built as a string because its alpha stops are arithmetic
 * on one value. Full strength behind the machine, already fading where the
 * tier label starts, gone before the column ends -- so the three columns have
 * three atmospheres without a hard edge anywhere near the text. */
function washGradient(rgb: string, alpha: number): string {
  return [
    "linear-gradient(to bottom",
    `rgba(${rgb}, ${alpha}) 0%`,
    `rgba(${rgb}, ${alpha}) 30%`,
    `rgba(${rgb}, ${alpha * 0.55}) 52%`,
    `rgba(${rgb}, ${alpha * 0.22}) 72%`,
    `rgba(${rgb}, 0) 94%)`,
  ].join(", ");
}

function Column({
  tier,
  rows,
  available,
  assignments,
  cloudProvider,
  running,
}: {
  tier: Tier;
  rows: ModelAssignment[];
  available: AvailableModel[] | undefined;
  assignments: readonly ModelAssignment[];
  cloudProvider: string | undefined;
  /** The tags executing right now (`tiers.ts: runningTags`) -- the same set
   * the JOBS squares read, so a column's strip and its own job squares light
   * together. */
  running: Set<string>;
}) {
  const active = rows.length > 0;
  // Is any job ON THIS MACHINE executing this second? The strip reads this;
  // the state word and the dot read `active` instead, and the two differ on
  // purpose -- see the strip's own comment below.
  const busy = rows.some((row) => running.has(row.tag));
  // A tier with no live assignment can still be reachable (a model just
  // hasn't been routed there yet) or genuinely unreachable on this machine
  // (no provider registration exists, so `PUT /models/{tag}` 422s on the
  // first try -- this file's module doc). `isFallbackOnly` is the same
  // check `modelForTier` makes before it has to invent a name: neither a
  // live assignment nor the catalogue holds a model on this tier.
  const unavailable = !active && isFallbackOnly(tier, available, assignments, cloudProvider);
  // "Active"/"Ready"/"Unavailable": the column's state is about assignment,
  // not live traffic -- the JOBS section below carries the per-job running
  // flicker, so this word only has to answer "is anything pointed at this
  // machine at all, and could it be". The dot keeps the tier's own fill,
  // grey when nothing is assigned -- unchanged for "Unavailable" too, since
  // this is a quiet signal, not a restyle.
  //
  // **"Ready", not "Idle".** The resting state of a worker here is
  // availability, not inactivity: "idle" reads as the machine having nothing
  // to offer rather than nothing to do right now, which is the opposite of
  // what an empty column means when the endpoint is perfectly healthy. The
  // distinction is load-bearing beside "Unavailable", which is the word for
  // a machine that genuinely cannot take work. This panel used the same pair
  // before the profile rewrite and the reasoning did not change with it.
  const state = active ? "Active" : unavailable ? "Unavailable" : "Ready";
  const wash = TIER_WASH[tier];
  const alpha = { light: active ? 0.085 : 0.055, dark: active ? 0.15 : 0.09 };
  const pct = Math.round((rows.length / JOB_ORDER.length) * 100);

  return (
    // Named group rather than a bare div: the column is the unit of meaning
    // here -- "these jobs run on this machine" -- and without the name a
    // screen reader reads the column with no indication of which of the
    // three it is.
    <div
      role="group"
      aria-label={TIER_META[tier].name}
      className="relative flex min-w-0 flex-col"
    >
      {/* The column divider, as a 1px layer rather than a `border-l`.

          A border cannot hold a gradient, and this one has to: it used to run
          at full strength to the bottom of the column while everything beside
          it -- the artwork's mask, the wash -- dissolved on the way down, so
          the rules were the one thing anchoring a panel built to fade out.

          Held solid behind the artwork, then gone before the column ends, so
          it disappears at roughly the height the wash does. Not rendered at
          all on the first column, where there is nothing to its left to
          divide; `first:border-l-0` used to do that job. */}
      {tier !== TIER_ORDER[0] && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 left-0 z-0 w-px bg-linear-to-b from-zinc-100 from-40% to-transparent to-92% dark:from-zinc-800"
        />
      )}
      {/* Two layers rather than one with a per-appearance custom property: the
          cloud wash changes *hue* between appearances, not just alpha -- a
          slate that reads as distance on white has to be lifted to glow on
          black -- and a single inline style cannot carry two. */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 z-0 dark:hidden"
        style={{ background: washGradient(wash.light, alpha.light) }}
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 z-0 hidden dark:block"
        style={{ background: washGradient(wash.dark, alpha.dark) }}
      />

      {/* **Fluid, not the mockup's fixed 236px.**

          The original reason was a full-window band: it had to leave room for
          `RightDock`'s `basis-1/3` agenda strip at the 680px `minHeight`. That
          reason is gone -- the panel now sits inside the centre column only
          (`views/ChatView.tsx`), so the rail and the dock are unaffected by
          its height. The fluid sizing is kept for the reason that outlived it:
          what it competes with now is the transcript, and at the 680px floor a
          fixed 236px of artwork plus this panel's text leaves too little of
          the conversation on screen to be worth reading.
          `flex-1` cannot do it -- this is a `shrink-0` child, so it has no
          height to grow into and no sibling to take it from. `clamp` against
          `vh` ties the artwork to the only thing that actually varies.

          Note the image is bounded by WIDTH here too, which it was not when
          this spanned the window: the centre column is `1fr` between a 56px
          rail and a 480px dock, so each of the three columns is ~250px at a
          1280px window and the photograph letterboxes inside this box rather
          than filling it. `MachineArt` reproduces that letterbox geometry
          exactly, because its glow is positioned against the image's box and
          not against this one. */}
      <div className="relative z-10" style={{ height: "clamp(84px, 20vh, 236px)" }}>
        <MachineArt tier={tier} dimmed={!active} />
      </div>

      <div className="relative z-20 flex flex-1 flex-col px-5 pb-4">
        {/* The tier header is two blocks, not one line: the machine on the
            left, its state on the right. Dimmed as a block when idle, so the
            column reads as off rather than merely quiet. */}
        {/* **The idle column dims its ARTWORK, never its words.** The obvious
            move -- drop the text a stop or two -- has no legal form on the
            dark ground: zinc stops 400, 500 and 600 measure 3.94:1, 2.37:1
            and 1.55:1 against this app's ramp, all under the 4.5:1 text
            floor, and `tests/test_design_tokens.py` scans the whole tree for
            muted ink at exactly those three. The house muted ink (stop 300)
            is the last legible one, so "quieter but still readable" is not
            available in dark mode at all.

            Light mode COULD carry it, and deliberately does not: a column
            whose text fades on white and holds on black is two different
            components. The idle signal is the greyscaled machine, the grey
            dot and the state word itself -- three carriers, none of them a
            contrast reduction. `docs/design_language.md`'s rule that slot
            symmetry is not contrast symmetry is the same idea seen from the
            other side. */}
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-zinc-800 dark:text-ink-heading">
              {TIER_META[tier].name}
            </div>
            <p className="mt-0.5 truncate text-xs text-zinc-500 dark:text-ink-secondary">
              {TIER_META[tier].where}
            </p>
          </div>
          {/* The state word and the strip, as one right-aligned stack --
              `items-end`, so both sit flush with the column's right edge and
              the sockets line up under the word they cross-reference. Putting
              the strip on the left-hand sub-line instead was tried and
              reported as misaligned: that block ends wherever the state badge
              begins, which is not the column edge. */}
          <div className="flex shrink-0 flex-col items-end gap-2">
            <span
              className="flex items-center gap-1.5 text-xs text-zinc-500 dark:text-ink-secondary"
              title={unavailable ? "No model for this endpoint is installed on this machine." : undefined}
            >
              <span
                aria-hidden="true"
                className={`h-[7px] w-[7px] rounded-full ${TIER_MARK_EDGE} ${active ? TIER_FILL[tier] : "bg-zinc-200 dark:bg-surface-hover"}`}
              />
              <b className="font-semibold text-zinc-800 dark:text-ink-heading">{state}</b>
            </span>
            {/* `busy`, not `active`: the strip flickers only while a job
                assigned to THIS machine is actually executing. It is the same
                `runningTags` set that lights the little square beside a job's
                name in the JOBS table below, so the two always agree -- a
                column's strip is on exactly when one of its own job squares
                is. Driving it from `active` instead (which is only "something
                is assigned here") left every column flickering all day, which
                is what got reported. */}
            <ActivityLights
              active={busy}
              tier={tier}
              // Its own word, not the column's: the strip is about live work
              // and the dot above it is about assignment, so announcing
              // "Ready" over a flickering strip would describe the wrong
              // thing to the one reader who cannot see it.
              state={busy ? "Working" : state}
            />
          </div>
        </div>

        {/* The per-column job list is gone -- every job now lives once, in
            the full-width JOBS section below the three columns. What stays
            here is a load readout: how much of the whole board this machine
            is carrying. */}
        <div className="mt-3.5">
          <div
            role="img"
            aria-label={`${rows.length} of ${JOB_ORDER.length} jobs, ${pct} percent`}
            className="h-[3px] w-full overflow-hidden rounded-full bg-zinc-200 dark:bg-surface-hover"
          >
            <div className={`h-full ${TIER_FILL[tier]}`} style={{ width: `${pct}%` }} />
          </div>
          {/* Same ink idle or active, for the reason above the tier header. */}
          <p className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
            {rows.length} of {JOB_ORDER.length} jobs · {pct}%
          </p>
        </div>
      </div>
    </div>
  );
}

/** One job, in the full-width JOBS section: the flickering square, its name,
 * which machine it runs on, and a picker for the exact model.
 *
 * The picker itself -- `value`, the `target`-not-`model` comment, the
 * disabled-while-pending guard, the refusal tooltip -- is recovered from
 * this file's own prior `JobRow` (before the per-job list was briefly
 * replaced with a static reading surface) rather than rewritten, because
 * that version had already worked through the traps below. */
function JobsRow({
  tag,
  row,
  tier,
  choices,
  isRunning,
  /** Which half of the six-track grid this row occupies. Only effect is the
   * gutter beside the centre divider. */
  half,
  /** This row's own `PUT` is in flight, driven from the profile loop above
   * rather than from this row's picker. The row cannot see that mutation --
   * it belongs to `WorkerEndpoints`' `useAssignModel`, not this one -- so it
   * has to be told. */
  applying,
}: {
  tag: string;
  row: ModelAssignment | undefined;
  tier: Tier | undefined;
  choices: SelectOption[];
  isRunning: boolean;
  half: "left" | "right";
  applying: boolean;
}) {
  // `useFlicker` rather than a local timer: one timing rule for every
  // activity light in the panel, so two lights three inches apart never read
  // as two different tempos for one idea of "busy".
  const [squareLit] = useFlicker(1, isRunning);
  const assign = useAssignModel();
  const pending = applying || assign.isPending;

  // `className="contents"` rather than a real box: the `<li>` still carries
  // list semantics (so `.closest("li")` keeps working, and `role="list"`/
  // `role="listitem"` stays intact for assistive tech), but its three
  // children become direct children of `JobsSection`'s grid -- which is what
  // lets every row in a half share the same three column tracks, and so
  // what makes every model dropdown in that half start at the same x
  // regardless of how long the job name or endpoint name next to it is.
  return (
    <li className="contents">
      {/* Column 1: the running square (always rendered, so a job starting
          or stopping never shifts the row -- "reserves its cell" below), the
          job name, and the refusal icon. The icon sits here rather than
          beside the picker for the same reason the old flex layout put it
          after the label: the `<Select>` has already snapped back to its old
          value by the time this renders, so a mark next to the picker would
          point at a value that is already fine again. */}
      <span
        className={`flex min-w-0 items-center gap-1.5 ${half === "right" ? "pl-3" : ""}`}
      >
        <span
          aria-hidden="true"
          className={`h-[7px] w-[7px] shrink-0 rounded-[2px] border ${
            isRunning && squareLit && tier
              ? `${TIER_MARK_EDGE} ${TIER_FILL[tier]}`
              : "border-zinc-200 dark:border-control"
          }`}
        />
        <span
          className={`min-w-0 truncate text-[13px] text-zinc-800 dark:text-ink-heading ${
            isRunning ? "font-semibold" : ""
          }`}
        >
          {activityLabel(tag)}
        </span>
        {assign.isError && (
          <span
            role="img"
            className="shrink-0 text-warn"
            aria-label={refusalReason(assign.error, tag)}
            title={refusalReason(assign.error, tag)}
          >
            <Warning size={12} aria-hidden="true" />
          </span>
        )}
      </span>

      {/* Column 2: the picker. Same column track across every row in this
          half, so this is where the alignment the brief asks for actually
          lands. */}
      {row ? (
        // `row.target`, not `row.model`: the registry name is what `choices`
        // carries and what `PUT /models/{tag}` takes. Keying on the bare
        // model name means a cloud row's current choice is never found in
        // the list, so nothing is ever ticked (`ModelPanel.tsx` records the
        // same trap for its own picker).
        //
        // **This un-presses the profile row above on purpose.** Once this
        // picker moves a tag off its profile's table, `activeProfile`
        // (`profiles.ts`) stops matching any profile and the segmented
        // control shows nothing pressed -- that is the documented design in
        // `profiles.ts`'s own `activeProfile` doc, not a bug this row needs
        // to paper over.
        <span className="flex min-w-0 items-center gap-1">
          {/* Spinner on the MODEL, not on the profile row. A `PUT` that has
              to load a model before it answers takes seconds, and the loop
              is sequential, so the one thing a reader wants is which job is
              being moved right now. `ArrowsClockwise` + `animate-spin` is
              the same pairing `ResyncButton` uses, so "work in progress"
              looks the same everywhere in the app.

              `aria-hidden` with a `title`: the picker beside it already
              carries an accessible name for this row, and announcing a
              second control called "changing" would read as two widgets. */}
          {pending && (
            <ArrowsClockwise
              size={11}
              aria-hidden="true"
              className="shrink-0 animate-spin text-zinc-500 dark:text-ink-secondary"
            >
              <title>{`Changing the model for ${activityLabel(tag)}...`}</title>
            </ArrowsClockwise>
          )}
          <Select
            value={row.target}
            options={choices}
            onChange={(model) => {
              if (model !== row.target) assign.mutate({ tag, model });
            }}
            // Disabled while EITHER this row's own change or the profile
            // loop's is in flight: a second choice landing on the first
            // one's rollback would store an assignment nobody made.
            disabled={pending}
            ariaLabel={`Model assigned to ${tag}`}
            className="min-w-0 flex-1 font-mono text-xs text-zinc-500 dark:text-ink-secondary"
          />
        </span>
      ) : (
        <span className="min-w-0 truncate text-right font-mono text-xs text-zinc-500 dark:text-ink-secondary">
          --
        </span>
      )}
      {/* Column 3: the endpoint, as a dot plus ordinary text -- no border, no
          background, no second inner swatch. The bordered chip this replaced
          added one rectangle per row and shifted width with the endpoint
          name, which is exactly what kept the model dropdowns beside it from
          lining up.

          **Last, and right-aligned.** It sat between the job name and the
          picker through several revisions, on the argument that the endpoint
          is the privacy answer this panel exists to give and should not
          follow an implementation detail. In the built layout that reasoning
          lost to the measurement: with the name column `auto` and the
          endpoint between, every short row left a band of empty space with
          the label floating in it, and the pickers -- the one control here --
          were squeezed to 9rem. Put last against a right edge, the labels
          form a column of their own and the picker gets the width.

          `justify-end` on top of the track, because the track is the elastic
          one: without it the label would sit at the left of whatever space
          the picker did not take, which is the floating-in-a-gap problem
          again, one column over. */}
      <span
        className={`flex min-w-0 items-center justify-end gap-1.5 text-xs text-zinc-600 dark:text-ink-secondary ${
          half === "left" ? "pr-3" : ""
        }`}
      >
        {tier && (
          <>
            <span
              aria-hidden="true"
              className={`h-2 w-2 shrink-0 rounded-[2px] ${TIER_MARK_EDGE} ${TIER_FILL[tier]}`}
            />
            <span className="truncate">{TIER_META[tier].name}</span>
          </>
        )}
      </span>

    </li>
  );
}

/** What a job could be moved to -- recovered verbatim (bar the rename) from
 * this file's own prior `modelOptions`. `ModelPanel`'s version is not
 * exported, and the icon-less `hint` here differs on purpose: a job row
 * already sits in a tier-tinted chip of its own, so the picker's job is to
 * say which of the *four* machines a model lives on, not to repeat it with
 * another swatch. */
function modelOptions(
  available: AvailableModel[] | undefined,
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
): SelectOption[] {
  // Each candidate carries the server's `placement` alongside its name, so
  // the tier below is resolved from the row rather than parsed back out of
  // the string. A name on its own is not enough: `Qwen3-0.6B-GGUF` is a local
  // model whose version number contains a dot, and `tierOf` reading that dot
  // as a provider separator is what put four jobs on it under the Cloud
  // heading (`tiers.ts`, rule 0).
  const candidates: { model: string; placement?: string }[] = available?.length
    ? available.map((row) => ({ model: row.model, placement: row.placement }))
    : Array.from(
        new Map(
          assignments.map((row) => [row.target, { model: row.target, placement: row.placement }]),
        ).values(),
      ).sort((a, b) => a.model.localeCompare(b.model));

  // **Union, not just `available` -- this is the one-way door.** An endpoint
  // whose provider discovers nothing appears in `available` only while some
  // tag is assigned to it: `api/routes/models.py:103-122` merges config's
  // current assignments in as a floor, and discovery contributes no rows.
  // On-prem is in exactly that state here. So a picker built from `available`
  // alone loses the endpoint the instant its last job leaves, and nothing in
  // the UI can offer it back -- which is precisely what happened when a
  // profile click moved `summarize` to the cloud.
  //
  // The server may still refuse one of these (the 422 the on-prem literal
  // gets today). That is correct and already visible through the row's own
  // `refusalReason` tooltip; a picker that hides a legitimate choice because
  // the attempt might fail is the failure mode this comment exists to stop.
  const offered = new Set(candidates.map((row) => row.model));
  for (const model of endpointModels()) {
    if (!offered.has(model)) {
      offered.add(model);
      // No `placement`: these are literals, not server rows. Every one of
      // them is a registry name whose prefix `tierOf` reads correctly, which
      // is why the name-only path is safe for exactly this set and not in
      // general.
      candidates.push({ model });
    }
  }

  const rows = candidates
    .map((row) => ({
      model: row.model,
      tier: tierOf(row.model, cloudProvider, row.placement),
    }))
    // Re-sorted because the appended names arrived after every catalogue row
    // regardless of tier, and `dividedAbove` below reads adjacency: an
    // out-of-order row draws a divider mid-section and none where the section
    // actually changes.
    .sort((a, b) => {
      const byTier = TIER_ORDER.indexOf(a.tier) - TIER_ORDER.indexOf(b.tier);
      return byTier !== 0 ? byTier : a.model.localeCompare(b.model);
    });
  return rows.map((row, index) => ({
    value: row.model,
    hint: TIER_META[row.tier].name,
    dividedAbove: index > 0 && row.tier !== rows[index - 1].tier,
  }));
}

/** The full-width JOBS list: all eight tags, always in `JOB_ORDER`, each
 * naming the machine it runs on and carrying the picker for its model. */
function JobsSection({
  assignments,
  available,
  cloudProvider,
  running,
  endpointCount,
  /** The tag whose `PUT` the profile loop is waiting on, or null. */
  pendingTag,
  /** The profile being applied, or null. Carried so a job's endpoint chip
   * moves with the columns above it: the two read the same `displayTier`, and
   * a chip still naming the old machine beside a column that has already gone
   * grey is the disagreement this panel exists to avoid. */
  pendingProfile,
}: {
  assignments: readonly ModelAssignment[];
  available: AvailableModel[] | undefined;
  cloudProvider: string | undefined;
  running: Set<string>;
  endpointCount: number;
  pendingTag: string | null;
  pendingProfile: ProfileId | null;
}) {
  const byTag = new Map(assignments.map((row) => [row.tag, row]));
  const choices = modelOptions(available, assignments, cloudProvider);
  function renderTag(tag: string, index: number) {
    const row = byTag.get(tag);
    const tier = displayTier(tag, assignments, cloudProvider, pendingProfile);
    return (
      <JobsRow
        key={tag}
        tag={tag}
        row={row}
        tier={tier}
        choices={choices}
        isRunning={running.has(tag)}
        applying={pendingTag === tag}
        // Even index is the left half, odd the right -- the grid is
        // row-major over six tracks, so parity IS the half. Passed down so
        // the gutter beside the divider is an explicit class on the cell
        // that needs it, rather than an `nth-child` arbitrary variant: the
        // selector worked, but a layout whose gutters silently vanish if
        // Tailwind ever declines to emit a compound variant is not worth the
        // brevity.
        half={index % 2 === 0 ? "left" : "right"}
      />
    );
  }

  return (
    <div className="border-t border-zinc-200 px-6 pb-1 pt-3 dark:border-separator">
      <div className="flex items-baseline justify-between">
        <h3 className="text-[13px] font-bold uppercase tracking-[0.06em] text-accent-ink">
          Jobs
        </h3>
        <p className="text-xs text-zinc-500 dark:text-ink-secondary">
          {JOB_ORDER.length} jobs · {endpointCount}{" "}
          {endpointCount === 1 ? "endpoint" : "endpoints"}
        </p>
      </div>

      {/* **One six-track grid spanning both halves, not two independent
          three-track ones.** The split version let each half size its own
          columns from only its own rows, and the halves do not carry
          comparable content: the right-hand names are shorter ("Searching"
          against "Ranking sources"), so its elastic endpoint track absorbed
          the difference and opened a visible gap between picker and label
          that the left half did not have. Sharing the tracks is what puts
          all six columns on the same lines.

          The cost is the one the split was protecting against, and it is
          worth stating: a long job name now widens column 1 for BOTH halves.
          With a closed eight-item vocabulary (`JOB_ORDER`) that is a fixed,
          inspectable layout rather than a risk.

          `JOB_ORDER` fills it row-major with no interleaving arithmetic --
          each row is `contents`, so three cells land per job and the pairs
          fall out of document order. Eight jobs fill four rows exactly; an odd
          count would leave the last row's right half empty, which is correct.

          No `divide-y` in this section -- rows separate by row-gap alone now
          that the per-row border felt overbearing. The rule between the
          halves is drawn as an absolutely positioned layer rather than a
          `border-l`, because there is no longer an element spanning one half
          to hang it on; `Column` above draws its dividers the same way and
          for the same reason. It is a region boundary, not a row divider --
          the distinction the panel's own `border-b-2` draws at the top of
          this file. */}
      <div className="relative mt-2">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 left-1/2 w-px bg-zinc-200 dark:bg-surface-hover"
        />
        <ul
          role="list"
          className="grid grid-cols-[auto_minmax(0,11rem)_minmax(0,1fr)_auto_minmax(0,11rem)_minmax(0,1fr)] items-center gap-x-3 gap-y-2"
        >
          {JOB_ORDER.map((tag, index) => renderTag(tag, index))}
        </ul>
      </div>
    </div>
  );
}

/** Why an assignment was refused, in one line, for a tooltip. The server's
 * own message wherever there is one -- a 422 from `PUT /models/{tag}` carries
 * the deployment's words about what it refused and why, and a generic "could
 * not change model" would throw away the only part that says whether to pick
 * a different model or go and look at the service. */
function refusalReason(error: unknown, tag: string): string {
  const message = error instanceof Error ? error.message.trim() : "";
  return message || `Could not change the model for ${tag}.`;
}

/** The profile row's warning tooltip: which jobs stayed where they were, and
 * the server's own sentence for why.
 *
 * Grouped by message rather than one line per tag: a tag-granular list would
 * repeat the same server sentence up to four times (private moves `rank`,
 * `code_review` and `chat` together), and the rejection reason is almost
 * always identical across them -- the same provider registration is missing
 * for all three. */
function describeApplyFailures(failures: readonly ApplyFailure[]): string {
  const byMessage = new Map<string, string[]>();
  for (const { tag, message } of failures) {
    const names = byMessage.get(message) ?? [];
    names.push(activityLabel(tag));
    byMessage.set(message, names);
  }
  return Array.from(byMessage.entries())
    .map(([message, names]) => `${joinNames(names)} stayed where ${
      names.length > 1 ? "they were" : "it was"
    }: ${message}`)
    .join(" ");
}

/** "a", "a and b", "a, b and c" -- an Oxford-comma-free list join, because
 * `describeApplyFailures` reads as one sentence and a trailing "a, b, and c"
 * is one word longer than "a, b and c" for no gain in clarity here. */
function joinNames(names: readonly string[]): string {
  if (names.length === 1) return names[0];
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
