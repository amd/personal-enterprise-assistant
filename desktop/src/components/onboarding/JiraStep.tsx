// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { authApi } from "../../lib/authApi";
import { PasteStep } from "./PasteStep";

/** Which Jira the user's issues actually live in.
 *
 * This screen used to assume one answer and could not express the other. It
 * was pointed at Xilinx Jira's PAT tab, then moved wholesale to Atlassian
 * Cloud on the belief that the on-prem server was unreachable from here --
 * which is false: `xilinx_atlassian` is hosted on the same MCP platform as
 * `cloud_atlassian` and works with a PAT.
 *
 * So the screen had been wrong for one group of users and then wrong for the
 * other, and in both directions the failure read as a permissions problem. A
 * Cloud sign-in against an account whose issues are on-prem is refused with
 * "Jira resolved it to no account with access", which sends the reader off to
 * re-mint tokens forever against a site that was never going to have their
 * work in it. Asking is what stops that, and it is one click.
 */
type Instance = "cloud" | "onprem" | "customer";

/** Kept here rather than in `mcp_client.py`'s Python: the backend owns which
 * URL means what, and this is the one the *wizard* sends. The backend's
 * `ONPREM_URL` is the same string and `test_jira_endpoints_agree` pins them
 * together, so a change on either side fails a test rather than silently
 * splitting the two surfaces. */
const ONPREM_URL = "https://mcp-platform.amd.com/mcp/xilinx_atlassian";

const CLOUD_TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens";
/** The PAT tab on Xilinx Jira. A deep link because the profile page is not
 * where anyone would look for it. */
const ONPREM_TOKEN_URL = "https://jira.xilinx.com/secure/ViewProfile.jspa";
const CLOUD_TOKEN_GUIDE =
  "https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/";
const ONPREM_TOKEN_GUIDE =
  "https://confluence.atlassian.com/enterprise/using-personal-access-tokens-1026032365.html";

const CHOICES: { id: Instance; label: string; detail: string }[] = [
  { id: "customer", label: "Your Jira Cloud site", detail: "Direct connection" },
  {
    id: "cloud",
    label: "Atlassian Cloud",
    detail: "amd.atlassian.net",
  },
  {
    id: "onprem",
    label: "Xilinx Jira",
    detail: "jira.xilinx.com",
  },
];

export function JiraStep({ onConnected }: { onConnected: () => void }) {
  const [instance, setInstance] = useState<Instance>("customer");
  const onprem = instance === "onprem";
  const customer = instance === "customer";
  const url = onprem ? ONPREM_URL : "";

  return (
    <div className="space-y-4">
      <fieldset className="space-y-1.5">
        <legend className="text-sm text-zinc-500 dark:text-ink-secondary mb-1.5">
          Which Jira are your issues in?
        </legend>
        <div className="flex gap-2">
          {CHOICES.map((c) => (
            <button
              key={c.id}
              type="button"
              aria-pressed={instance === c.id}
              onClick={() => setInstance(c.id)}
              className={`flex-1 rounded-md border px-3 py-2 text-left transition-colors ${
                instance === c.id
                  ? "border-accent bg-accent/10"
                  : "border-zinc-300 dark:border-control hover:border-zinc-400 dark:hover:border-control"
              }`}
            >
              <span className="block text-sm font-medium">{c.label}</span>
              <span className="block text-xs font-mono text-zinc-500 dark:text-ink-secondary">
                {c.detail}
              </span>
            </button>
          ))}
        </div>
      </fieldset>

      {/* Keyed on the choice so switching instances throws away the previous
          form -- including a "Saved" panel from a connection that was just
          made to the *other* server, which would otherwise sit there claiming
          this one is done. */}
      <PasteStep
        key={instance}
        sourceUrl={onprem ? ONPREM_TOKEN_URL : CLOUD_TOKEN_URL}
        sourceLabel={onprem ? "Open your Jira profile" : "Create an API token"}
        obtainLabel={
          onprem ? "Create a personal access token" : "Create an Atlassian API token"
        }
        pasteLabel={onprem ? "Paste it here" : "Paste it here, with the account it belongs to"}
        fields={
          onprem
            ? [{ name: "token", label: "Personal access token", placeholder: "NTU1…" }]
            : [
                ...(customer ? [{
                    name: "site", label: "Jira Cloud site URL",
                    placeholder: "https://example.atlassian.net", secret: false,
                  }] : []),
                {
                  name: "email",
                  label: "Atlassian account email",
                  placeholder: "you@example.com",
                  // Not masked: an email is not a secret, and a typo in it is
                  // the likeliest reason this sign-in is refused -- which is
                  // precisely what dots would hide.
                  secret: false,
                },
                { name: "token", label: "API token", placeholder: "ATATT…" },
              ]
        }
        help={
          onprem ? (
            <ul className="space-y-1 list-disc pl-4">
              <li>
                Open the <strong>Personal Access Tokens</strong> tab, create one,
                then copy it — it is shown once.
              </li>
              {/* Said explicitly because the Cloud screen asks for one and the
                  reader has usually just come from it. */}
              <li>No email is needed — the token identifies you on its own.</li>
            </ul>
          ) : (
            <ul className="space-y-1 list-disc pl-4">
              <li>
                Click <strong>Create API token</strong>, name it, then copy it —
                it is shown once.
              </li>
              {/* Why two fields rather than one pasted header: the email is half
                  the credential, and saying so stops it reading as a "which
                  account are you?" formality that could be left blank. */}
              <li>Use the email of the account you created the token on.</li>
            </ul>
          )
        }
        moreInfoUrl={onprem ? ONPREM_TOKEN_GUIDE : CLOUD_TOKEN_GUIDE}
        save={(values) => authApi.jira({ ...values, url })}
        onConnected={onConnected}
      />
    </div>
  );
}
