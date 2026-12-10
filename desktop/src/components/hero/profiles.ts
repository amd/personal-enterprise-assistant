// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { AvailableModel, ModelAssignment } from "../../lib/types";
import { TIER_ORDER, tierOf, type Tier } from "./tiers";

export type ProfileId = "private" | "balanced" | "turbo";

/** Left to right in the segmented control, and the point is the same as
 * `TIER_ORDER`: least cloud exposure first. */
export const PROFILE_ORDER: readonly ProfileId[] = ["private", "balanced", "turbo"] as const;

/**
 * What a routing table's `"agenthub"` actually is, at the API.
 *
 * `tiers.ts` explains why `tierOf` can never produce `"agenthub"`: a registry
 * name alone cannot tell "This laptop" apart from Agent Hub, because both run
 * the bare local model name (the mockup's own Searching job proves it --
 * `Qwen3-8B-GGUF` on Agent Hub, identical to the laptop's). So wherever a
 * *routing* tier has to be compared against or turned into a *backend*
 * tier -- matching a profile, or picking which model to assign -- it must go
 * through this collapse first. Every other tier maps to itself; only
 * `agenthub` folds, onto `local`, because that is the only machine it could
 * ever resolve to at the API.
 */
export const BACKEND_TIER: Record<Tier, Exclude<Tier, "agenthub">> = {
  local: "local",
  agenthub: "local",
  onprem: "onprem",
  cloud: "cloud",
};

/** The eight backend tags, in the order the JOBS list renders them. Column
 * membership still comes from `displayTier` below -- this only fixes the
 * reading order of the full list. */
export const JOB_ORDER: readonly string[] = [
  "classify",
  "extract",
  "associate",
  "dictate",
  "summarize",
  "rank",
  "code_review",
  "chat",
] as const;

interface Profile {
  label: string;
  subtitle: string;
  routing: Record<string, Tier>;
}

export const PROFILES: Record<ProfileId, Profile> = {
  private: {
    label: "Private",
    subtitle: "Private keeps every job off the public cloud",
    // Everything on this laptop, with exactly two exceptions: Searching
    // runs on the Agent Hub and Summarizing on the on-prem box. Both are
    // still off the public cloud, which is what the subtitle promises --
    // "private" here means the work stays on hardware the user or AMD owns,
    // not that it never leaves the chassis.
    //
    // **`chat` is local in this profile, and that is a real trade, not an
    // oversight.** It is the only tag that sends tools (`config.py:155-157`)
    // and the one carrying the calendar write path, which config's own
    // comment says a small local model drives unreliably. Private accepts
    // that cost deliberately; the other two profiles do not.
    routing: {
      classify: "local",
      extract: "agenthub",
      associate: "onprem",
      dictate: "local",
      summarize: "onprem",
      rank: "local",
      code_review: "local",
      chat: "local",
    },
  },
  balanced: {
    label: "Balanced",
    // "four", not the mockup's "three": Balanced is the only profile that
    // lights every column, and Agent Hub made that four of them.
    subtitle: "Balanced splits work across all four endpoints",
    routing: {
      classify: "local",
      extract: "agenthub",
      associate: "cloud",
      dictate: "local",
      summarize: "onprem",
      rank: "cloud",
      code_review: "cloud",
      chat: "cloud",
    },
  },
  turbo: {
    label: "Turbo",
    subtitle: "Turbo routes every job to the cloud",
    routing: {
      classify: "cloud",
      extract: "cloud",
      associate: "cloud",
      dictate: "cloud",
      summarize: "cloud",
      rank: "cloud",
      code_review: "cloud",
      chat: "cloud",
    },
  },
};

/**
 * Which profile the live assignments currently match, if any.
 *
 * No stored state anywhere: this is recomputed from `assignments` on every
 * render, so a job moved from the per-tag picker (or a future one) un-selects
 * a profile the moment it stops matching, rather than the segmented control
 * silently lying about what is actually assigned.
 *
 * Compared through `BACKEND_TIER`, not against `routing[tag]` directly:
 * `tierOf(row.target)` can never answer `"agenthub"` (`tiers.ts`), so a raw
 * comparison against a routing table that names `"agenthub"` for `extract`
 * would never match -- no profile would ever show as pressed once a tag
 * routes there.
 */
export function activeProfile(
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
): ProfileId | null {
  // No assignments is not a match for anything: `every` on an empty array is
  // true, so without this the control would report "Private" on a models
  // response that carries no rows at all.
  if (assignments.length === 0) return null;
  for (const id of PROFILE_ORDER) {
    const routing = PROFILES[id].routing;
    const matches = assignments.every(
      (row) => tierOf(row.target, cloudProvider, row.placement) === BACKEND_TIER[routing[row.tag]],
    );
    if (matches) return id;
  }
  return null;
}

/**
 * Which column a job's row belongs in, and the single source of truth for it.
 *
 * Feeds three different readers that all have to agree: which column a job
 * renders under, which chip the JOBS row shows, and which segment of the
 * token bar it attributes spend to. Resolved two ways, and the order matters:
 *
 * 1. **While a profile is active**, the column is the profile's own intent --
 *    `routing[tag]` -- including `"agenthub"`, which `tierOf` can never
 *    produce on its own. This is what lets Agent Hub show a job at all: the
 *    backend only ever reports the bare local model name, so without the
 *    active profile's say-so every `extract` job would render under "This
 *    laptop" regardless of what the mockup intends.
 * 2. **Otherwise** -- no profile matches, e.g. after a manual per-tag
 *    reassignment -- fall back to `tierOf(target)`, the only honest answer
 *    left: which machine the registry name actually identifies.
 *
 * `override` short-circuits both, and exists for exactly one case: a profile
 * apply is in flight. `applyProfile` moves eight tags one `PUT` at a time and
 * a single one can take seconds, so for the length of that loop the live
 * assignments still match the profile being moved AWAY from -- and the columns
 * would keep showing the old machines as the active ones until the last tag
 * landed. That was reported as the columns not graying out on a profile
 * change. Passing the clicked profile here makes every reader of this
 * function -- the columns, the JOBS chips and the token bar -- answer from the
 * routing the user just asked for, immediately. It reverts to the derivation
 * above the moment the loop ends, so a tag that was refused is reported
 * honestly rather than left optimistic.
 */
export function displayTier(
  tag: string,
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
  override?: ProfileId | null,
): Tier | undefined {
  if (override) return PROFILES[override].routing[tag];
  const profile = activeProfile(assignments, cloudProvider);
  if (profile) return PROFILES[profile].routing[tag];
  const row = assignments.find((a) => a.tag === tag);
  return row ? tierOf(row.target, cloudProvider, row.placement) : undefined;
}

/**
 * The model each endpoint runs, as the spec pins it. Keyed by the three
 * BACKEND tiers only -- `"agenthub"` never reaches this table, because
 * `modelForTier` collapses it to `"local"` before it gets here (see below).
 *
 * Every value is read from `src/chief_of_staff/config.py`'s shipped
 * assignments, never invented:
 *
 * * `local` -- `config.py:128` (`Tag.CLASSIFY`, `model="Qwen3-8B-GGUF"`,
 *   `Provider.LEMONADE`, so no registry prefix).
 * * `onprem` -- the exception, and the only value here NOT taken from
 *   `config.py`. The shipped default is `instinct-coder.glm-5.2`
 *   (`config.py:146-148`) and it is unreachable; see the entry itself below.
 *   It was also `"instinct-coder.glm"` for one revision, invented rather than
 *   read, and the 422 that produced blamed the model name rather than the
 *   fact that nobody had checked it against source -- which is why every
 *   other value here carries its line number.
 * * `cloud` -- `config.py:134` (`Tag.RANK`, `model="gpt-6-sol"`) namespaced by
 *   `config.py:103` (`cloud_provider_name: str = "amdoai"`).
 *
 * **Tried FIRST by `modelForTier`, not last.** It used to be a fallback behind
 * a scan of `available`, and that ordering silently moved work: coming from
 * Turbo nothing was assigned locally, the scan returned the catalogue's first
 * local entry alphabetically -- `Gemma-4-E4B-it-GGUF` -- and all three local
 * jobs landed on a model the spec never named. A profile is a *fixed* recipe;
 * resolving it against whatever the catalogue happens to sort first is not a
 * recipe at all.
 */
const ENDPOINT_MODEL: Record<Exclude<Tier, "agenthub">, string> = {
  local: "Qwen3-8B-GGUF",
  // Not `instinct-coder.glm-5.2`, which this build shipped and which cannot
  // be reached from here at all -- `tiers.ts: ON_PREM_PROVIDER` records the
  // measurements. `amdonprem.GLM-5.3-Flash` is the replacement: the same
  // model family, reached over the ordinary gateway certificate with the
  // same subscription key as `amdoai`, verified against a real completion on
  // 2026-10-14.
  //
  // **It requires a system message**, and that is a property of the
  // deployment rather than of this file: without one it answers
  // `500 type must be string, but is null`. Every tag a profile routes here
  // sends one -- `summarize` always did, and `rank` does now that
  // `briefing/collect.py` passes `rank.SYSTEM` instead of `""`. That call
  // site carries the measurements; if a future tag is added to an on-prem
  // routing table, check it sends a system message before assuming this
  // model will serve it.
  onprem: "amdonprem.GLM-5.3-Flash",
  cloud: "amdoai.gpt-6-sol",
};

/** The spec's model for a tier, for a caller that needs the name itself
 * rather than a resolved assignment -- `WorkerEndpoints.tsx` unions these into
 * the per-job picker so an endpoint missing from `available` is still
 * offerable. Collapsed through `BACKEND_TIER`, so `agenthub` answers with the
 * local model exactly as `modelForTier` does. */
export function endpointModel(tier: Tier): string {
  return ENDPOINT_MODEL[BACKEND_TIER[tier]];
}

/** Every endpoint's model, in `TIER_ORDER`, de-duplicated -- `agenthub` and
 * `local` share one, so this is three names rather than four. */
export function endpointModels(): string[] {
  return Array.from(new Set(TIER_ORDER.map(endpointModel)));
}

/**
 * Whether a tier has nothing but the pinned literal above -- i.e. neither a
 * live assignment nor the catalogue holds a model on it.
 *
 * Exported as its own predicate, rather than leaving callers to notice
 * `modelForTier(...) === ENDPOINT_MODEL[tier]` -- which is now true in the
 * ordinary case rather than the broken one, since that literal is tried
 * first -- because
 * this is the one condition that means "this endpoint cannot receive a job on
 * this machine right now" -- the signal `WorkerEndpoints.tsx` uses to mark a
 * card `Unavailable` instead of `Ready`.
 */
export function isFallbackOnly(
  tier: Tier,
  available: AvailableModel[] | undefined,
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
): boolean {
  const backendTier = BACKEND_TIER[tier];
  const assigned = assignments.some(
    (row) => tierOf(row.target, cloudProvider, row.placement) === backendTier,
  );
  if (assigned) return false;
  return !available?.some(
    (row) => tierOf(row.model, cloudProvider, row.placement) === backendTier,
  );
}

/**
 * The registry name to assign a job to put it on `tier`.
 *
 * **The spec's own model for that endpoint wins**, then a model already live
 * on the tier, then the first catalogue entry for it. The last two exist for
 * a deployment whose catalogue does not carry the pinned name at all; they
 * are not preferences. See `ENDPOINT_MODEL` for what reversing this cost.
 *
 * The catalogue scan stays last rather than being deleted because it is the
 * only branch that can answer at all on a machine whose models differ from
 * this build's -- but it answers with "whatever sorted first", which is a
 * guess, so it may never outrank a name somebody wrote down.
 *
 * `tier` is collapsed through `BACKEND_TIER` first, which is what makes
 * `modelForTier("agenthub", ...)` resolve to the local model: there is no
 * separate "agenthub" model to look for, only the local one, so this takes
 * the exact same path `"local"` does rather than special-casing it.
 */
export function modelForTier(
  tier: Tier,
  available: AvailableModel[] | undefined,
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
): string | undefined {
  const backendTier = BACKEND_TIER[tier];
  const pinned = ENDPOINT_MODEL[backendTier];

  // The pinned name wins wherever the server could plausibly serve it -- it
  // is in the catalogue, or something is already pointed at it. Gated on that
  // rather than returned unconditionally so the branches below stay reachable
  // on a deployment whose models differ from this build's; returning it blind
  // would make them dead code wearing an explanation.
  const offered =
    available?.some((row) => row.model === pinned) ||
    assignments.some((row) => row.target === pinned);
  if (offered) return pinned;

  // `cloudProvider` carried through every `tierOf` here for the reason
  // `tiers.ts` gives for rule 2: a deployment whose cloud registration happens
  // to be named `instinct-coder` must still report as cloud. Dropping it on
  // this path only would have the profile row and the columns disagree about
  // which machine a model is on.
  const assigned = assignments.find(
    (row) => tierOf(row.target, cloudProvider, row.placement) === backendTier,
  );
  if (assigned) return assigned.target;
  const found = available?.find(
    (row) => tierOf(row.model, cloudProvider, row.placement) === backendTier,
  );
  if (found) return found.model;

  // Nothing on this tier anywhere. Still the pinned name rather than
  // `undefined`: an endpoint that has fallen out of `available` entirely --
  // which is on-prem's standing condition here -- is exactly the case where
  // this literal is the only route back, and a refusal naming it is more
  // useful than a profile that silently skips the job.
  return pinned;
}
