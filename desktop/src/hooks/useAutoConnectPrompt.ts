// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from "react";
import type { AuthState, GatewayHealth } from "../lib/types";

/** What this gate needs from the health query. A structural subset of what
 * `useGraphHealth()` returns, so the gate can be tested with three booleans
 * and no `QueryClient`, no `fetch`, and none of the five Tauri modules that
 * rendering `App` would drag in. */
export interface HealthLike {
  data?: { state: AuthState } | undefined;
  isLoading: boolean;
  isError: boolean;
}

/** Same shape, for `useGatewayHealth()`'s summary field. */
export interface GatewayHealthLike {
  data?: { state: GatewayHealth["state"] } | undefined;
  isLoading: boolean;
  isError: boolean;
}

/**
 * Whether the sign-in wizard should open itself.
 *
 * The behaviour issue #29 asks for, as a pure function of the health reading
 * plus one piece of memory. Extracted from `App` rather than written inline
 * because `App` cannot be rendered in a test without mocking
 * `@tauri-apps/api/window`, `@tauri-apps/api/core` and `invoke` -- and an
 * acceptance criterion with no harness is an acceptance criterion nobody
 * checks.
 *
 * **Opens on `expired` *and* `needs_sign_in`.** Both are the issue's "not
 * `ok`" -- a state that never triggers would have no need of the second piece
 * of auto-open copy the issue asks for. An earlier revision excluded
 * `needs_sign_in`, and that was wrong: it dropped half the criterion to dodge
 * a nag. The nag was real, though -- a user who never connects Microsoft reads
 * `needs_sign_in` *permanently*, so a dismissal held only in React state would
 * die with the process and the wizard would return at every launch, forever.
 * The fix is to persist the dismissal (below) rather than to drop the trigger.
 *
 * **`unreachable`, loading and error never open it either.** Being offline is
 * not evidence about the credential, and `data` is `undefined` for the first
 * paint of every launch -- a bare `state !== "ok"` test would fire on both.
 * The condition is a whitelist of one for exactly this reason.
 *
 * **Dismissal is per state, persisted, and not per timer.** An episode is a
 * contiguous run of one triggering state; a reading of `ok` ends it and
 * re-arms the gate. So dismissing stops the nagging now, and the wizard comes
 * back the next time the session is *found* broken after a good reading -- not
 * sixty seconds later. `unreachable` neither opens the wizard nor clears a
 * dismissal, because a network blip is not a transition about the credential.
 *
 * It is stored in `localStorage` *keyed to the state that was dismissed*, for
 * the two reasons above: it has to outlive the process, or the permanently
 * `needs_sign_in` user is nagged forever; and it has to be keyed, or that same
 * user's "no thanks" would also swallow the `expired` prompt later -- the one
 * case this whole gate exists for. `localStorage` is the right store because
 * this is a UI preference, not a credential: `lib/auth.ts` keeps the API token
 * out of it precisely because a compromised extension could read it back, and
 * "the user closed a dialog" is worth nothing to such a reader. Access is
 * wrapped in try/catch like `useCurrentTask`'s -- a Tauri webview can run with
 * storage disabled, and this must then degrade to per-process memory rather
 * than crash the app.
 *
 * **Health decides whether the wizard opens, never whether it stays open.**
 * Once a trigger opens it, the hook *latches*: `open` stays true and `step`
 * stays fixed until `dismiss()` -- the wizard's Close, Finish or Esc. An
 * earlier revision recomputed `open` from every reading, and that is right
 * for a one-screen re-auth prompt but wrong for onboarding: signing in
 * invalidates the health key, the next reading is `ok`, and the wizard was
 * unmounted mid-flow before the user could press Next to reach GitHub, Jira
 * and the rest (#167). Pasting a gateway key did the same at step 0. `step`
 * is captured with the latch for the same reason -- a reading that changes
 * while the wizard is open must not move the user to another screen.
 *
 * **Closing dismisses only a trigger that is still live.** One `onClose`
 * serves both the user who gives up and the user who finished, and the
 * health reading is what tells them apart. If the trigger that opened the
 * wizard still reads as a trigger, closing is a "no thanks" and is persisted
 * per state as below. If it has resolved (`ok`), nothing is written for it --
 * a dismissal recorded then would sit on disk and swallow the next
 * `expired`/`needs_key` prompt. In that resolved case any *other* trigger
 * still live at close is dismissed instead: the user has just walked through
 * a wizard that contains its step and closed it, and reopening the wizard
 * behind them at that step would be the nag this gate is built to avoid.
 *
 * **The gateway key is a second, independent trigger, and it outranks this
 * one.** `GET /auth/gateway/health`'s `needs_key` opens the wizard at step 0
 * (the gateway screen, which `ConnectWizard.STEPS` now leads with) rather
 * than step 1 (Microsoft) -- without this key, rank/narrate/chat have no
 * model to call, so it is the one credential whose absence makes the rest of
 * onboarding pointless. When both trigger at once, gateway wins: `open` is
 * true and `step` is 0, and `dismiss()` dismisses *only* the one that is
 * actually showing.
 *
 * **Its dismissal is a second, separate key, not a wider value under this
 * one.** A single stored string would work only if dismissing one trigger
 * could never need to leave the other live -- and it can: a user who
 * dismisses `needs_key` and then hits an `expired` Graph session must still
 * see the Microsoft prompt, not have it silently swallowed by the earlier
 * dismissal. `readDismissed`/`writeDismissed` below are untouched and still
 * own `expired`/`needs_sign_in`; `readGatewayDismissed`/`writeGatewayDismissed`
 * are their gateway-keyed siblings, reading and writing
 * `cos.autoConnectPrompt.dismissedGateway`. An `ok` reading re-arms only its
 * own trigger -- a healthy gateway does not clear a dismissed Graph episode,
 * and vice versa.
 */
const STORAGE_KEY = "cos.autoConnectPrompt.dismissed";
const GATEWAY_STORAGE_KEY = "cos.autoConnectPrompt.dismissedGateway";

/** The states that open the wizard. A whitelist, not `!== "ok"`. */
type Trigger = "expired" | "needs_sign_in";

function isTrigger(state: AuthState | undefined): state is Trigger {
  return state === "expired" || state === "needs_sign_in";
}

function readDismissed(): Trigger | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return raw === "expired" || raw === "needs_sign_in" ? raw : null;
  } catch {
    return null;
  }
}

function writeDismissed(value: Trigger | null): void {
  try {
    if (value === null) window.localStorage.removeItem(STORAGE_KEY);
    else window.localStorage.setItem(STORAGE_KEY, value);
  } catch {
    // Storage disabled -- the state below still holds for this process.
  }
}

/** The gateway's one trigger. A one-member whitelist is still a whitelist --
 * `unreachable` must not open the wizard (offline is not evidence about the
 * credential, exactly as `unreachable` is excluded for Graph above), and
 * `ok` obviously must not either. */
type GatewayTrigger = "needs_key";

function gatewayIsTrigger(
  state: GatewayHealth["state"] | undefined,
): state is GatewayTrigger {
  return state === "needs_key";
}

function readGatewayDismissed(): GatewayTrigger | null {
  try {
    const raw = window.localStorage.getItem(GATEWAY_STORAGE_KEY);
    return raw === "needs_key" ? raw : null;
  } catch {
    return null;
  }
}

function writeGatewayDismissed(value: GatewayTrigger | null): void {
  try {
    if (value === null) window.localStorage.removeItem(GATEWAY_STORAGE_KEY);
    else window.localStorage.setItem(GATEWAY_STORAGE_KEY, value);
  } catch {
    // Storage disabled -- the state below still holds for this process.
  }
}

/** `gatewayHealth` defaults to "nothing is wrong" rather than being required,
 * so every existing call site (and every test above that predates the
 * gateway trigger) keeps its exact behaviour with no second argument. */
const NO_GATEWAY_HEALTH: GatewayHealthLike = { isLoading: false, isError: false };

export function useAutoConnectPrompt(
  health: HealthLike,
  gatewayHealth: GatewayHealthLike = NO_GATEWAY_HEALTH,
): {
  open: boolean;
  /** Which `ConnectWizard` screen to open on -- 0 (gateway) when the gateway
   * trigger is the one showing, 1 (Microsoft) otherwise. Meaningless when
   * `open` is false, same as every other field here while closed. */
  step: number;
  dismiss: () => void;
} {
  const [dismissed, setDismissed] = useState<Trigger | null>(readDismissed);
  const [seen, setSeen] = useState<AuthState | undefined>(undefined);

  const state =
    health.isLoading || health.isError ? undefined : health.data?.state;

  // React's own "adjust state when a prop changes" pattern -- a set during
  // render, guarded by a comparison so it runs once per actual change and
  // cannot loop. An effect would be a render later, which here means one
  // frame of a wizard reopening itself after the user signed in.
  if (state !== seen) {
    setSeen(state);
    // Only `ok` ends an episode. `unreachable` must not: once the access
    // token lapses while offline, every reading for the rest of a flight or
    // a VPN drop comes back `unreachable`, and treating that as a good
    // reading would re-arm the gate mid-outage.
    if (state === "ok" && dismissed !== null) {
      setDismissed(null);
      // A write during render, guarded to the one transition that needs it,
      // and idempotent -- so a double invocation under StrictMode removes an
      // already-absent key. The alternative, an effect, would leave the
      // cleared flag on disk until a frame later.
      writeDismissed(null);
    }
  }

  // The gateway trigger's own piece of memory, parallel to the block above
  // and deliberately not sharing a single variable with it -- see the module
  // docstring's "second, separate key" note.
  const [gatewayDismissed, setGatewayDismissed] = useState<GatewayTrigger | null>(
    readGatewayDismissed,
  );
  const [gatewaySeen, setGatewaySeen] = useState<GatewayHealth["state"] | undefined>(undefined);

  const gatewayState =
    gatewayHealth.isLoading || gatewayHealth.isError ? undefined : gatewayHealth.data?.state;

  if (gatewayState !== gatewaySeen) {
    setGatewaySeen(gatewayState);
    if (gatewayState === "ok" && gatewayDismissed !== null) {
      setGatewayDismissed(null);
      writeGatewayDismissed(null);
    }
  }

  const gatewayOpen = gatewayIsTrigger(gatewayState) && gatewayDismissed !== gatewayState;
  const graphOpen = isTrigger(state) && dismissed !== state;

  // The open-latch -- see the module docstring. Set during render, like the
  // blocks above, so the frame that first reads a trigger is the frame that
  // shows the wizard. Gateway outranks Graph: without this key,
  // rank/narrate/chat have no model to call, so it is the credential whose
  // absence makes the rest of onboarding pointless. `step` is 0 for the
  // gateway screen and 1 for Microsoft (`ConnectWizard.STEPS`).
  const [latched, setLatched] = useState<Latch | null>(null);
  let current = latched;
  if (current === null && (gatewayOpen || graphOpen)) {
    current = gatewayOpen ? { trigger: "gateway", step: 0 } : { trigger: "graph", step: 1 };
    setLatched(current);
  }

  const dismiss = useCallback(() => {
    if (current === null) return;
    setLatched(null);
    const dismissGateway = () => {
      setGatewayDismissed(gatewayState as GatewayTrigger);
      writeGatewayDismissed(gatewayState as GatewayTrigger);
    };
    const dismissGraph = () => {
      setDismissed(state as Trigger);
      writeDismissed(state as Trigger);
    };
    // Still live: an explicit "no thanks" to the trigger that is showing, and
    // only to that one.
    if (current.trigger === "gateway" && gatewayOpen) return dismissGateway();
    if (current.trigger === "graph" && graphOpen) return dismissGraph();
    // Resolved: record nothing for it, but do not reopen behind the user for
    // a trigger whose step they have just walked past.
    if (gatewayOpen) dismissGateway();
    if (graphOpen) dismissGraph();
  }, [current, gatewayOpen, graphOpen, gatewayState, state]);

  // Meaningless while closed, so it defaults to 0 (the gateway screen,
  // `ConnectWizard.STEPS[0]`) rather than to Graph's index.
  return { open: current !== null, step: current?.step ?? 0, dismiss };
}

/** Which trigger opened the wizard, and the screen it opened on. */
interface Latch {
  trigger: "gateway" | "graph";
  step: number;
}
