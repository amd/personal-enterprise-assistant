// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { ArrowSquareOut } from "@phosphor-icons/react";
import { openUrl } from "@tauri-apps/plugin-opener";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../lib/api";
import { authApi } from "../../lib/authApi";
import { keys, useGatewayHealth } from "../../hooks/useApi";
import { TONE_TEXT } from "../../lib/tone";
import { Button } from "../ui/Button";
import { SkeletonLines } from "../ui/Skeleton";
import type { GatewayKey, GatewayProvider } from "../../lib/types";

const KEY_MANAGEMENT_URL = "https://llm.amd.com/key-management";

/**
 * One paste box per KEY, with a status line per provider that key serves.
 *
 * **This used to be one block per provider, and that shape was the bug.** It
 * asserted that every provider has a credential of its own, so the single AMD
 * subscription key -- which serves both `amdoai` (`/OpenAI`) and `amdonprem`
 * (`/OnPrem`) -- got pasted into one block and left the other asking for a
 * key the user had already given. Measured consequence: `amdonprem`
 * registered with no key, discovered zero models, and every on-prem model
 * assignment was refused with a 422 that blamed the model. The server now
 * groups the same rows under the key each provider uses (`GatewayKey`), so
 * two providers sharing one credential ask for it once.
 *
 * A third provider on a *different* key simply adds a second box -- the
 * server derives the grouping from one map entry (`models/provider.py`'s
 * `KEY_NAME`), and nothing in this file enumerates keys or providers.
 *
 * **Its own component, not a reuse of `PasteStep`.** `PasteStep` is a fixed
 * three-step rail for one credential with one path in; this screen is N
 * independent blocks, each a *state machine* (stored has one action, none has
 * two alternatives), and a key can be in any state regardless of the others.
 * `KeyBlock` below reuses `PasteStep`'s actual pieces (`Button`, `openUrl` +
 * `ArrowSquareOut`, the same input styling, the same "leave it editable on
 * rejection" contract) rather than its shape.
 *
 * Health is read once here and handed down; each block manages only its own
 * form state, so a paste in one key's block cannot stomp another's.
 */
export function GatewayStep({ onConnected }: { onConnected: () => void }) {
  const { data, isLoading } = useGatewayHealth();
  const client = useQueryClient();

  // Refetched by every mutation below, and the health query key is
  // deliberately not the same key `onConnected` already invalidates
  // (`authStatus`, `graphHealth`) -- there is no connector row for "gateway",
  // so nothing else in the app would ever refresh this one.
  const refresh = () => {
    onConnected();
    void client.invalidateQueries({ queryKey: keys.gatewayHealth });
  };

  if (isLoading || !data) {
    return <SkeletonLines count={3} />;
  }

  return (
    <div className="space-y-5">
      {data.keys.map((item) => (
        <KeyBlock key={item.name} item={item} onChanged={refresh} />
      ))}
    </div>
  );
}

function KeyBlock({ item, onChanged }: { item: GatewayKey; onChanged: () => void }) {
  // Every provider pinned by its own variable means there is nothing left for
  // a stored key to serve -- but only then. One provider on a variable while
  // its sibling runs on the stored key must still show the box, or the
  // sibling has no way to be configured.
  const allPinned =
    item.providers.length > 0 && item.providers.every((row) => row.source === "env");

  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">{item.label}</p>
      {!allPinned && item.source === "stored" && (
        <StoredState item={item} onChanged={onChanged} />
      )}
      {!allPinned && item.source === "none" && <NoneState item={item} onChanged={onChanged} />}
      <ProviderLines providers={item.providers} />
    </div>
  );
}

/** Which providers this key serves, and where each one's key actually comes
 * from. An environment variable is per *provider*, not per key, so this is
 * the only place that difference can be shown -- and it must be shown rather
 * than folded into the key's own state, since `LEMONADE_AMDONPREM_API_KEY`
 * wins for on-prem while `amdoai` keeps using the pasted key. */
function ProviderLines({ providers }: { providers: GatewayProvider[] }) {
  if (providers.length === 0) return null;
  return (
    <ul className="space-y-1 pl-0.5 text-xs text-zinc-500 dark:text-ink-secondary">
      {providers.map((row) => (
        <li key={row.provider} className="flex flex-wrap items-baseline gap-1">
          <span className="font-mono">{row.label}</span>
          <span>—</span>
          {row.source === "env" ? (
            <span>
              set by <code className="font-mono">{row.env_var}</code>, which takes
              precedence over any key stored here
            </span>
          ) : row.source === "stored" ? (
            <span>using this key</span>
          ) : (
            <span>no key</span>
          )}
        </li>
      ))}
    </ul>
  );
}

function StoredState({
  item,
  onChanged,
}: {
  item: GatewayKey;
  onChanged: () => void;
}) {
  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // What the backend says actually happened. Two places hold this credential
  // -- our vault and Lemonade's process memory -- and only the server knows
  // whether the second one was reachable, so the outcome cannot be written
  // here in advance. The previous version did exactly that, printing a fixed
  // caveat about a restart which was then the *only* thing the screen said
  // about a removal that did not fully take.
  const [outcome, setOutcome] = useState<string | null>(null);

  async function remove() {
    setRemoving(true);
    setError(null);
    try {
      const result = await authApi.gatewayForget(item.name);
      setOutcome(result.detail ?? null);
      onChanged();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : String(cause));
    } finally {
      setRemoving(false);
    }
  }

  return (
    <div className="space-y-2">
      <p className="text-sm">
        {item.length} characters, sha256[:12]={item.sha256_12}
      </p>
      {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
      <Button onClick={() => void remove()} disabled={removing}>
        {removing ? "Removing…" : "Remove"}
      </Button>
      {outcome && <p className={`text-xs ${TONE_TEXT.neutral}`}>{outcome}</p>}
    </div>
  );
}

function NoneState({
  item,
  onChanged,
}: {
  item: GatewayKey;
  onChanged: () => void;
}) {
  const [key, setKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    if (!key.trim() || saving) return;
    setSaving(true);
    setError(null);
    try {
      await authApi.gateway({ key: key.trim(), name: item.name });
      setKey("");
      onChanged();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : String(cause));
      // Left as typed, same contract as `PasteStep`: a rejection must not
      // cost the user their partially-corrected paste.
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3">
      {/* Open by default -- pasting a key is the path most people take, and a
          collapsed primary action reads as "there is nothing to do here". */}
      <details open className="space-y-2">
        <summary className="text-sm font-medium cursor-pointer select-none">
          Paste a key
        </summary>
        <div className="space-y-2 pl-0.5">
          {/* What the thing being asked for *is*. The pane's heading says
              where the key is used; this says what it is and where it comes
              from, which is the part someone who has never requested one
              needs before the link below means anything. */}
          <p className="text-sm text-zinc-500 dark:text-ink-secondary leading-6">
            An <span className="font-mono text-xs">Ocp-Apim-Subscription-Key</span> for
            AMD's internal LLM gateway. Request a new key for Chief of Staff on the
            key-management page, rather than reusing one from another tool, then
            paste it here.
          </p>
          <button
            type="button"
            onClick={() => void openUrl(KEY_MANAGEMENT_URL)}
            className="inline-flex items-center gap-1 text-sm font-medium text-zinc-700 dark:text-ink-primary underline underline-offset-2 decoration-zinc-300 dark:decoration-zinc-600 hover:decoration-current"
          >
            Get a key at llm.amd.com
            <ArrowSquareOut size={13} />
          </button>
          <label className="block text-sm">
            <span className="text-zinc-500 dark:text-ink-secondary">{item.label}</span>
            <input
              type="password"
              spellCheck={false}
              autoComplete="off"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void submit()}
              className="mt-1.5 w-full rounded-md border border-zinc-300 dark:border-control bg-white dark:bg-surface-hover px-3 py-2 text-sm font-mono"
            />
          </label>
          {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
          <Button
            variant="primary"
            disabled={!key.trim() || saving}
            onClick={() => void submit()}
          >
            {saving ? "Checking…" : "Connect"}
          </Button>
        </div>
      </details>

      {/* One variable per PROVIDER, not one per key -- Lemonade reads
          `LEMONADE_<PROVIDER>_API_KEY` and knows nothing about this app's
          grouping, so a key serving two providers has two variables and
          setting one pins only that provider. Listing them all is the honest
          form; collapsing to one would name a variable that leaves the
          sibling unconfigured. */}
      <details className="space-y-1.5">
        <summary className="text-sm font-medium cursor-pointer select-none">
          Set an environment variable instead
        </summary>
        <div className="pl-0.5 space-y-2 text-sm text-zinc-500 dark:text-ink-secondary">
          {item.providers.map((row) => (
            <div key={row.provider} className="space-y-1">
              <p>
                {row.label}: <code className="font-mono text-xs">{row.env_var}</code>
              </p>
              <p>
                <code className="font-mono text-xs">
                  setx {row.env_var} &quot;&lt;key&gt;&quot;
                </code>
              </p>
            </div>
          ))}
          <p>Then restart the app. This wins over a key stored here.</p>
        </div>
      </details>
    </div>
  );
}
