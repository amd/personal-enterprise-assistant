// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef, useState, type ReactNode } from "react";
import { ArrowSquareOut } from "@phosphor-icons/react";
import { openUrl } from "@tauri-apps/plugin-opener";
import { ApiError } from "../../lib/api";
import { TONE_TEXT } from "../../lib/tone";
import { Button } from "../ui/Button";
import { Step, Steps } from "./Steps";
import type { CredentialStored } from "../../lib/types";

/** One input on step two. */
export interface PasteField {
  /** The key this field's value is handed back under. */
  name: string;
  label: string;
  placeholder: string;
  /** Masked input. Default `true`. Set `false` for an account email, which is
   * not a secret and whose typos are invisible behind dots -- and a typo there
   * is the likeliest reason an Atlassian Cloud sign-in gets refused. */
  secret?: boolean;
}

interface Props {
  /** Where the credential is obtained. Opened from a click, never on mount. */
  sourceUrl: string;
  sourceLabel: string;
  /** Step one's own label -- what going to `sourceUrl` accomplishes. Separate
   * from `sourceLabel`, which is what the button itself does. */
  obtainLabel: string;
  /** Step two's label. */
  pasteLabel: string;
  /** What step two asks for. More than one because Atlassian Cloud wants an
   * email alongside the token: the two are sent as separate fields and the
   * header is assembled on the backend, so nothing here ever holds credential
   * material in a form other than what the user typed. */
  fields: PasteField[];
  help: ReactNode;
  /** Where the long version of `help` lives, when `help` had to be cut to fit.
   * Opened from a click, never on mount -- the same rule as `sourceUrl`. */
  moreInfoUrl?: string;
  save: (values: Record<string, string>) => Promise<CredentialStored>;
  onConnected: () => void;
}

/**
 * A credential that is obtained elsewhere and pasted here. GitHub and Jira.
 *
 * **The field stays editable after a rejection**, with the backend's own
 * message beside it. That is the whole difference between "fix the typo" and
 * "start again": the value is still there to be corrected, and nothing was
 * stored, so a working credential cannot have been lost by a bad paste.
 *
 * The values only ever leave this component as the body of one POST, exactly
 * as typed. Nothing is combined, encoded or otherwise turned into a header
 * here -- the backend does that, so what the user pasted and what goes on the
 * wire differ in one place rather than two. They are never put in a query
 * string, never logged, and never kept after the save: the response carries a
 * length and a `sha256[:12]` fingerprint instead, which is what tells two
 * pastes apart without reproducing either.
 */
export function PasteStep({
  sourceUrl,
  sourceLabel,
  obtainLabel,
  pasteLabel,
  fields,
  help,
  moreInfoUrl,
  save,
  onConnected,
}: Props) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<CredentialStored | null>(null);
  const first = useRef<HTMLInputElement>(null);

  // Every field, because a credential assembled from parts is only as complete
  // as its emptiest one -- and the backend would reject it with a message the
  // user cannot act on from here.
  const complete = fields.every((f) => (values[f.name] ?? "").trim().length > 0);

  async function submit() {
    if (!complete || saving) return;
    setSaving(true);
    setError(null);
    try {
      const trimmed = Object.fromEntries(
        fields.map((f) => [f.name, (values[f.name] ?? "").trim()]),
      );
      const result = await save(trimmed);
      setSaved(result);
      setValues({});
      onConnected();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : String(cause));
      // Left editable and focused on purpose -- see the component docstring.
      first.current?.focus();
    } finally {
      setSaving(false);
    }
  }

  if (saved) {
    return (
      <div className="space-y-2">
        <p className="text-sm">
          Saved {saved.length} characters
          {saved.account ? `, connected as ${saved.account}` : ""}.
        </p>
        <p className="text-xs font-mono text-zinc-500 dark:text-ink-secondary">
          sha256[:12]={saved.sha256_12}
        </p>
        {saved.detail && (
          <p className={`text-xs ${TONE_TEXT.warn}`}>{saved.detail}</p>
        )}
      </div>
    );
  }

  // Having typed something is the only thing this screen actually knows. It
  // deliberately does not claim step one is done -- whether a token was
  // created happens in a browser we cannot see -- and step three is marked
  // done by the `saved` branch above replacing the whole list. Any field, not
  // all of them: the step rail tracks where the user *is*, and someone part
  // way through a two-field form has left step one behind.
  const pasted = fields.some((f) => (values[f.name] ?? "").trim().length > 0);

  return (
    <Steps>
      <Step n={1} label={obtainLabel} state={pasted ? "todo" : "current"}>
        <div className="space-y-3">
          <div className="text-sm text-zinc-500 dark:text-ink-secondary">{help}</div>
          {/* The link shares the button's row rather than taking one of its
              own. A row costs ~32px here including its gap, and this step is
              the tallest on the tallest screen -- enough that step three's
              Connect button was being cut in half by the scroll boundary. A
              one-word link is not worth a row of the viewport. */}
          <div className="flex items-center gap-3">
            <Button onClick={() => void openUrl(sourceUrl)} className="flex-1">
              <span className="flex items-center justify-center gap-1.5">
                {sourceLabel}
                <ArrowSquareOut size={14} />
              </span>
            </Button>
            {moreInfoUrl && (
              // A real button, not an `<a href>`: this is a webview, and a
              // navigation here would replace the app rather than open a
              // browser. `openUrl` is in the handler, never an effect.
              <button
                type="button"
                onClick={() => void openUrl(moreInfoUrl)}
                // Underlined zinc rather than `text-accent`: a link is text,
                // and accent text on this pane's white background is the same
                // contrast trap the step circles avoid -- see `Steps.tsx`.
                className="shrink-0 inline-flex items-center gap-1 text-sm font-medium text-zinc-700 dark:text-ink-primary underline underline-offset-2 decoration-zinc-300 dark:decoration-zinc-600 hover:decoration-current"
              >
                See more info
                <ArrowSquareOut size={13} />
              </button>
            )}
          </div>
        </div>
      </Step>

      <Step n={2} label={pasteLabel} state={pasted ? "done" : "todo"}>
        <div className="space-y-2.5">
          {fields.map((f, at) => (
            <label key={f.name} className="block text-sm">
              <span className="text-zinc-500 dark:text-ink-secondary">{f.label}</span>
              <input
                ref={at === 0 ? first : undefined}
                // `password` so a shoulder-surfer and a screenshot both see
                // dots -- except where the field says otherwise.
                type={f.secret === false ? "text" : "password"}
                autoFocus={at === 0}
                spellCheck={false}
                autoComplete="off"
                value={values[f.name] ?? ""}
                placeholder={f.placeholder}
                onChange={(e) =>
                  setValues((prev) => ({ ...prev, [f.name]: e.target.value }))
                }
                onKeyDown={(e) => e.key === "Enter" && void submit()}
                className="mt-1.5 w-full rounded-md border border-zinc-300 dark:border-control bg-white dark:bg-surface-hover px-3 py-2 text-sm font-mono"
              />
            </label>
          ))}
        </div>
      </Step>

      <Step
        n={3}
        label="Connect — it is checked before it is stored"
        state={pasted ? "current" : "todo"}
      >
        <div className="space-y-3">
          {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
          <Button
            variant="primary"
            className="w-full"
            disabled={!complete || saving}
            onClick={() => void submit()}
          >
            {saving ? "Checking…" : "Connect"}
          </Button>
        </div>
      </Step>
    </Steps>
  );
}
