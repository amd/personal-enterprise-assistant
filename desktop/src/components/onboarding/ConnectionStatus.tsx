// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { CheckCircle, Circle, Info, WarningCircle } from "@phosphor-icons/react";
import { TONE_TEXT } from "../../lib/tone";
import type { ConnectorAuth } from "../../lib/types";

/**
 * The sources behind one credential, and what each of them says.
 *
 * Three rows this app really produces are rendered wrongly by the obvious
 * implementation, and all three are here rather than discovered later.
 *
 * **1. GitHub answers `ok` with `account: "anonymous"` and no token at all**,
 * and carries a remedy *on an OK row*: "any fine-grained PAT raises this to
 * 5000/hour". A UI that shows remedies only for non-OK states hides exactly
 * the advice that matters most -- the anonymous quota is 60 requests/hour
 * **per IP**, and everyone behind this corporate NAT shares it; it was
 * observed already exhausted on first use. So the branch is on the account
 * being anonymous, not on the state being bad.
 *
 * **2. `hackernews` and `github` emit `cos scopes add ...` remedies**, which
 * are about *which topics and repositories to watch*, not about signing in.
 * Their `not_configured` is a scope-configuration state. Rendering those
 * remedies as a sign-in action would offer a sign-in button for what is
 * actually a topic picker, so they are shown as ordinary guidance and the
 * screen says plainly that there is nothing to sign in to.
 *
 * **3. A Teams `unavailable` row is not an actionable error.** Its remedy is
 * literally "Teams will be skipped; every other source is unaffected." Teams
 * rides an API Microsoft does not support, so it will break without notice
 * and the user cannot fix it. It is shown as information, never as something
 * that failed and is waiting on them.
 */

/** The anonymous-GitHub sentinel, from `connectors/github.py`. */
const ANONYMOUS = "anonymous";

type Tone = "ok" | "attention" | "info" | "idle";

function toneOf(row: ConnectorAuth): Tone {
  if (row.state === "ok") {
    return row.account === ANONYMOUS ? "info" : "ok";
  }
  // Nothing the user can do, and nothing else is affected -- see (3).
  if (row.state === "unavailable") return "info";
  if (row.state === "not_configured") return "idle";
  return "attention";
}

const GLYPH: Record<Tone, typeof CheckCircle> = {
  ok: CheckCircle,
  attention: WarningCircle,
  info: Info,
  idle: Circle,
};

/**
 * The four row tones map onto the three semantic ones in `lib/tone`, which is
 * the only place a brand ruling has to land.
 *
 * `info` takes `warn` rather than `neutral` because its headline case is (1)
 * above -- advice on an OK row that the user should act on. `neutral` is the
 * ink `idle` uses to mean "nothing to do here", which is the opposite reading.
 * It shares violet with `attention` and is still distinguishable, because the
 * glyph differs (Info vs WarningCircle) and colour was never carrying the
 * meaning alone.
 */
const COLOUR: Record<Tone, string> = {
  ok: TONE_TEXT.ok,
  attention: TONE_TEXT.warn,
  info: TONE_TEXT.warn,
  idle: "text-zinc-400 dark:text-ink-secondary",
};

/** "outlook_mail" reads as a database column; this is for a person. */
const LABELS: Record<string, string> = {
  gmail: "Gmail",
  outlook_mail: "Mail",
  outlook_calendar: "Calendar",
  teams: "Teams",
  github: "GitHub",
  jira: "Jira",
  hackernews: "Hacker News",
};

export function ConnectionStatus({ rows }: { rows: ConnectorAuth[] }) {
  if (rows.length === 0) return null;
  return (
    <ul className="space-y-3">
      {rows.map((row) => {
        const tone = toneOf(row);
        const Glyph = GLYPH[tone];
        return (
          <li key={row.source} className="flex items-start gap-2 text-sm">
            <Glyph size={15} className={`shrink-0 mt-0.5 ${COLOUR[tone]}`} weight="fill" />
            <div className="min-w-0">
              <span className="font-medium">{LABELS[row.source] ?? row.source}</span>
              {row.account && (
                <span className="text-zinc-500 dark:text-ink-secondary"> — {row.account}</span>
              )}
              {/* Shown for an OK row too, which is the point of (1) above. */}
              {(row.remedy ?? row.detail) && (
                <p className="text-xs text-zinc-500 dark:text-ink-secondary mt-0.5 break-words">
                  {row.remedy ?? row.detail}
                </p>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
