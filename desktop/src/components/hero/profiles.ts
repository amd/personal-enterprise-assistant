// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { AvailableModel, ModelAssignment } from "../../lib/types";
import { tierOf, type Tier } from "./tiers";

type Located = { location?: "local" | "onprem" | "cloud" };

export type ProfileId = "private" | "balanced" | "turbo";

export const PROFILE_ORDER: readonly ProfileId[] = ["private", "balanced", "turbo"];

const BACKEND_TIER: Record<Tier, Exclude<Tier, "agenthub">> = {
  local: "local",
  agenthub: "local",
  onprem: "onprem",
  cloud: "cloud",
};

export const JOB_ORDER: readonly string[] = [
  "classify",
  "extract",
  "associate",
  "summarize",
  "rank",
  "code_review",
  "chat",
] as const;

export const PROFILES: Record<ProfileId, { label: string }> = {
  private: { label: "Private" },
  balanced: { label: "Balanced" },
  turbo: { label: "Turbo" },
};

export function isFallbackOnly(
  tier: Tier,
  available: AvailableModel[] | undefined,
  assignments: readonly ModelAssignment[],
  cloudProvider?: string,
): boolean {
  const backendTier = BACKEND_TIER[tier];
  const assigned = assignments.some(
    (row) => tierOf(row.target, cloudProvider, row.placement, (row as Located).location) === backendTier,
  );
  if (assigned) return false;
  return !available?.some(
    (row) => tierOf(row.model, cloudProvider, row.placement, (row as Located).location) === backendTier,
  );
}
