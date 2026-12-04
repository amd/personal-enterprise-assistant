// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { CaretDown, Cloud, Cpu, Desktop, Warning } from "@phosphor-icons/react";
import { useAssignModel, useModels, useResetModel, useUsage } from "../hooks/useApi";
import { relativeToNow } from "../lib/time";
import { compact } from "./UsageBar";
import { Select, type SelectOption } from "./ui/Select";
import { SkeletonLines } from "./ui/Skeleton";
import type { AvailableModel, ModelAssignment } from "../lib/types";

/**
 * One block per task tag, holding everything about that tag inline.
 *
 * Six rows -- one per `Tag` -- each showing four regions without a gesture:
 * what the tag does, which model is assigned to it, when it last ran, and
 * whether that model is local or in the cloud. This replaces a compact line
 * plus a section-wide hover card: the card held the model name and the
 * timestamp, so the only way to read either was to hover, and the line
 * underneath it duplicated the activity it already showed.
 *
 * Every call names its model directly, so "assigned" is config rather than
 * something the code chose at the call site -- which is why the model is the
 * one editable field here.
 *
 * The section carries no errors and no status text. A failed assignment --
 * the one thing that can still go wrong here -- does not get a sentence.
 * Prose in a 264px rail pushed the rows it described off their own line, and
 * the one that showed up in practice was a fetch failure repeated under
 * whichever tag was touched last. If an affordance is ever wanted it belongs
 * after the label as an indicator, not as a paragraph.
 *
 * **That affordance is now wanted, and it is built as that sentence says.**
 * A refused assignment used to be invisible: `useAssignModel` had no error
 * path, so react-query swallowed the rejection, `onSuccess` never fired, and
 * the `<Select>` snapped back to its old value with nothing said. From the
 * user's seat "silently snapped back" and "accepted, then every message
 * fails" are the same event -- which is the whole complaint behind the
 * server-side refusal, so leaving it backend-only would have closed half the
 * defect. It is one glyph after the label, carrying the gateway's own reason
 * as its tooltip and its accessible name. Still no prose, still no
 * section-wide status line.
 */
export function ModelPanel() {
  const { data, isLoading, error } = useModels();
  const usage = useUsage();
  const [open, setOpen] = useState(false);

  if (isLoading) return <SkeletonLines count={3} />;
  // A models outage must not take the rest of the pane down with it.
  if (error || !data) return null;

  const choices = modelOptions(data.available, data.assignments);
  // Undefined while usage is loading or down, so the row shows a dash rather than a false 0.
  const tokensByTag = usage.data
    ? new Map(usage.data.by_tag.map((r) => [r.tag, r.input_tokens + r.output_tokens]))
    : undefined;

  return (
    <div className="py-1">
      {/* The same badge-and-heading treatment as "Chats" (`ChatsPane.tsx:67`),
          so the two read as peer sections of one rail rather than a titled
          list with a label floating above it. */}
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls="jobs-list"
        className={`flex items-center gap-2 w-full px-1 rounded-md text-left hover:bg-zinc-200/60 dark:hover:bg-surface-hover transition-colors ${
          open ? "mb-2" : ""
        }`}
      >
        <span className="w-7 h-7 rounded-lg bg-accent-ink/15 text-accent-ink flex items-center justify-center shrink-0">
          <Cpu size={16} weight="bold" />
        </span>
        <span className="text-sm font-medium flex-1">Jobs</span>
        <CaretDown
          size={12}
          aria-hidden
          className={`text-zinc-500 dark:text-ink-secondary transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>

      <ul
        id="jobs-list"
        hidden={!open}
        className={open ? "divide-y divide-zinc-100 dark:divide-separator" : "hidden"}
      >
        {data.assignments.map((row) => (
          <AssignmentRow
            key={row.tag}
            row={row}
            choices={choices}
            tokens={tokensByTag ? (tokensByTag.get(row.tag) ?? 0) : undefined}
          />
        ))}
      </ul>
    </div>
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
  dictate: "Voice",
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

function Placement({ placement }: { placement: string }) {
  return placement === "cloud" ? (
    <Cloud size={11} className={`${PLACEMENT_TEXT.cloud} shrink-0`} aria-label="Cloud" />
  ) : (
    <Desktop size={11} className={`${PLACEMENT_TEXT.local} shrink-0`} aria-label="Local" />
  );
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
): SelectOption[] {
  const rows: { model: string; placement: string }[] = available?.length
    ? available
    : dedupeAssigned(assignments);

  // A rule wherever the placement changes. The route already orders local
  // before cloud, so this is one comparison against the previous row rather
  // than a grouping pass -- the API owns the order, the UI only draws it.
  return rows.map((row, index) => ({
    value: row.model,
    icon: <Placement placement={row.placement} />,
    hint: row.placement === "cloud" ? "Cloud" : "Local",
    dividedAbove: index > 0 && row.placement !== rows[index - 1].placement,
  }));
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

/**
 * One tag as a block of four regions, two per line.
 *
 * Line one is the state of the tag and when it last ran; line two is the
 * model it is assigned to and where that model runs. The pane is 264px, so
 * four regions cannot be four columns -- the model names alone are longer
 * than that -- and stacking is what lets the name stay legible rather than
 * truncating to a prefix that is the same for every cloud row.
 */
function AssignmentRow({
  row,
  choices,
  tokens,
}: {
  row: ModelAssignment;
  choices: SelectOption[];
  tokens: number | undefined;
}) {
  const assign = useAssignModel();
  const reset = useResetModel();
  const pending = assign.isPending || reset.isPending;
  // Whichever action ran last owns the indicator; starting one clears the
  // other's stale refusal so the glyph never describes an older attempt.
  const failure = assign.isError
    ? refusalReason(assign.error, row.tag)
    : reset.isError
      ? resetReason(reset.error, row.tag)
      : null;
  return (
    <li className="px-1 py-1.5 text-xs">
      <div className="flex items-baseline gap-1.5">
        {/* Reserved for the live activity indicator (#9), which needs a
            per-tag signal the API does not carry yet. Holding the slot now
            keeps the labels from shifting sideways when it lands, and it is
            deliberately empty: `last_used.at` recency is a record of the
            past, not a light saying something is running. */}
        <span className="w-2 shrink-0" aria-hidden="true" />
        <span className="flex-1 truncate font-medium text-zinc-800 dark:text-ink-heading">
          {activityLabel(row.tag)}
          <span
            className="ml-1 font-normal tabular-nums text-zinc-500 dark:text-ink-secondary"
            title="Input + output tokens in the usage window"
          >
            ({tokens === undefined ? "--" : `${compact(tokens)} tok`})
          </span>
        </span>
        {/* After the label, as this file's own note says such an affordance
            should be. Not next to the `<Select>`: the picker has already
            snapped back by the time this renders, so an indicator beside it
            would point at the value that is still fine. `assign.mutate`
            resets the mutation on each call, so choosing again clears this
            without anything having to dismiss it. */}
        {failure && (
          // The span carries the reason, not the glyph: phosphor's `IconProps`
          // has no `title`, and the same wrapper is what `ActivityView` uses
          // for its warn indicator. The gateway's own sentence, not a
          // paraphrase -- it is the only thing distinguishing "this model
          // cannot serve tools" from "the service could not be reached", and
          // those have opposite remedies.
          <span
            role="img"
            className="shrink-0 text-warn"
            aria-label={failure}
            title={failure}
          >
            <Warning size={12} aria-hidden="true" />
          </span>
        )}
        {/* Only where a stored choice exists: a row already on the build's
            default has nothing to reset. This is the in-app way out of an
            assignment that stopped working after it was stored -- the reset
            needs no Lemonade, unlike the picker beside it. */}
        {row.overridden && (
          <button
            type="button"
            onClick={() => {
              assign.reset();
              reset.mutate(row.tag);
            }}
            disabled={pending}
            aria-label={`Reset ${row.tag} to default`}
            title="Reset to default"
            className="shrink-0 text-accent-ink hover:underline disabled:opacity-50"
          >
            Reset
          </button>
        )}
        <span className="shrink-0 text-zinc-400 dark:text-ink-secondary whitespace-nowrap">
          {row.last_used ? relativeToNow(row.last_used.at) : "--"}
        </span>
      </div>

      <div className="flex items-center gap-1.5 pl-2">
        {/* `target`, not `model`: it is the registry name, so it matches the
            options and is what the endpoint takes. Choosing a row installs
            the routing policy server-side and the reply replaces every row
            here -- the picker is disabled while that is in flight, because
            a second choice landing on the first one's rollback would install
            a policy for an assignment nobody made. */}
        <Select
          value={row.target}
          options={choices}
          onChange={(model) => {
            if (model !== row.target) {
              reset.reset();
              assign.mutate({ tag: row.tag, model });
            }
          }}
          disabled={pending}
          ariaLabel={`Model assigned to ${row.tag}`}
          className="min-w-0 flex-1 font-mono text-xs text-zinc-600 dark:text-ink-secondary"
        />
        {/* The word, not just the icon. The icon on the button comes from the
            chosen *option*, so it disappears in the degraded list where a
            target is absent from `available`; this is read off the row itself
            and is always there. It is a label, not a control -- placement
            follows from the model, so choosing one is how you change it. */}
        <PlacementLabel placement={row.placement} />
      </div>
    </li>
  );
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

function PlacementLabel({ placement }: { placement: string }) {
  const cloud = placement === "cloud";
  return (
    <span className={`shrink-0 ${cloud ? PLACEMENT_TEXT.cloud : PLACEMENT_TEXT.local}`}>
      {cloud ? "Cloud" : "Local"}
    </span>
  );
}
