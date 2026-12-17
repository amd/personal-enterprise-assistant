// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { ArrowsClockwise, Lightning, Lock, Scales, Warning } from "@phosphor-icons/react";
import {
  useAssignModel,
  useModels,
  useResetModel,
  useSelectRoutingProfile,
  useUsage,
} from "../../hooks/useApi";
import { beginProfileChange, setProfileApplying, useProfileApplying } from "../../hooks/useProfileApply";
import { useSyncState } from "../SyncListener";
import { activityLabel, assignmentSource, ModelPanel } from "../ModelPanel";
import { modelLabel } from "../modelLabel";
import { Select, type SelectOption } from "../ui/Select";
import { SkeletonLines } from "../ui/Skeleton";
import { ErrorBanner } from "../ui/ErrorBanner";
import { ActivityLights } from "./ActivityLights";
import { TokenBar } from "./TokenBar";
import { useFlicker } from "./useFlicker";
import { MachineArt } from "./art/MachineArt";
import {
  needsChange,
  profileChanges,
  readPreferences,
  savePreferences,
  type RoutingPreferences,
} from "./routingPreferences";
import {
  isFallbackOnly,
  JOB_ORDER,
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
import type { AvailableModel, ModelAssignment, ModelStatus } from "../../lib/types";

/** One failed tag from `applyProfile`, carrying the server's own sentence
 * rather than a generic one -- see `refusalReason` at the bottom of this
 * file for why. */
interface ApplyFailure {
  tag: string;
  message: string;
}

type ProfileDrafts = Partial<Record<ProfileId, Record<string, string | null>>>;
type ProfileSaveFailures = Partial<Record<ProfileId, ApplyFailure[]>>;

function preferencesWithDraft(
  preferences: RoutingPreferences,
  profile: ProfileId,
  tag: string,
  target: string | null,
): RoutingPreferences {
  const overrides = { ...preferences.overrides[profile] };
  if (target === null) delete overrides[tag];
  else overrides[tag] = target;
  return {
    ...preferences,
    overrides: { ...preferences.overrides, [profile]: overrides },
  };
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

function tierForAssignment(row: ModelAssignment, cloudProvider?: string): Tier {
  return tierOf(row.target, cloudProvider, row.placement, row.location);
}

function assignmentError(row: ModelAssignment | undefined): string | null {
  return row?.error?.trim() || null;
}

function pendingModel(row: ModelAssignment | undefined): string | null {
  return row?.pending_model?.trim() || null;
}

/** Keep empty endpoints visible while grouping jobs by their serving machine. */
function groupByDisplayTier(
  assignments: readonly ModelAssignment[],
  tierFor: (tag: string) => Tier | undefined,
): Record<Tier, ModelAssignment[]> {
  const groups = {} as Record<Tier, ModelAssignment[]>;
  for (const tier of TIER_ORDER) groups[tier] = [];
  for (const row of assignments) {
    const tier = tierFor(row.tag);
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
 * which is correct server behaviour. A catalogue entry can disappear from any tier, so this file's
 * job is to apply whatever it can and say clearly what it could not --
 * `applyProfile`'s
 * per-tag failure collection and `isFallbackOnly`'s `Unavailable` state both
 * exist for that one fact.
 */
export function WorkerEndpoints() {
  return <RoutingProfiles withEndpoints />;
}

export function RoutingProfiles({ withEndpoints = false }: { withEndpoints?: boolean }) {
  const { data, isLoading, error } = useModels();
  const assign = useAssignModel();
  const reset = useResetModel();
  const selectProfile = useSelectRoutingProfile();
  const switchInProgress = useProfileApplying();
  const [pendingProfile, setPendingProfile] = useState<ProfileId | null>(null);
  const [pendingTag, setPendingTag] = useState<string | null>(null);
  const [applyFailures, setApplyFailures] = useState<ApplyFailure[]>([]);
  const [draftsByProfile, setDraftsByProfile] = useState<ProfileDrafts>({});
  const [saveFailuresByProfile, setSaveFailuresByProfile] = useState<ProfileSaveFailures>({});
  const [storageError, setStorageError] = useState<unknown>(null);

  if (isLoading) return <SkeletonLines count={4} />;
  if (error || !data) return withEndpoints ? null : <ErrorBanner error={error} />;

  const status = data;
  const routing = status.routing ?? null;
  // Older and connections-only services omit routing. Preserve the browser
  // profile fallback for those responses; routed services select server-side.
  const routingManaged = routing !== null;
  const prefs = routingManaged ? null : readPreferences(status);
  const profile = routing?.selected ?? prefs?.selected ?? "balanced";
  const overrides = prefs?.overrides[profile] ?? {};
  const drafts = draftsByProfile[profile] ?? {};
  const draftCount = Object.keys(drafts).length;
  const saveFailures = saveFailuresByProfile[profile] ?? [];
  const saveFailureByTag = Object.fromEntries(saveFailures.map(({ tag, message }) => [tag, message]));

  const unapplied = prefs ? profileChanges(profile, prefs, status) : [];

  async function writeTarget(tag: string, target: string | null): Promise<void> {
    const row = status.assignments.find((item) => item.tag === tag);
    if (!row || !needsChange(row, target)) return;
    if (target === null) {
      await reset.mutateAsync(tag);
    } else {
      await assign.mutateAsync({ tag, model: target });
    }
  }

  async function commitTarget(
    tag: string,
    target: string | null,
    preferences: RoutingPreferences | null,
  ): Promise<RoutingPreferences | null> {
    if (!status.assignments.some((row) => row.tag === tag)) {
      throw new Error(`The ${activityLabel(tag)} assignment is no longer available. Refresh Models and try again.`);
    }
    if (!preferences) {
      await writeTarget(tag, target);
      return null;
    }
    const next = preferencesWithDraft(preferences, profile, tag, target);
    // Keep the legacy preference before dispatch so an interrupted request can
    // be retried. Restore only the failed job while retaining earlier saves.
    savePreferences(next);
    try {
      await writeTarget(tag, target);
      return next;
    } catch (error) {
      savePreferences(preferences);
      throw error;
    }
  }

  async function editJob(tag: string, model: string | null): Promise<void> {
    if (!beginProfileChange()) throw new Error("A model assignment is already in progress.");
    setPendingTag(tag);
    try {
      await commitTarget(tag, model, prefs);
      setApplyFailures((failures) => failures.filter((failure) => failure.tag !== tag));
    } finally {
      setPendingTag(null);
      setProfileApplying(false);
    }
  }

  function stageJob(tag: string, target: string | null): void {
    const row = status.assignments.find((item) => item.tag === tag);
    if (!row) return;
    const needsSave = target === null
      ? !!overrides[tag] || needsChange(row, target)
      : needsChange(row, target);
    setDraftsByProfile((current) => {
      const next = { ...(current[profile] ?? {}) };
      if (needsSave) next[tag] = target;
      else delete next[tag];
      return { ...current, [profile]: next };
    });
    setSaveFailuresByProfile((current) => {
      const failures = (current[profile] ?? []).filter((failure) => failure.tag !== tag);
      return { ...current, [profile]: failures };
    });
  }

  function discardStaged(): void {
    setDraftsByProfile((current) => ({ ...current, [profile]: {} }));
    setSaveFailuresByProfile((current) => ({ ...current, [profile]: [] }));
  }

  async function saveStaged(): Promise<void> {
    if (draftCount === 0 || !beginProfileChange()) return;
    const remaining = { ...drafts };
    const failures: ApplyFailure[] = [];
    let savedPreferences = prefs;
    setStorageError(null);
    setSaveFailuresByProfile((current) => ({ ...current, [profile]: [] }));
    try {
      // Each response replaces the complete assignments cache, so apply one
      // job at a time and keep successful work when a later job is refused.
      for (const [tag, target] of Object.entries(drafts)) {
        setPendingTag(tag);
        try {
          savedPreferences = await commitTarget(tag, target, savedPreferences);
          delete remaining[tag];
          setApplyFailures((current) => current.filter((failure) => failure.tag !== tag));
        } catch (error) {
          failures.push({ tag, message: refusalReason(error, tag) });
        }
      }
    } finally {
      setPendingTag(null);
      setDraftsByProfile((current) => ({ ...current, [profile]: remaining }));
      setSaveFailuresByProfile((current) => ({ ...current, [profile]: failures }));
      setProfileApplying(false);
    }
  }

  async function applyProfile(id: ProfileId): Promise<void> {
    if (!beginProfileChange()) return;
    setPendingProfile(id);
    setApplyFailures([]);
    setStorageError(null);
    if (routing) {
      try {
        await selectProfile.mutateAsync(id);
      } catch (error) {
        setStorageError(error);
      } finally {
        setPendingTag(null);
        setPendingProfile(null);
        setProfileApplying(false);
      }
      return;
    }
    if (!prefs) {
      setPendingProfile(null);
      setProfileApplying(false);
      return;
    }
    const failures: ApplyFailure[] = [];
    try {
      savePreferences({ ...prefs, selected: id });
      // Sequential responses each replace the complete assignments cache.
      for (const { tag, target } of profileChanges(id, prefs, status)) {
        setPendingTag(tag);
        try {
          await writeTarget(tag, target);
        } catch (error) {
          failures.push({ tag, message: refusalReason(error, tag) });
        }
      }
    } catch (error) {
      setStorageError(error);
    } finally {
      setPendingTag(null);
      setPendingProfile(null);
      setApplyFailures(failures);
      setProfileApplying(false);
    }
  }

  const saving = !withEndpoints && pendingTag !== null && pendingProfile === null;
  const actionsDisabled = switchInProgress || draftCount === 0;
  const editActions = (
    <div className="ml-auto flex items-center gap-2">
      <button
        type="button"
        onClick={discardStaged}
        disabled={actionsDisabled}
        className="h-9 min-w-24 rounded-md border border-zinc-300 px-4 text-sm font-semibold hover:bg-zinc-100 disabled:opacity-50 dark:border-control dark:hover:bg-surface-hover"
      >
        Discard
      </button>
      <button
        type="button"
        aria-label="Save"
        aria-busy={saving}
        onClick={() => void saveStaged()}
        disabled={actionsDisabled}
        className="h-9 min-w-24 rounded-md bg-accent px-4 text-sm font-semibold text-black hover:bg-accent/90 disabled:opacity-50"
      >
        {saving ? <ArrowsClockwise aria-hidden="true" size={18} className="mx-auto animate-spin" /> : "Save"}
      </button>
    </div>
  );

  const controls = (
    <div className={`flex flex-wrap items-center gap-1.5 ${withEndpoints ? "justify-center px-6 pt-4" : ""}`}>
      <ProfileRow
        active={profile}
        defaultProfile={routing?.default_profile}
        applying={switchInProgress}
        pending={pendingProfile}
        onChoose={applyProfile}
      />
      {!withEndpoints && (
        <>
          {editActions}
          <span role="status" className="basis-full text-xs text-zinc-500 dark:text-ink-secondary">
            {saving ? "Saving changes…" : draftCount === 0 ? "No pending changes" : `${draftCount} pending change${draftCount === 1 ? "" : "s"}`}
          </span>
        </>
      )}
      {switchInProgress && !saving && (
        <span role="status" className="text-xs text-zinc-600 dark:text-ink-secondary">
          {pendingTag ? `Updating ${activityLabel(pendingTag)}…` : pendingProfile ? `Switching to ${PROFILES[pendingProfile].label}…` : "Updating model assignments…"}
        </span>
      )}
      {storageError != null && <ErrorBanner error={storageError} />}
      {routing && (!switchInProgress || saving) && (
        <span className="text-xs text-zinc-500 dark:text-ink-secondary">
          {PROFILES[routing.default_profile].label} is the installation default.
        </span>
      )}
      {!switchInProgress && (unapplied.length > 0 || applyFailures.length > 0) && (
        <span role="status" className="flex items-center gap-1 text-xs text-warn">
          <Warning size={12} aria-hidden="true" />
          {applyFailures.length > 0 ? (
            <span title={describeApplyFailures(applyFailures)}>{describeApplyFailures(applyFailures)}</span>
          ) : (
            <span>Assignments differ for {joinNames(unapplied.map(({ tag }) => activityLabel(tag)))}.</span>
          )}
          <button className="underline" onClick={() => void applyProfile(profile)}>
            Retry {PROFILES[profile].label}
          </button>
        </span>
      )}
    </div>
  );

  if (!withEndpoints) return (
    <>
      {controls}
      <ModelPanel
        onAssign={(tag, model) => stageJob(tag, model)}
        onReset={(tag) => stageJob(tag, null)}
        isOverridden={routingManaged ? undefined : (tag) => !!overrides[tag]}
        drafts={drafts}
        failures={saveFailureByTag}
        saving={switchInProgress}
      />
      <div className="mt-2 flex border-t border-zinc-200 pt-4 dark:border-separator">
        {editActions}
      </div>
    </>
  );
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
      {controls}
      <EndpointDetails
        data={data}
        profile={profile}
        pendingTag={pendingTag}
        pendingProfile={pendingProfile}
        overrides={overrides}
        routingManaged={routingManaged}
        allLocal={data.assignments.every((row) => row.placement === "local") && (!pendingProfile || routingManaged)}
        onAssign={editJob}
      />
    </section>
  );
}

function EndpointDetails({ data, profile, pendingTag, pendingProfile, overrides, routingManaged, allLocal, onAssign }: {
  allLocal: boolean;
  overrides: Record<string, string>;
  routingManaged: boolean;
  onAssign: (tag: string, model: string) => Promise<void>;
  data: ModelStatus;
  profile: ProfileId;
  pendingTag: string | null;
  pendingProfile: ProfileId | null;
}) {
  const usage = useUsage(USAGE_DAYS);
  const sync = useSyncState();
  function tierFor(tag: string) {
    if (routingManaged) {
      const row = data.assignments.find((item) => item.tag === tag);
      return row ? tierForAssignment(row, data.cloud_provider) : undefined;
    }
    const custom = overrides[tag];
    if (custom && pendingProfile) {
      const placement = data.available?.find((model) => model.model === custom)?.placement;
      return tierOf(custom, data.cloud_provider, placement);
    }
    if (pendingProfile) return "local";
    const row = data.assignments.find((item) => item.tag === tag);
    return row ? tierForAssignment(row, data.cloud_provider) : undefined;
  }
  const groups = groupByDisplayTier(data.assignments, tierFor);
  const running = runningTags(sync.live?.stages);
  const endpointCount = TIER_ORDER.filter((tier) => groups[tier].length > 0).length;

  return (
    <>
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
          {allLocal ? "All jobs run locally" : `${PROFILES[profile].label} profile`}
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
        onAssign={onAssign}
        assignments={data.assignments}
        available={data.available}
        cloudProvider={data.cloud_provider}
        running={running}
        endpointCount={endpointCount}
        pendingTag={pendingTag}
        tierFor={tierFor}
      />

      <TokenBar
        byTag={usage.data?.by_tag}
        assignments={data.assignments}
        tierFor={tierFor}
        days={USAGE_DAYS}
      />
    </>
  );
}

/** The centered segmented control above the header: Private | Balanced |
 * Turbo, exactly one pressed when the live assignments match its table. */
function ProfileRow({
  active,
  defaultProfile,
  applying,
  pending,
  onChoose,
}: {
  // Never null: the caller falls back to the last profile the user asked
  // for, seeded to the shipped default, so exactly one segment is always
  // pressed.
  active: ProfileId;
  defaultProfile?: ProfileId;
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
            title={defaultProfile === id ? "Installation default" : undefined}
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
            {defaultProfile === id && <span className="sr-only"> installation default</span>}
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
  // An idle endpoint is available if the catalogue or a live assignment identifies a model there.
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
        className="pointer-events-none absolute inset-0 z-0 opacity-[.44] dark:hidden"
        style={{ background: washGradient(wash.light, alpha.light) }}
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 z-0 hidden opacity-[.44] dark:block"
        style={{ background: washGradient(wash.dark, alpha.dark) }}
      />

      {/* Keep room for the conversation at the minimum window height. */}
      <div className="relative z-10" style={{ height: "clamp(84px, 20vh, 165px)" }}>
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
  onAssign,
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
  onAssign: (tag: string, model: string) => Promise<void>;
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
  const busy = useProfileApplying();
  const [failure, setFailure] = useState<string | null>(null);
  const pending = applying;
  const source = assignmentSource(row?.source)?.label ?? null;
  const serverError = assignmentError(row);
  const savedChoice = pendingModel(row);
  const notice = failure || serverError;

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
        {source && (
          <span className="shrink-0 text-xs text-zinc-500 dark:text-ink-secondary" title={source}>
            {source}
          </span>
        )}
        {notice && (
          <span
            role="img"
            className="shrink-0 text-warn"
            aria-label={notice}
            title={notice}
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
            display={savedChoice ? (
              <span className="flex min-w-0 items-center gap-1 text-warn" title={`Saved choice awaiting verification: ${savedChoice}`}>
                <span className="truncate font-mono">{modelLabel(savedChoice)}</span>
                <Warning size={11} aria-hidden="true" className="shrink-0" />
              </span>
            ) : undefined}
            onChange={(model) => {
              if (needsChange(row, model)) {
                setFailure(null);
                void onAssign(tag, model).catch((error) => setFailure(refusalReason(error, tag)));
              }
            }}
            // Disabled while EITHER this row's own change or the profile
            // loop's is in flight: a second choice landing on the first
            // one's rollback would store an assignment nobody made.
            disabled={busy}
            searchable
            ariaLabel={`Model assigned to ${tag}`}
            ariaDescription={`Full model ID: ${row.target}`}
            title={row.target}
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
  // An assignment can outlive its catalogue entry. Keep its registry name selectable.
  const placements = new Map(assignments.map((row) => [row.target, {
    placement: row.placement,
    location: row.location,
  }]));
  for (const row of available ?? []) placements.set(row.model, {
    placement: row.placement,
    location: row.location,
  });

  const rows = Array.from(placements, ([model, details]) => ({
    model,
    placement: details.placement,
    tier: tierOf(model, cloudProvider, details.placement, details.location),
  }))
    .sort((a, b) => {
      const byTier = TIER_ORDER.indexOf(a.tier) - TIER_ORDER.indexOf(b.tier);
      return byTier !== 0 ? byTier : a.model.localeCompare(b.model);
    });
  return rows.map((row, index) => ({
    value: row.model,
    label: modelLabel(row.model, row.placement),
    ariaLabel: row.model,
    title: row.model,
    hint: TIER_META[row.tier].name,
    dividedAbove: index > 0 && row.tier !== rows[index - 1].tier,
  }));
}

/** The full-width JOBS list: all active tags, always in `JOB_ORDER`, each
 * naming the machine it runs on and carrying the picker for its model. */
function JobsSection({
  onAssign,
  assignments,
  available,
  cloudProvider,
  running,
  endpointCount,
  /** The tag whose `PUT` the profile loop is waiting on, or null. */
  pendingTag,
  /** Shared with the column and token displays during a profile switch. */
  tierFor,
}: {
  onAssign: (tag: string, model: string) => Promise<void>;
  assignments: readonly ModelAssignment[];
  available: AvailableModel[] | undefined;
  cloudProvider: string | undefined;
  running: Set<string>;
  endpointCount: number;
  pendingTag: string | null;
  tierFor: (tag: string) => Tier | undefined;
}) {
  const byTag = new Map(assignments.map((row) => [row.tag, row]));
  const choices = modelOptions(available, assignments, cloudProvider);
  function renderTag(tag: string, index: number) {
    const row = byTag.get(tag);
    const tier = tierFor(tag);
    return (
      <JobsRow
        onAssign={onAssign}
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
          With a fixed vocabulary (`JOB_ORDER`) that is a fixed,
          inspectable layout rather than a risk.

          `JOB_ORDER` fills it row-major with no interleaving arithmetic --
          each row is `contents`, so three cells land per job and the pairs
          fall out of document order. Seven jobs leave the last row's right half empty, which is correct.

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
