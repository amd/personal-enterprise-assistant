// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowSquareOut, Copy, WarningCircle } from "@phosphor-icons/react";
import { openUrl } from "@tauri-apps/plugin-opener";
import { ApiError } from "../../lib/api";
import { authApi, retryAfterSeconds } from "../../lib/authApi";
import { TONE_TEXT } from "../../lib/tone";
import { useGraphHealth } from "../../hooks/useApi";
import { Button } from "../ui/Button";
import { Step, Steps } from "./Steps";
import { useOpenedAutomatically } from "./autoOpened";
import type { AuthState, GraphStart } from "../../lib/types";

/**
 * Microsoft sign-in: the device-code flow, driven from here.
 *
 * One screen covers mail, calendar **and** Teams, because all three read
 * `graph.token`. Teams has no sign-in of its own -- its Skype token is a FOCI
 * swap off the same refresh token -- which is why there is no Teams screen and
 * why this one says so.
 *
 * **The poll cadence comes from the server, never from a literal here.** AAD
 * sets a minimum interval, typically 5s, and polling faster makes the token
 * endpoint answer `slow_down` on essentially every call: the flow then never
 * completes while every part of this screen looks perfectly healthy. The
 * initial value comes from `/auth/graph/start` and each 409 can revise it.
 *
 * **Nothing is done on the user's behalf.** The browser opens only from the
 * click handler below -- never on mount, never on entering this step.
 */
/** What the banner says, per state. The two strings issue #38's spec cedes to
 * #29: a session that has ended and an account that was never connected are
 * different situations and had been rendering as the same silence.
 *
 * `ok` and `unreachable` are absent on purpose -- a working session needs no
 * banner, and "we could not reach Microsoft to check" is not something to put
 * in front of someone whose session is probably fine. */
const SESSION_NOTE: Partial<Record<AuthState, string>> = {
  expired:
    "Your Microsoft session has ended. Sign in again to restore mail, calendar and Teams.",
  needs_sign_in:
    "You have not connected Microsoft yet. Sign in to enable mail, calendar and Teams.",
};

export function GraphStep({
  onConnected,
  connectedAs,
  force = false,
}: {
  onConnected: () => void;
  /** Who the stored token belongs to, when there is one. Read from
   * `/auth/status` rather than from `/auth/graph/start`, which answers only
   * `{already: true}` and deliberately says nothing about whom. */
  connectedAs?: string;
  /** Issue a device code even though a token already exists.
   *
   * **The wizard passes this on every mount**, because unforced the route
   * short-circuits on `is_authenticated()` -- a *presence* check, not a
   * liveness one (`auth/graph_auth.py:165`) -- and the `flow.already` branch
   * below then says "Signed in" over a credential that may be revoked.
   *
   * Defaults to `false` so a caller that reaches this step **without a click
   * behind it** does not mint a code nobody asked for. Issue #29's automatic
   * opener is that caller, and it does not pass this prop at all -- it is
   * overridden inside the effect by `useOpenedAutomatically()`, because the
   * wizard passes `true` on every mount and cannot tell the two opens apart
   * from where it sits. */
  force?: boolean;
}) {
  const [flow, setFlow] = useState<GraphStart | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  // `copied` is the button's own 1.5s "Copied" flash and resets itself; this
  // one does not, because step one stays done once the code is on the
  // clipboard. Two booleans rather than one with two meanings.
  const [copiedOnce, setCopiedOnce] = useState(false);
  const [upn, setUpn] = useState<string | null>(null);
  // Read here rather than taken as a prop, deliberately: the usual instinct
  // is right in general and wrong in this file. This component is built
  // inside the module-level `STEPS` array in `ConnectWizard.tsx` and called
  // through `Step.body`, so a prop means widening that signature -- and that
  // array is the surface issue #38 is rewriting. Same cached query, no extra
  // request. Do not "fix" this back into a prop.
  const health = useGraphHealth();
  const autoOpened = useOpenedAutomatically();
  // One `start` per mount. React 18's StrictMode mounts effects twice in
  // development, and a second `start()` would mint a second device code over
  // the top of the one on screen -- there is a single global flow with no id,
  // so every poll would then poll a code the user never saw.
  const started = useRef(false);
  const consumerClientId = import.meta.env.VITE_MICROSOFT_PERSONAL_CLIENT_ID;
  const [choosingAccount, setChoosingAccount] = useState(Boolean(consumerClientId));
  const [personal, setPersonal] = useState(false);

  useEffect(() => {
    if (started.current || choosingAccount) return;
    started.current = true;
    authApi
      // Both rules at once, and neither alone is the behaviour anyone wants.
      // The wizard passes `force` unconditionally (issue #38) because unforced
      // the route short-circuits on a *presence* check and reports "Signed in"
      // over a dead credential. But a screen the wizard opened **by itself**
      // has no click anywhere in its chain, and the spec
      // (`docs/connect_wizard_spec.md`, Microsoft section) requires it to show
      // the expired copy and leave the mint behind the button. So `autoOpened`
      // vetoes `force`, rather than either one winning outright.
      .graphStart(autoOpened ? false : force)
      .then(setFlow)
      .catch((cause: unknown) =>
        setError(cause instanceof Error ? cause.message : String(cause)),
      );
    // The `started` ref is what keeps this to one call, so these being in the
    // dependency list cannot cause a second start -- they are here because the
    // effect reads them, not because a change should re-run anything.
  }, [autoOpened, choosingAccount, force]);

  const polling = flow !== null && !flow.already && upn === null;

  useEffect(() => {
    if (!polling) return;
    let cancelled = false;
    let timer: number | undefined;

    const tick = () => {
      authApi
        .graphFinish()
        .then((done) => {
          if (cancelled) return;
          setUpn(done.upn ?? "your Microsoft account");
          onConnected();
        })
        .catch((cause: unknown) => {
          if (cancelled) return;
          const seconds = retryAfterSeconds(cause);
          if (seconds !== null) {
            // Still waiting. Honour whatever cadence the server last asked
            // for -- it carries the backed-off interval after a `slow_down`.
            timer = window.setTimeout(tick, seconds * 1000);
            return;
          }
          setError(cause instanceof ApiError ? cause.detail : String(cause));
        });
    };

    timer = window.setTimeout(tick, (flow?.interval ?? 5) * 1000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [polling, flow?.interval, onConnected]);

  const copy = useCallback(() => {
    if (!flow?.user_code) return;
    void navigator.clipboard.writeText(flow.user_code).then(() => {
      setCopied(true);
      setCopiedOnce(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  }, [flow?.user_code]);

  // Above the branch split, not inside either arm, and that placement is the
  // whole fix. A revoked-but-present refresh token leaves `is_authenticated()`
  // true, so `/auth/graph/start` short-circuits to `{already: true}` and the
  // `flow.already || upn` arm below renders "Signed in" -- about a session
  // that is dead. Copy added only to the numbered-steps arm would never
  // execute in exactly the case this screen was opened for.
  const note = health.data ? SESSION_NOTE[health.data.state] : undefined;
  const banner = note ? (
    <p className={`flex items-start gap-2 text-sm ${TONE_TEXT.warn}`}>
      <WarningCircle size={15} weight="fill" className="shrink-0 mt-0.5" />
      <span>{note}</span>
    </p>
  ) : null;

  function beginSignIn(usePersonal: boolean) {
    started.current = true;
    setChoosingAccount(false);
    setPersonal(usePersonal);
    setUpn(null);
    setFlow(null);
    setError(null);
    setCopied(false);
    setCopiedOnce(false);
    const request = usePersonal
      ? authApi.graphStart(true, consumerClientId)
      : authApi.graphStart(true);
    request.then(setFlow).catch((cause: unknown) => {
      setError(cause instanceof Error ? cause.message : String(cause));
    });
  }

  if (choosingAccount) {
    return (
      <div className="space-y-3">
        {health.data?.state === "expired" && <p>Your Microsoft session has ended.</p>}
        <p>Choose the Microsoft account to connect.</p>
        <Button onClick={() => beginSignIn(false)}>Work or school account</Button>
        <Button onClick={() => beginSignIn(true)}>Personal Outlook.com account</Button>
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-y-3">
        <p role="alert" className="text-sm text-rose-600 dark:text-rose-400">
          Microsoft sign-in did not finish. {error}
        </p>
        <Button onClick={() => beginSignIn(personal)}>Try sign-in again</Button>
        <p className="text-xs text-zinc-500 dark:text-ink-secondary">
          For work or school accounts, you can also run <code>cos auth graph</code> in a terminal.
        </p>
      </div>
    );
  }

  if (!flow) {
    return (
      <p className="text-sm text-zinc-500 dark:text-ink-secondary">
        Starting sign-in…
      </p>
    );
  }

  if (flow.already || upn) {
    const who = upn ?? connectedAs;
    return (
      <div className="space-y-5">
        {!personal && banner}
        <p className="text-sm">
          Signed in{who ? ` as ${who}` : ""}.
        </p>
        {/* Not a dead end. Re-running onboarding is how you switch account,
            or repair a token that exists but has stopped working -- and
            without this the screen says "connected" and offers no way
            through. Starting a new sign-in cannot cost you this one: the
            stored token is replaced only when a new sign-in completes, so
            abandoning this leaves you signed in as you are now. */}
        <Button
          onClick={() => consumerClientId ? setChoosingAccount(true) : beginSignIn(false)}
        >
          Sign in with a different account
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {!personal && banner}
      <Steps>
        <Step
          n={1}
          label="Copy this one-time code"
          state={copiedOnce ? "done" : "current"}
        >
          <div className="flex items-center gap-3">
            <code className="flex-1 text-center text-lg font-mono tracking-[0.2em] rounded-md bg-zinc-100 dark:bg-surface-hover py-2.5">
              {flow.user_code}
            </code>
            <Button onClick={copy} aria-label="Copy the code">
              <span className="flex items-center gap-1.5">
                <Copy size={14} />
                {copied ? "Copied" : "Copy"}
              </span>
            </Button>
          </div>
        </Step>

        <Step
          n={2}
          label="Open the sign-in page and enter it"
          state={copiedOnce ? "current" : "todo"}
        >
          <Button
            variant="primary"
            className="w-full"
            onClick={() => void openUrl(flow.verification_url ?? "")}
          >
            <span className="flex items-center justify-center gap-1.5">
              Open the sign-in page
              <ArrowSquareOut size={14} />
            </span>
          </Button>
        </Step>

        <Step n={3} label="Wait here — this screen confirms it">
          <p className="text-sm text-zinc-500 dark:text-ink-secondary">
            Teams is enabled by the same sign-in; it has none of its own.
          </p>
        </Step>
      </Steps>
    </div>
  );
}
