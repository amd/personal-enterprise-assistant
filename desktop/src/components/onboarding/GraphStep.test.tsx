// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { GraphStep } from "./GraphStep";
import { AutoOpenedContext } from "./autoOpened";
import { useGraphHealth } from "../../hooks/useApi";
import { authApi } from "../../lib/authApi";
import type { GraphHealth } from "../../lib/types";

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

vi.mock("../../hooks/useApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../hooks/useApi")>();
  return { ...actual, useGraphHealth: vi.fn() };
});

vi.mock("../../lib/authApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/authApi")>();
  return { ...actual, authApi: { ...actual.authApi, graphStart: vi.fn(), graphFinish: vi.fn() } };
});

const EXPIRED_TEXT =
  "Your Microsoft session has ended. Sign in again to restore mail, calendar and Teams.";
const NEEDS_SIGN_IN_TEXT =
  "You have not connected Microsoft yet. Sign in to enable mail, calendar and Teams.";

function health(data: GraphHealth | undefined): ReturnType<typeof useGraphHealth> {
  return {
    data,
    isLoading: false,
    isError: false,
  } as unknown as ReturnType<typeof useGraphHealth>;
}

beforeEach(() => {
  vi.clearAllMocks();
  // The numbered-steps branch's default: no device code pending yet, resolved
  // after mount. Individual tests override this.
  vi.mocked(authApi.graphStart).mockResolvedValue({
    already: false,
    user_code: "ABCD-1234",
    verification_url: "https://microsoft.com/devicelogin",
    interval: 5,
  });
});

describe("GraphStep's session banner", () => {
  it("shows the expired-session string when the session has ended", async () => {
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "expired" }));
    renderWithClient(<GraphStep onConnected={() => {}} />);

    expect(await screen.findByText(EXPIRED_TEXT)).toBeTruthy();
  });

  it("shows the never-connected string when Microsoft has not been connected", async () => {
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "needs_sign_in" }));
    renderWithClient(<GraphStep onConnected={() => {}} />);

    expect(await screen.findByText(NEEDS_SIGN_IN_TEXT)).toBeTruthy();
  });

  it("shows neither string when the session is healthy", async () => {
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "ok" }));
    renderWithClient(<GraphStep onConnected={() => {}} />);

    // Wait for the component to settle past "Starting sign-in..." before
    // asserting an absence, or this would pass for the wrong reason.
    await screen.findByText(/Copy this one-time code/);
    expect(screen.queryByText(EXPIRED_TEXT)).toBeNull();
    expect(screen.queryByText(NEEDS_SIGN_IN_TEXT)).toBeNull();
  });

  it("renders the expired banner in the 'Signed in' branch too, not only the numbered-steps branch", async () => {
    // A revoked-but-present refresh token leaves `is_authenticated()` true,
    // so `/auth/graph/start` short-circuits to `{already: true}` and the
    // screen renders "Signed in..." -- about a session that is dead. The
    // banner has to be visible in exactly this branch, since it is the one
    // case the screen exists for.
    vi.mocked(authApi.graphStart).mockResolvedValue({ already: true });
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "expired" }));
    renderWithClient(<GraphStep onConnected={() => {}} />);

    expect(await screen.findByText(/Signed in/)).toBeTruthy();
    expect(screen.getByText(EXPIRED_TEXT)).toBeTruthy();
  });
});

/**
 * Two rules meet in one expression here, and each is load-bearing for a
 * different issue, so all three arms are pinned rather than the interesting
 * one.
 *
 * Issue #38: the wizard passes `force` on **every** mount, because unforced
 * the route short-circuits on a presence check and reports "Signed in" over a
 * credential that may be revoked.
 *
 * Issue #29: a screen the wizard opened **by itself** has no click anywhere in
 * its chain, and `docs/connect_wizard_spec.md`'s Microsoft section forbids
 * minting a device code at Microsoft from it.
 *
 * So `autoOpened` vetoes `force`. Either rule alone is satisfiable by code
 * that breaks the other -- forcing always, or never -- which is why the veto
 * arm is a test and not a comment.
 */
describe("GraphStep's mount effect", () => {
  it("does not force when neither the caller nor the context asks it to", async () => {
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "ok" }));
    renderWithClient(<GraphStep onConnected={() => {}} />);

    await screen.findByText(/Copy this one-time code/);
    expect(authApi.graphStart).toHaveBeenCalledTimes(1);
    expect(authApi.graphStart).toHaveBeenCalledWith(false);
  });

  it("forces on a click-opened mount, which is every mount the wizard makes", async () => {
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "ok" }));
    renderWithClient(<GraphStep onConnected={() => {}} force />);

    await screen.findByText(/Copy this one-time code/);
    expect(authApi.graphStart).toHaveBeenCalledTimes(1);
    expect(authApi.graphStart).toHaveBeenCalledWith(true);
  });

  it("does not force on an automatically-opened mount, even though the wizard asked it to", async () => {
    vi.mocked(useGraphHealth).mockReturnValue(health({ state: "expired" }));
    renderWithClient(
      <AutoOpenedContext.Provider value={true}>
        <GraphStep onConnected={() => {}} force />
      </AutoOpenedContext.Provider>,
    );

    await screen.findByText(EXPIRED_TEXT);
    expect(authApi.graphStart).toHaveBeenCalledTimes(1);
    expect(authApi.graphStart).toHaveBeenCalledWith(false);
  });
});

it("offers a new code after declined consent and stays incomplete until sign-in succeeds", async () => {
  vi.mocked(useGraphHealth).mockReturnValue(health({ state: "needs_sign_in" }));
  vi.mocked(authApi.graphStart).mockResolvedValueOnce({
    already: false, user_code: "FIRST-CODE", interval: 0,
  });
  vi.mocked(authApi.graphFinish).mockRejectedValueOnce(new Error("Consent declined"));
  const connected = vi.fn();
  renderWithClient(<GraphStep onConnected={connected} />);
  expect((await screen.findByRole("alert")).textContent).toContain("Consent declined");
  fireEvent.click(screen.getByRole("button", { name: "Try sign-in again" }));
  expect(await screen.findByText("ABCD-1234")).toBeTruthy();
  expect(authApi.graphStart).toHaveBeenLastCalledWith(true);
  expect(connected).not.toHaveBeenCalled();
});

afterEach(() => vi.unstubAllEnvs());

it("uses the configured personal registration only after the user chooses Outlook.com", async () => {
  vi.stubEnv("VITE_MICROSOFT_PERSONAL_CLIENT_ID", "cb6abb23-641f-4828-9c40-c53a011be296");
  vi.mocked(useGraphHealth).mockReturnValue(health({ state: "needs_sign_in" }));
  renderWithClient(<GraphStep force onConnected={() => {}} />);
  expect(authApi.graphStart).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Personal Outlook.com account" }));
  expect(await screen.findByText("ABCD-1234")).toBeTruthy();
  expect(authApi.graphStart).toHaveBeenCalledExactlyOnceWith(true, "cb6abb23-641f-4828-9c40-c53a011be296");
});
