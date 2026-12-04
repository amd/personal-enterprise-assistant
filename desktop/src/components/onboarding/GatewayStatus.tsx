// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { CheckCircle, Info, WarningCircle } from "@phosphor-icons/react";
import { TONE_TEXT } from "../../lib/tone";
import type { GatewayProvider } from "../../lib/types";

/**
 * Where each cloud provider's key is coming from, one row each.
 *
 * **`ConnectionStatus`'s shape, not its data.** That component takes
 * `ConnectorAuth` rows from `GET /auth/status`, and there is no connector
 * behind the gateway key -- no source signs in with it, so it has no row
 * there and never will (`routes/auth.py` is keyed on credentials, and this
 * credential belongs to no source). Synthesising a fake `ConnectorAuth` to
 * get a line on that list would put a row in the one endpoint whose contract
 * is "one row per source", which is the invariant the whole fan-out depends
 * on. So this is a second small renderer sharing the first one's visual
 * grammar -- glyph, name, grey detail -- and nothing else.
 *
 * Without it the gateway is invisible everywhere except its own onboarding
 * screen: Settings' Accounts list showed six sources and no mention of the
 * credential every cloud-routed call actually depends on.
 *
 * **`none` is attention, not idle.** A provider with no key anywhere is the
 * one state here that stops a model call from landing, so it reads like
 * GitHub's missing-token row rather than like Hacker News' "nothing to sign
 * in to". `env` and `stored` are both genuinely done, and are reported apart
 * because only one of them survives the variable being renamed -- which is
 * exactly the question someone looking at this list is asking.
 */

function describe(row: GatewayProvider): { text: string; tone: "ok" | "info" | "attention" } {
  if (row.source === "env") {
    return { text: `set by ${row.env_var}`, tone: "info" };
  }
  if (row.source === "stored") {
    // Names the KEY, not just "stored". Two providers can be served by one
    // credential (`GatewayKey`), so "key stored" alone invited the reading
    // that each row has its own -- which is the assumption that left one
    // provider registered with nothing while the other worked.
    return {
      text: `using ${row.key_name} — ${row.length} characters, sha256[:12]=${row.sha256_12}`,
      tone: "ok",
    };
  }
  return { text: "no key — cloud-routed calls to this provider cannot land", tone: "attention" };
}

const GLYPH = { ok: CheckCircle, info: Info, attention: WarningCircle } as const;
// `info` shares `warn`'s ink with `attention` for the reason `ConnectionStatus`
// records: the glyph carries the difference, and colour was never carrying the
// meaning on its own.
const COLOUR = { ok: TONE_TEXT.ok, info: TONE_TEXT.warn, attention: TONE_TEXT.warn } as const;

/** The group's own tone: the worst of its members.
 *
 * A heading that reads OK over a provider with no key would be the summary
 * contradicting the thing it summarises, and the heading is what someone
 * scanning the list actually reads. */
function worstTone(providers: GatewayProvider[]): "ok" | "info" | "attention" {
  if (providers.some((row) => row.source === "none")) return "attention";
  if (providers.some((row) => row.source === "env")) return "info";
  return "ok";
}

export function GatewayStatus({
  providers,
  grouped = false,
}: {
  providers: GatewayProvider[];
  /** Put a named "LLM gateway" heading above the rows, with the per-provider
   * lines nested under it.
   *
   * On by default nowhere, because the two call sites want opposite things.
   * In Settings' Accounts list these rows sit among GitHub, Jira and Mail,
   * where `amdoai` and `amdonprem` are registry names that mean nothing to
   * the person reading — two unexplained entries among six they recognise.
   * In the wizard the pane's own heading already says "LLM gateway" two
   * lines above, so a second one repeats it. */
  grouped?: boolean;
}) {
  if (providers.length === 0) return null;

  const rows = (
    <ul className="space-y-3">
      {providers.map((row) => {
        const { text, tone } = describe(row);
        const Glyph = GLYPH[tone];
        return (
          <li key={row.provider} className="flex items-start gap-2 text-sm">
            <Glyph size={15} className={`shrink-0 mt-0.5 ${COLOUR[tone]}`} weight="fill" />
            <div className="min-w-0">
              <span className="font-medium">{row.label}</span>
              <span className="text-zinc-500 dark:text-ink-secondary"> — {text}</span>
            </div>
          </li>
        );
      })}
    </ul>
  );

  if (!grouped) return rows;

  const tone = worstTone(providers);
  const Glyph = GLYPH[tone];
  return (
    <div className="space-y-2">
      <div className="flex items-start gap-2 text-sm">
        <Glyph size={15} className={`shrink-0 mt-0.5 ${COLOUR[tone]}`} weight="fill" />
        <div className="min-w-0">
          <span className="font-medium">LLM gateway</span>
          <span className="text-zinc-500 dark:text-ink-secondary">
            {" "}
            — the key every cloud-routed model call is served through
          </span>
        </div>
      </div>
      {/* Indented to the width of the parent's glyph and gap, so the nesting
          is the alignment rather than a second bullet style. A provider is a
          detail *of* the gateway, not a sibling of GitHub. */}
      <div className="pl-[23px]">{rows}</div>
    </div>
  );
}

/**
 * The one line the collapsed summary shows instead of an account.
 *
 * `ConnectedSummary` otherwise falls back to "the account is not reported",
 * which is true of this credential and useless: a subscription key has no
 * account, so the sentence describes a gap that is never going to be filled
 * rather than the thing the user wants confirmed, which is *where each key is
 * coming from*. Returns null when there is nothing to summarise, so the
 * existing fallback still covers the loading case.
 */
export function gatewayAccount(providers: GatewayProvider[] | undefined): string | null {
  if (!providers || providers.length === 0) return null;
  const WHERE = { env: "environment variable", stored: "stored key", none: "no key" } as const;
  return providers.map((row) => `${row.label} (${WHERE[row.source]})`).join(", ");
}
