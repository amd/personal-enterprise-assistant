// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMutation } from "@tanstack/react-query";
import { Cloud, Desktop, HardDrives, Warning } from "@phosphor-icons/react";
import { useModels, useUsage } from "../hooks/useApi";
import { useProfileApplying } from "../hooks/useProfileApply";
import { compact } from "./UsageBar";
import { modelLabel } from "./modelLabel";
import { Select, type SelectOption } from "./ui/Select";
import { tierOf, TIER_META } from "./hero/tiers";
import { needsChange } from "./hero/routingPreferences";
import { SkeletonLines } from "./ui/Skeleton";
import type { AvailableModel, ModelAssignment } from "../lib/types";

interface ModelPanelProps {
  onAssign: (tag: string, model: string) => Promise<void>;
  onReset: (tag: string) => Promise<void>;
  isOverridden: (tag: string) => boolean;
}

type RoutedAssignment = ModelAssignment & {
  source?: "override" | "deployment" | "build";
  location?: "local" | "onprem" | "cloud";
  available?: boolean;
  error?: string | null;
  pending_model?: string | null;
};

type RoutedAvailableModel = AvailableModel & {
  location?: "local" | "onprem" | "cloud";
};

export function ModelPanel({ onAssign, onReset, isOverridden }: ModelPanelProps) {
  const { data, isLoading, error } = useModels();
  const usage = useUsage();
  const switching = useProfileApplying();

  if (isLoading) return <SkeletonLines count={3} />;
  // A models outage must not take the rest of the pane down with it.
  if (error || !data) return null;

  const choices = modelOptions(data.available, data.assignments, data.cloud_provider);
  const tokensByTag = usage.data
    ? new Map(usage.data.by_tag.map((r) => [r.tag, r.input_tokens + r.output_tokens]))
    : undefined;

  return (
    <section aria-label="Jobs" className="mt-5">
      <ul>
        {data.assignments.map((row) => (
          <AssignmentRow
            key={row.tag}
            row={row}
            choices={choices}
            destination={modelDestination(
              row.target,
              row.placement,
              data.cloud_provider,
              (row as RoutedAssignment).location,
            )}
            onAssign={onAssign}
            onReset={onReset}
            overridden={isOverridden(row.tag)}
            switching={switching}
            tokens={tokensByTag ? (tokensByTag.get(row.tag) ?? 0) : undefined}
          />
        ))}
      </ul>
    </section>
  );
}

/** The single-verb tags read as instructions to the reader -- "classify",
 * "extract" -- when the list is reporting what the app is doing. A gerund
 * says that. The two that are already noun phrases are left alone: "code
 * reviewing" and "chatting" would be worse than what they replace.
 *
 * Sentence case throughout, including the fallback, so a tag that is not in
 * the map reads like the ones that are instead of announcing itself as the
 * unhandled case. */
const ACTIVITY: Record<string, string> = {
  classify: "Data ingestion",
  extract: "Searching",
  associate: "Assigning projects",
  rank: "Ranking sources",
  summarize: "Summarizing",
};

export function activityLabel(tag: string): string {
  const mapped = ACTIVITY[tag];
  if (mapped) return mapped;
  const words = tag.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The one place placement is given a colour.
 *
 * The definition moved to `lib/tone` with the rest of the semantic palette --
 * `local` is now AMD orange, which is a product colour inside its own product
 * context and also measures far better under deuteranopia than the emerald it
 * replaces; `lib/tone` carries both numbers. Re-exported from here because the
 * usage bar draws the same distinction in a different shape and imports it by
 * this name, and two sections of one rail disagreeing about what "cloud" looks
 * like would read as two different facts. */
export { PLACEMENT_TEXT, PLACEMENT_FILL } from "../lib/tone";
import { PLACEMENT_TEXT } from "../lib/tone";

function modelDestination(target: string, placement: string, cloudProvider?: string, location?: string) {
  const tier = tierOf(target, cloudProvider, placement, location);
  if (tier === "onprem") return { label: TIER_META.onprem.name, Icon: HardDrives, color: PLACEMENT_TEXT.cloud };
  if (tier === "cloud") return { label: TIER_META.cloud.name, Icon: Cloud, color: PLACEMENT_TEXT.cloud };
  return { label: "Local", Icon: Desktop, color: PLACEMENT_TEXT.local };
}

/** What a tag could be moved to.
 *
 * `available` is the answer; the assignments are the fallback for when
 * Lemonade could not be asked and it comes back empty. They are not
 * equivalent, and the difference is the reason `available` was added: the
 * assignments hold one row per tag, so a list built from them offers only
 * models already in use -- six tags on two models showed two options while
 * Lemonade held eight. Falling back to that is better than an empty picker,
 * but it is a degraded list, not the same list.
 *
 * Both sides key on the *registry* name -- `row.target`, not `row.model` --
 * which is what `available` carries and what the write endpoint takes. Keying
 * on the bare model name meant a cloud tag's current choice was never found
 * in the list, so no row was ever ticked.
 */
function modelOptions(
  // Optional despite the schema declaring it required: the generated type
  // describes the server we ship with, not the one that happens to be
  // running. A UI built against a newer contract than the live backend gets
  // `undefined` here, and a panel must degrade rather than throw -- which is
  // exactly what it did the first time this shipped ahead of a restart.
  available: AvailableModel[] | undefined,
  assignments: ModelAssignment[],
  cloudProvider?: string,
): SelectOption[] {
  const rows: { model: string; placement: string }[] = available?.length
    ? available
    : dedupeAssigned(assignments);

  // A rule wherever the placement changes. The route already orders local
  // before cloud, so this is one comparison against the previous row rather
  // than a grouping pass -- the API owns the order, the UI only draws it.
  return rows.map((row, index) => {
    const { label, Icon, color } = modelDestination(
      row.model,
      row.placement,
      cloudProvider,
      (row as RoutedAvailableModel).location,
    );
    return {
      value: row.model,
      label: modelLabel(row.model),
      ariaLabel: row.model,
      title: row.model,
      icon: <Icon size={11} className={`${color} shrink-0`} aria-label={label} />,
      hint: label,
      dividedAbove: index > 0 && row.placement !== rows[index - 1].placement,
    };
  });
}

/** First writer wins if one target somehow appears under two placements; the
 * alternative is showing no icon at all, which is worse than showing the one
 * it was first seen with. */
function dedupeAssigned(
  assignments: ModelAssignment[],
): { model: string; placement: string }[] {
  const placements = new Map<string, string>();
  for (const row of assignments) {
    if (!placements.has(row.target)) placements.set(row.target, row.placement);
  }
  return Array.from(placements.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([model, placement]) => ({ model, placement }));
}

function AssignmentRow({
  row, choices, destination, tokens, onAssign, onReset, overridden, switching,
}: Pick<ModelPanelProps, "onAssign" | "onReset"> & {
  row: ModelAssignment;
  choices: SelectOption[];
  destination: ReturnType<typeof modelDestination>;
  tokens: number | undefined;
  overridden: boolean;
  switching: boolean;
}) {
  const routed = row as RoutedAssignment;
  const edit = useMutation({
    mutationFn: (model: string | null) =>
      model === null ? onReset(row.tag) : onAssign(row.tag, model),
  });
  const pending = switching || edit.isPending;
  const failure = edit.isError
    ? (edit.variables === null ? resetReason : refusalReason)(edit.error, row.tag)
    : null;
  const persistentError = routed.error?.trim() || null;
  const pendingModel = routed.pending_model?.trim() || null;
  const source = assignmentSource(routed.source);
  return (
    <li className="space-y-2 py-3 text-xs">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h3 className="text-base font-semibold text-zinc-800 dark:text-ink-heading">
          {activityLabel(row.tag)}
        </h3>
        {tokens !== undefined && (
          <span className="tabular-nums text-zinc-500 dark:text-ink-secondary" title="Input + output tokens in the usage window">
            {compact(tokens)} tokens
          </span>
        )}
        <span className={destination.color}>{destination.label}</span>
        {source && (
          <span className="text-zinc-500 dark:text-ink-secondary" title={source.title}>{source.label}</span>
        )}
        {pendingModel && (
          <span
            className="font-mono text-warn"
            title={`Saved choice awaiting verification: ${pendingModel}`}
          >
            Saved choice: {modelLabel(pendingModel)}
          </span>
        )}
        {(failure || persistentError) && (
          // The span carries the reason, not the glyph: phosphor's `IconProps`
          // has no `title`, and the same wrapper is what `ActivityView` uses
          // for its warn indicator. The gateway's own sentence, not a
          // paraphrase -- it is the only thing distinguishing "this model
          // cannot serve tools" from "the service could not be reached", and
          // those have opposite remedies.
          <span
            role="img"
            className="shrink-0 text-warn"
            aria-label={failure || persistentError || undefined}
            title={failure || persistentError || undefined}
          >
            <Warning size={12} aria-hidden="true" />
          </span>
        )}
        {overridden && (
          <button
            type="button"
            onClick={() => edit.mutate(null)}
            disabled={pending}
            aria-label={`Reset ${row.tag} to profile default`}
            title="Reset to profile default"
            className="shrink-0 text-accent-ink hover:underline disabled:opacity-50"
          >
            Reset
          </button>
        )}
      </div>
      <div className="flex">
        <Select
          bordered
          value={row.target}
          display={pendingModel ? (
            <span className="truncate font-mono text-warn" title={`Saved choice awaiting verification: ${pendingModel}`}>
              {modelLabel(pendingModel)}
            </span>
          ) : undefined}
          options={choices}
          onChange={(model) => {
            if (needsChange(row, model)) {
              edit.mutate(model);
            }
          }}
          disabled={pending}
          ariaLabel={`Model assigned to ${row.tag}`}
          ariaDescription={`Full model ID: ${row.target}`}
          title={row.target}
          className="min-w-0 flex-1 font-mono text-xs text-zinc-600 dark:text-ink-secondary"
        />
      </div>
    </li>
  );
}

function assignmentSource(source: RoutedAssignment["source"]): { label: string; title: string } | null {
  if (source === "override") return { label: "Personal choice", title: "Personal choice for this profile" };
  if (source === "deployment") return { label: "Installation default", title: "Default supplied with this installation" };
  if (source === "build") return { label: "App default", title: "Default supplied by this app build" };
  return null;
}

/** Why an assignment was refused, in one line, for a tooltip.
 *
 * The server's message is used as-is wherever there is one. A 422 from
 * `PUT /models/{tag}` carries the deployment's own words -- that a model
 * cannot serve a tag that sends tools, and what it said when asked -- and
 * replacing that with a generic "could not change model" would throw away the
 * only part that tells the user whether to pick a different model or go and
 * look at the service.
 */
function refusalReason(error: unknown, tag: string): string {
  const message = error instanceof Error ? error.message.trim() : "";
  return message || `Could not change the model for ${tag}.`;
}

function resetReason(error: unknown, tag: string): string {
  const message = error instanceof Error ? error.message.trim() : "";
  return message || `Could not reset the model for ${tag}.`;
}
