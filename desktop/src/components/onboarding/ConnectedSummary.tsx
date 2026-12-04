// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { CheckCircle } from "@phosphor-icons/react";
import { TONE_TEXT } from "../../lib/tone";
import { Button } from "../ui/Button";

/**
 * What a connected screen says instead of its form.
 *
 * **Primary content, not a footnote.** It sits where the first step would
 * otherwise be, because the thing a returning user most needs from this screen
 * is "you are already done here" -- and a wizard that leads with an empty form
 * says the opposite before they have read a word of it.
 *
 * **A word and a glyph, never colour alone, and no green.** Green is not in the
 * AMD palette at all (`lib/tone.ts`), and `tests/test_design_tokens.py:260-283`
 * fails the build on `emerald|green|...` in any `className`. `TONE_TEXT.ok` is
 * ordinary high-contrast ink; the tick and the word "Connected" are what carry
 * the meaning, which is what the never-by-colour-alone rule asks for anyway.
 *
 * **The account is named, never invented.** `/auth/status` supplies it for
 * every credential that has one -- the UPN for Microsoft, the login for GitHub
 * -- and where no row carries one this says so plainly rather than filling the
 * gap with the connector's name. "Connected as GitHub" would read as an
 * account and be a claim nobody made.
 *
 * **Exactly one action.** Re-connecting is the only thing left to do here, and
 * offering it beside anything else would make the screen a menu again.
 */
export function ConnectedSummary({
  account,
  accountVerb = "signed in as",
  action,
  onReconnect,
}: {
  /** From `/auth/status`, or null where no row for this credential has one. */
  account: string | null;
  /** How `account` relates to the credential. Defaults to the sign-in reading,
   * which is right for every screen but the gateway: a subscription key has no
   * account at all, so what that screen puts here is where each provider's key
   * comes from, and "signed in as amdoai (environment variable)" would be a
   * claim about an identity nobody holds. */
  accountVerb?: string;
  /** The action's label. Per screen: signing in again and replacing a pasted
   * token are different acts and a shared verb would describe neither. */
  action: string;
  onReconnect: () => void;
}) {
  return (
    <div className="space-y-5">
      <div className="flex items-start gap-2">
        <CheckCircle
          size={16}
          weight="fill"
          className={`shrink-0 mt-0.5 ${TONE_TEXT.ok}`}
        />
        <p className="text-sm">
          <span className="font-medium">Connected</span>
          {account ? ` — ${accountVerb} ${account}.` : " — the account is not reported."}
        </p>
      </div>
      <Button onClick={onReconnect}>{action}</Button>
    </div>
  );
}
