// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The `/auth` half of the client, as its own module.
 *
 * Shares `request<T>` with `api.ts` rather than restating it: the two copies
 * that used to exist drifted by exactly the lines nobody thought to port.
 */
import { ApiError, request } from "./api";
import type {
  ConnectorAuth,
  CredentialStored,
  GatewayHealth,
  GraphFinish,
  GraphHealth,
  GraphStart,
} from "./types";

/**
 * Deadline for `GET /auth/status`.
 *
 * Generous because the route is genuinely slow and stays slow: `check_auth()`
 * makes a live network call for five of six connectors, serially, and the
 * GitHub client alone retries four times with a backoff. The endpoint is
 * faithful to what `cos auth status` does rather than being a faster second
 * implementation of it, so the frontend absorbs the latency with a skeleton.
 */
export const STATUS_TIMEOUT_MS = 45_000;

/** Deadline for one device-code poll. One request, one upstream POST. */
const POLL_TIMEOUT_MS = 15_000;

/**
 * Deadline for `GET /auth/graph/health`.
 *
 * A fraction of `STATUS_TIMEOUT_MS` because this route is a fraction of that
 * one: a single Graph call behind a server-side cache, not a serial sweep of
 * six connectors. Stated explicitly rather than omitted -- `request()` has no
 * default timeout at all (`api.ts`: a missing `timeoutMs` means no
 * `AbortController` is created), so leaving it off would let a poll started
 * every 60s hang forever and accumulate.
 */
const HEALTH_TIMEOUT_MS = 10_000;

/** Deadline for `GET /auth/gateway/health`. Same reasoning as
 * `HEALTH_TIMEOUT_MS`: the route is cheap by construction (a credential-store
 * read and, at most, one short-timeout probe of Lemonade's own health
 * endpoint -- never a call to the gateway itself), so a poll started every
 * 60s should never need long to answer. */
const GATEWAY_HEALTH_TIMEOUT_MS = 10_000;

/** The 409 body's `retry_after`, in seconds, when the server sent one.
 *
 * The cadence must come from the server. AAD's device-code minimum is
 * typically 5s, and polling faster makes the token endpoint answer
 * `slow_down` on essentially every call -- so the sign-in never completes
 * while looking perfectly healthy. */
export function retryAfterSeconds(error: unknown): number | null {
  if (!(error instanceof ApiError) || error.reason !== "authorization_pending") return null;
  const value = error.data?.retry_after;
  return typeof value === "number" ? value : null;
}

export const authApi = {
  status: () => request<ConnectorAuth[]>("/auth/status", undefined, STATUS_TIMEOUT_MS),

  /** Whether the Microsoft session still works, on its own.
   *
   * Separate from `status()` rather than derived from it, because the two
   * have opposite cost profiles: that one sweeps six connectors serially and
   * rotates this very refresh token on the way past, which is why nothing
   * polls it. This one is cheap enough to poll, which is what lets the app
   * notice a revoked session rather than waiting for the user to work out
   * why mail, calendar and Teams all went quiet at once. */
  graphHealth: () =>
    request<GraphHealth>("/auth/graph/health", undefined, HEALTH_TIMEOUT_MS),

  /** `force` issues a device code even when a token already exists, which is
   * what makes onboarding re-runnable. Omitted by default so the plain call
   * keeps answering `{already: true}` rather than minting a code nobody asked
   * for. Safe to abandon: the stored token is replaced only on a successful
   * poll, never by starting. */
  graphStart: (force = false, personalClientId?: string) =>
    request<GraphStart>("/auth/graph/start", {
      method: "POST",
      body: JSON.stringify({ force, personal_client_id: personalClientId }),
    }),

  /** Polls once. Throws `ApiError` with `reason === "authorization_pending"`
   * while the user has not finished -- which is a 409, not an error state to
   * show. */
  graphFinish: () =>
    request<GraphFinish>("/auth/graph/finish", { method: "POST" }, POLL_TIMEOUT_MS),

  github: (values: Record<string, string>) =>
    request<CredentialStored>("/auth/github", {
      method: "POST",
      body: JSON.stringify({ token: values.token ?? "" }),
    }),

  /** A Jira credential, as plain fields -- never as a finished header.
   *
   * Two endpoints, distinguished by whether an `email` is present:
   *
   * - **Atlassian Cloud** (`cloud_atlassian`, `url` empty): account email plus
   *   API token. The backend assembles HTTP Basic.
   * - **Xilinx Jira** (`xilinx_atlassian`, `url` set): a personal access token
   *   alone. The backend assembles `Token <pat>`.
   *
   * **Deliberately not assembled here**, in either shape. A frontend that
   * base64'd the Cloud pair would hold the finished header in a JS string and
   * in a React state tree; one that prefixed `Token ` would make what the user
   * pasted differ from what is sent, which is the difference that makes a
   * rejection impossible to reason about from the screen. The backend builds
   * both (`auth/connect.basic_header` / `token_header`), and the same values
   * cross the same wire either way.
   *
   * `url` is forwarded rather than hardcoded empty. It used to be pinned to
   * `""`, which silently made the Cloud endpoint the only reachable one from
   * the UI no matter what the screen offered. */
  jira: (values: Record<string, string>) =>
    request<CredentialStored>("/auth/jira", {
      method: "POST",
      body: JSON.stringify({
        email: values.email ?? "",
        token: values.token ?? "",
        url: values.url ?? "",
      }),
    }),

  /** `name` is a KEY name, not a provider -- empty means this install's
   * first ("amd-gateway"). One paste registers every provider that key
   * serves; see `GatewayKey` for why the two are not the same list. */
  gateway: (values: Record<string, string>) =>
    request<CredentialStored>("/auth/gateway", {
      method: "POST",
      body: JSON.stringify({ key: values.key ?? "", name: values.name ?? "" }),
    }),

  /** Deletes a stored key, and clears Lemonade's own copy for every provider
   * that used it. Does not un-*register* those providers with Lemonade --
   * there is no endpoint for that, and the server's own response `detail`
   * says so; this call does not pretend otherwise. */
  gatewayForget: (name: string) =>
    request<CredentialStored>("/auth/gateway/forget", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),

  /** Whether every onboarded provider's key is in a state cloud calls can
   * use -- see `GatewayHealth` for why `ok` does not mean "proven to resolve
   * a model", only "there is a key and something to register it with". */
  gatewayHealth: () =>
    request<GatewayHealth>("/auth/gateway/health", undefined, GATEWAY_HEALTH_TIMEOUT_MS),
};
