// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { StageRow } from "../../lib/types";

/**
 * Where a job's model actually runs, in the three terms a person uses.
 *
 * The backend's `placement` is strictly binary -- `Literal["local", "cloud"]`
 * (`api/schemas.py:539`) -- and it has to stay that way, because it answers a
 * privacy question ("does this leave the machine") that genuinely has two
 * answers. "On-prem" is a third *location*, not a third privacy class: the
 * Instinct box is somewhere else, but it is on the AMD network rather than on
 * a vendor's. So the third tier is derived in the UI rather than asked for
 * from the API, and NOTHING here needs a backend change.
 *
 * The discriminator is the registry-name prefix on `ModelAssignment.target`,
 * which `models/catalogue.py:55-77` builds as `<provider>.<model>` and
 * `api/routes/models.py:155` passes through untouched. AGENTS.md's hard
 * constraint #26 is why that prefix exists at all: a bare model name does not
 * identify an assignable model, because the same model can be served by more
 * than one provider registration with different wire formats. The prefix is
 * the provider registration, and the provider registration is the machine.
 *
 * **`"agenthub"` is a fourth value here, and it is NOT a fourth answer to the
 * question above.** Agent Hub is a display endpoint -- a second machine that
 * happens to run the exact same local model as "This laptop" (the mockup
 * shows Searching on Agent Hub running `Qwen3-8B-GGUF`, identical to the
 * laptop's own jobs). There is no provider registration for it and no
 * registry-name prefix that could ever identify it, so `tierOf` below -- which
 * answers "what machine does this registry name live on" -- genuinely has
 * only three answers and must keep returning only three. `agenthub` is
 * produced instead by `profiles.ts`'s `displayTier`, which also knows which
 * routing *profile* is active; see that file for the other half of this.
 */
export type Tier = "local" | "agenthub" | "onprem" | "cloud";

/** Left to right, and that order is the point: the columns run from the
 * machine in front of you to the one you have never seen. Agent Hub sits
 * second because it is still local compute (see the `Tier` doc above), just
 * not on this machine. */
export const TIER_ORDER: readonly Tier[] = ["local", "agenthub", "onprem", "cloud"] as const;

/**
 * The provider registration that is AMD's own on-prem gateway.
 *
 * Named rather than inlined because it is the one string in this file that is
 * a fact about a deployment rather than about a shape. AGENTS.md #26 records
 * the live registrations: `amdoai` and `instinct-coder` are OpenAI-wire and
 * callable from here, `amdgw` is the same gateway's Anthropic surface and is
 * filtered out before it ever reaches an assignment.
 *
 * **This was `instinct-coder` and is now `amdonprem`, because the former
 * cannot be reached from this machine at all.** The Instinct appliance
 * uses a private CA that `lemond` does not trust: it verifies against a
 * CA list compiled into the binary, so the root being installed in
 * `Cert:\CurrentUser\Root` -- which is enough for every other client on the
 * machine, including this app's own `net.tls.ssl_context` -- does nothing for
 * it, and `SSL_CERT_FILE` is ignored because certifi's bundle is passed
 * explicitly. Measured 2026-10-13/14: provider registers, key lands
 * (`/cloud/auth` answers 409 "the env var takes precedence"),
 * `models_discovered: 0`, and a direct dispatch answers
 * `404 model_not_found`. `token_usage` confirms no call has EVER been routed
 * there. Lemonade PR 3716 is the fix (`docs/developer/models_and_providers.md`).
 *
 * `amdonprem` is the same idea reached a different way -- AMD's own on-prem
 * surface at `https://llm-api.amd.com/OnPrem`, behind the ordinary gateway
 * certificate and the same subscription key as `amdoai`. Measured on the same
 * day: 13 models discovered, and `amdonprem.Gemma-4-31B` answers a real
 * completion. The tier still means what it said -- off this laptop, on the
 * AMD network, not a vendor's -- so nothing about the privacy story changes.
 *
 * Restore `instinct-coder` here (and in `profiles.ts`'s `ENDPOINT_MODEL`, and
 * `config.py`'s `Tag.SUMMARIZE`) once a Lemonade that trusts that CA ships.
 */
export const ON_PREM_PROVIDER = "amdonprem";

/**
 * Which machine a registry name points at.
 *
 * Three rules, in order, and the ordering matters:
 *
 * 0. **`placement` decides it outright where the caller has one.** The server
 *    already answers "does this leave the machine" for every row it returns --
 *    `ModelAssignment.placement` and `AvailableModel.placement`, both
 *    `"local" | "cloud"` (`api/schemas.py`) -- and it knows, where a name can
 *    only be parsed. Pass it whenever you have the row.
 *
 *    **A name alone is genuinely ambiguous, and getting this wrong was not
 *    hypothetical.** The rules below read the first dot as the provider
 *    separator, so `Qwen3-0.6B-GGUF` -- a local model whose *version number*
 *    contains a dot -- parsed as provider `Qwen3-0` and was reported as
 *    CLOUD. The hero then offered it as the cloud tier's model, and applying
 *    Turbo moved four jobs onto a local 0.6B model while the UI drew them
 *    under Cloud. A privacy panel confidently reporting the opposite of the
 *    truth is the worst failure this file has, hence rule 0.
 *
 * The rules below are the fallback for a bare name with no row behind it:
 *
 * 1. **No dot at all means local.** A local model is addressed by its bare
 *    Lemonade name (`Qwen3-8B-GGUF`); only a cloud *provider registration*
 *    contributes a prefix. Structural, but NOT sufficient -- see rule 0 for
 *    the local names that do carry a dot.
 * 2. `cloudProvider` wins where it is known, so a deployment that somehow
 *    named its cloud registration `instinct-coder` is still reported as
 *    cloud. The privacy answer must never be downgraded by a naming accident.
 * 3. `instinct-coder.` is on-prem; **anything else with a prefix is cloud.**
 *    Deliberately the fallback rather than a match against a list of known
 *    cloud providers -- an unrecognised provider is far likelier to be a
 *    second cloud gateway than a second on-prem box, and guessing wrong in
 *    that direction tells the user their data stayed inside when it did not.
 *    It is also what mis-classified `Qwen3-0.6B-GGUF`: erring toward cloud is
 *    the safe direction for an unknown *provider* and the wrong one for a
 *    version number, which is why rule 0 exists rather than a cleverer parse.
 *
 * **This function must never be taught to return `"agenthub"`.** It answers
 * "what machine does this registry name live on", and a registry name alone
 * cannot distinguish "the laptop" from "Agent Hub" -- both run the bare local
 * name. Deciding between them needs the active routing profile, which this
 * function does not have and should not be given; that is `displayTier` in
 * `profiles.ts`.
 */
export function tierOf(
  target: string,
  cloudProvider?: string,
  /** The server's own answer for this row, where the caller has one. Only
   * `"local"` short-circuits: `"cloud"` still has to be split into on-prem
   * versus cloud, which the backend's binary field cannot do (`tiers.ts`'s
   * opening note on why the third tier is derived here at all). */
  placement?: string,
): Tier {
  if (placement === "local") return "local";
  const dot = target.indexOf(".");
  if (dot < 0) return "local";
  const provider = target.slice(0, dot);
  if (cloudProvider && provider === cloudProvider) return "cloud";
  return provider === ON_PREM_PROVIDER ? "onprem" : "cloud";
}

/** The column heading and the silicon under it.
 *
 * **The sub-line names the hardware and nothing else.** It used to carry a
 * second clause after a middot -- "runs offline", "leaves the machine" -- the
 * privacy consequence of putting a job here. That clause is gone: the column
 * is ~250px wide, so every one of them truncated mid-word ("AMD gateway ·
 * leaves s..."), which is worse than absent, and the activity strip now sits
 * on this line where the truncation used to be. The privacy answer is already
 * carried by the column ordering, the wash and the `TokenBar` below.
 *
 * "AMD on-prem", not "Instinct Coder": the Instinct appliance is unreachable
 * from here (see `ON_PREM_PROVIDER`), and a sub-line naming hardware that is
 * not serving the job is the one thing this field must never do -- it is the
 * line a reader checks to answer "where did my mail just go". */
export const TIER_META: Record<Tier, { name: string; where: string }> = {
  local: { name: "This laptop", where: "Ryzen AI" },
  agenthub: { name: "Agent Hub", where: "ThinkCentre X Ultra" },
  onprem: { name: "On-prem server", where: "AMD on-prem" },
  cloud: { name: "Cloud", where: "AMD gateway" },
};

/**
 * The tier's colour, as a fill only.
 *
 * Resolved per appearance, which is the lever `docs/design_language.md`
 * describes and not a stylistic choice: on white, AMD teal measures 2.15:1
 * and so cannot mark anything, not even a dot (WCAG 1.4.11 wants 3:1 for a
 * graphical object). Tinting a brand colour is forbidden by the brand sheet;
 * tinting black is explicitly permitted. So on-prem is the true AMD teal in
 * dark, where it is 9.77:1, and near-black in light.
 *
 * Local is AMD orange in both -- 3.15:1 on white clears the graphic floor and
 * 6.66:1 on black is comfortable -- and it is a product colour inside its own
 * product context, since local inference runs on Ryzen AI silicon.
 *
 * **Fill, never ink.** None of these clears the 4.5:1 text bar on white, and
 * none of them has to: the tier name and the state word are ordinary ink, so
 * colour is a cross-reference here rather than the carrier of meaning.
 *
 * **On-prem is the brand teal in BOTH appearances, which needs explaining,
 * because `docs/design_language.md` says in terms that teal "cannot be a dot
 * or a bar fill" on white.** That sentence is about an *unbordered* fill, and
 * it is right about one: teal is 2.15:1 on white, so a bare teal square has
 * no perceivable edge there. This used to resolve to near-black in light to
 * obey it -- and the result was a column whose artwork and wash were teal
 * while its marks were black, which read as a mistake rather than as a rule.
 *
 * The lever is `TIER_MARK_EDGE` below. WCAG 1.4.11 asks that the graphical
 * object be *perceivable*; it does not require the fill itself to carry that
 * contrast when the boundary does. A #6B6B6B hairline measures 5.33:1 on
 * white and 3.94:1 on black -- the one neutral stop that clears 3:1 on both
 * grounds -- so the square's shape is perceivable in either appearance and
 * the fill is then free to be the product colour. Nothing is tinted, which is
 * the move the brand sheet actually forbids.
 *
 * The three also separate by hue rather than by luminance: teal 188 degrees,
 * orange 19, cloud desaturated.
 *
 * **Agent Hub is AMD gold (`bg-amd-gold`, `#C1A968`) in both appearances --
 * it used to be near-black, matching the mockup's matte-tower chip, and that
 * is exactly what got reported: in dark mode `zinc-200` reads as near-white,
 * which sits too close to Cloud's own `dark:bg-zinc-400` two columns over.**
 * Gold is the same move on-prem already makes above: it is 2.30:1 on the
 * light ground -- the brand sheet's own figure, and well under the 3:1 floor
 * a bare fill needs -- so it cannot mark anything unaided. `TIER_MARK_EDGE`
 * is what carries the boundary instead, at 5.33:1 on white and 3.94:1 on
 * black, clearing the floor on both grounds without tinting the brand colour
 * itself. Fill only, exactly like every other tier here, never ink.
 *
 * **Known risk, left as-is rather than "fixed": gold sits at hue 44 degrees
 * against AMD orange's 19, and Agent Hub renders directly beside This
 * laptop.** The two are close enough in hue that they lean on saturation and
 * lightness, not hue, to separate -- the same role `TIER_MARK_EDGE` already
 * plays for the teal-on-white case above.
 *
 * **Violet was not the alternative.** `docs/design_language.md` assigns
 * violet to caution, deliberately and exclusively, and green/blue/red already
 * belong to NVIDIA/Intel/Radeon in this app's palette rules -- gold is what
 * is left in the sanctioned set.
 */
export const TIER_FILL: Record<Tier, string> = {
  local: "bg-amd-orange",
  agenthub: "bg-amd-gold",
  onprem: "bg-amd-teal",
  cloud: "bg-zinc-300 dark:bg-mark",
};

/**
 * The hairline that makes a tier mark perceivable regardless of its fill.
 *
 * The dark edge uses the control token to contrast with charcoal; see the
 * design-token checks. Applied to every tier, not only on-prem: a border on one
 * square and not the others would make the three different *shapes*, and the
 * shape is not what distinguishes them.
 */
export const TIER_MARK_EDGE = "border border-zinc-400 dark:border-control";

/**
 * The column wash, as an `rgb()` triple.
 *
 * The hue is the brand colour for the tier in both appearances. It always
 * was -- the marks above have now caught up with it, which is the point: a
 * teal wash behind black marks was the inconsistency that got reported.
 *
 * Cloud is the exception and gets a slate rather than its neutral grey,
 * because a grey wash over a grey ground is not a wash. It is lifted in dark
 * so it glows on black and dropped in light so it reads as distance on white.
 *
 * Agent Hub's wash used to be a plain graphite rather than a hue, matching the
 * near-black fill its mark used to carry. Now that the mark is AMD gold
 * (`TIER_FILL` above), the wash follows it to the same `#C1A968` triple --
 * `TIER_FILL`'s own docstring records that a teal wash behind black marks was
 * exactly this inconsistency the first time it shipped, and leaving the wash
 * graphite while the mark turned gold would reintroduce the identical
 * mismatch under a different tier.
 */
export const TIER_WASH: Record<Tier, { light: string; dark: string }> = {
  local: { light: "242,101,34", dark: "242,101,34" },
  agenthub: { light: "193,169,104", dark: "193,169,104" },
  onprem: { light: "0,194,222", dark: "0,194,222" },
  cloud: { light: "84,98,112", dark: "198,214,222" },
};

/**
 * Stage name to task tag.
 *
 * Needed because `StageRow.tag` is **empty until a stage first completes**
 * (`storage/stage_log.py:160-163` learns it from the completion), while a
 * stage publishes on ENTRY (`:208-209`). So the one row we most want to read
 * -- the stage that is running right now -- is precisely the row whose `tag`
 * is blank. The stage name is populated from the first byte, so it is the
 * signal and `tag` is the confirmation.
 *
 * Three stages are absent on purpose: `identity`, `fetch` and `cluster` call
 * no model, so they belong to no tier and must light nothing.
 */
export const STAGE_TAG: Record<string, string> = {
  classify: "classify",
  extract: "extract",
  associate: "associate",
  rank: "rank",
  narrate: "summarize",
  review: "code_review",
  chat: "chat",
};

/**
 * Which tags are executing right now, from the live sync snapshot.
 *
 * Two traps, both of which produce a confidently wrong answer rather than no
 * answer, so both are handled here rather than at the call site:
 *
 * - **`outcome` cannot tell you a stage is running.** `Span.outcome` defaults
 *   to `"ok"` (`stage_log.py:130`), so an in-flight stage already claims to
 *   have succeeded. `duration_ms === 0` is the test, because duration is only
 *   written on exit.
 * - **`tag` is blank on entry**, per `STAGE_TAG` above, so the stage name is
 *   what resolves it.
 *
 * A stage that resolves to neither -- an unknown name with no tag -- lights
 * nothing. That is the honest answer: we know something is running, but not
 * which machine is doing it, and lighting a column on a guess would be a
 * privacy claim made up.
 */
export function runningTags(stages: readonly StageRow[] | undefined): Set<string> {
  const tags = new Set<string>();
  for (const row of stages ?? []) {
    if (row.duration_ms !== 0) continue;
    const tag = row.tag || STAGE_TAG[row.stage];
    if (tag) tags.add(tag);
  }
  return tags;
}
