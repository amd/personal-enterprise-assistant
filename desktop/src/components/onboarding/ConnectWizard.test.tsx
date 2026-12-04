// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { keys } from "../../hooks/useApi";
import { ConnectWizard } from "./ConnectWizard";
import type {
  ConnectorAuth,
  GatewayHealth,
  GraphHealth,
  GraphStart,
  ServiceStatus,
} from "../../lib/types";

// `openUrl` is a native Tauri plugin; jsdom has no window to hand it, and
// nothing here ever asserts it was called -- only that clicking it does not
// throw.
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

// The wizard must never sync on its own; the last screen's "Start first sync"
// is the only thing that may. Stubbed so the assertions are about *whether* it
// fired, not about reaching a backend. `status` too: `StartFirstSync` reads
// `/status`, and tests that care seed it into the cache instead.
vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, triggerSync: vi.fn(), status: vi.fn(() => new Promise(() => {})) },
  };
});

// Mock the API layer, not the hook -- `useAuthStatus` is real, so a test that
// drives `authApi.status` through loading, success and rejection exercises the
// genuine React Query wiring rather than a hand-rolled stand-in for it.
// `retryAfterSeconds` and `STATUS_TIMEOUT_MS` are pure re-exports GraphStep
// imports directly, so they are carried through `importOriginal` rather than
// stubbed.
vi.mock("../../lib/authApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/authApi")>();
  return {
    ...actual,
    authApi: {
      status: vi.fn(),
      graphHealth: vi.fn(),
      graphStart: vi.fn(),
      graphFinish: vi.fn(),
      github: vi.fn(),
      jira: vi.fn(),
      gateway: vi.fn(),
      gatewayForget: vi.fn(),
      gatewayHealth: vi.fn(),
    },
  };
});

import { authApi } from "../../lib/authApi";
import { api } from "../../lib/api";

const status = vi.mocked(authApi.status);
const graphHealth = vi.mocked(authApi.graphHealth);
const graphStart = vi.mocked(authApi.graphStart);
const graphFinish = vi.mocked(authApi.graphFinish);
const githubSave = vi.mocked(authApi.github);
const gatewayHealth = vi.mocked(authApi.gatewayHealth);
const triggerSync = vi.mocked(api.triggerSync);

// A real device-code payload, reused verbatim wherever a test needs Microsoft
// to open its steps -- "real" in the sense that this is the actual shape
// `/auth/graph/start` answers with, not a partial stand-in.
const FLOW: GraphStart = {
  already: false,
  user_code: "ABCD-EFGH",
  verification_url: "https://microsoft.com/devicelogin",
  interval: 5,
};

// `ok` on purpose, and it is the quiet answer rather than the arbitrary one.
// `GraphStep` renders issue #29's session banner off this, and only for
// `expired` and `needs_sign_in` -- so a healthy default leaves every assertion
// in this file about the wizard's own structure, with no extra prose on screen
// that none of them asked for. The banner's own behaviour is pinned next door,
// in `GraphStep.test.tsx`, where it is the subject rather than a side effect.
const HEALTHY: GraphHealth = { state: "ok" };

// Also the quiet default, and for the same reason: every test in this file
// except the ones specifically about the gateway screen (`ConnectWizard`'s
// own tests for it live beside `GatewayStep`'s) wants the gateway already
// settled, so the wizard opens past it with no extra prose on screen. `ok`
// requires every provider to carry a key, so both rows below are `stored`.
const GATEWAY_ROWS: GatewayHealth["providers"] = [
  {
    provider: "amdoai",
    label: "amdoai",
    env_var: "LEMONADE_AMDOAI_API_KEY",
    key_name: "amd-gateway",
    source: "stored",
    length: 32,
    sha256_12: "a".repeat(12),
  },
  {
    provider: "amdonprem",
    label: "amdonprem",
    env_var: "LEMONADE_AMDONPREM_API_KEY",
    // The same key as the row above -- one credential, two surfaces of the
    // AMD gateway. Both `stored` from one paste; they used to need two.
    key_name: "amd-gateway",
    source: "stored",
    length: 32,
    sha256_12: "a".repeat(12),
  },
];

const GATEWAY_OK: GatewayHealth = {
  state: "ok",
  providers: GATEWAY_ROWS,
  keys: [
    {
      name: "amd-gateway",
      label: "AMD gateway key",
      source: "stored",
      length: 32,
      sha256_12: "a".repeat(12),
      providers: GATEWAY_ROWS,
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  // The real `triggerSync` always returns a promise; a bare `vi.fn()` returns
  // undefined, and the wizard attaches a `.catch` to what it gets back.
  triggerSync.mockResolvedValue({ started: true, detail: "" });
  graphHealth.mockResolvedValue(HEALTHY);
  gatewayHealth.mockResolvedValue(GATEWAY_OK);
  graphStart.mockResolvedValue(FLOW);
  // Never resolves inside a test's lifetime: the real poll cadence is 5s+,
  // far past anything a test waits on, and no test here depends on a
  // completed sign-in arriving mid-render.
  graphFinish.mockReturnValue(new Promise(() => {}));
  status.mockResolvedValue([]);
});

/**
 * Render over a **warm** cache, which is the path that ships.
 *
 * `useAuthStatus` carries a 30s `staleTime` and the wizard is only opened from
 * Settings, which has already fetched `/auth/status` -- so in the app the first
 * paint normally already has its rows. A cold render cannot express that: rows
 * are `[]` on the first paint, every screen is correctly UNSETTLED, and a test
 * asserting a collapsed screen would be asserting the loading state instead.
 *
 * Tests 9, 10 and 13 deliberately use `renderWizard()` cold, because the cold
 * path is the thing they are about.
 */
// `initialStep` defaults to 1 (Microsoft), not `ConnectWizard`'s own default
// of 0 (the gateway screen) -- every test in this file is about one of the
// other four screens, and `GATEWAY_OK` above already settles the gateway
// screen on its own, so starting past it is what lets the rest of this file
// stay about what it was written to test. The gateway screen's own behaviour
// is `GatewayStep`'s file to pin.
function renderSettled(rows: ConnectorAuth[], initialStep = 1) {
  status.mockResolvedValue(rows);
  return renderWithClient(<ConnectWizard initialStep={initialStep} onClose={vi.fn()} />, [
    [keys.authStatus, rows],
  ]);
}

function renderWizard(initialStep = 1) {
  return renderWithClient(<ConnectWizard initialStep={initialStep} onClose={vi.fn()} />);
}

/** The screen's own heading. Reading it off the DOM rather than tracking an
 * index locally is what makes "page to the right screen" and "assert you got
 * there" the same check.
 *
 * Reads the `h3` the header renders, which used to be a caption below the
 * fold reading "Screen N of 5 — <name>". Asserting on the heading is the
 * stronger of the two: it is the text the user is actually meant to see, so
 * a change that made the name invisible again would fail here rather than
 * passing against a 12px line in the footer. */
function screenTitle(): string {
  return screen.getByRole("heading", { level: 3 }).textContent!;
}

/** Which screen the dots say we are on, 1-based. Separate from the heading
 * so a test can check position and identity independently. */
function screenNumber(): number {
  const label = screen.getByRole("img", { name: /^Screen \d+ of \d+$/ });
  return Number(/^Screen (\d+) of/.exec(label.getAttribute("aria-label")!)![1]);
}

function clickNext() {
  fireEvent.click(screen.getByText("Next"));
}

// -- Fixtures ----------------------------------------------------------------
// `ConnectorAuth` is a flat, fully-required shape -- every field is written out
// on every row below rather than spread from a partial, so nothing here needs
// a cast to satisfy it.

const MICROSOFT_SETTLED: ConnectorAuth[] = [
  {
    source: "outlook_mail",
    state: "ok",
    account: "you@example.com",
    detail: null,
    remedy: null,
    credential: "graph",
  },
  {
    source: "outlook_calendar",
    state: "ok",
    account: "you@example.com",
    detail: null,
    remedy: null,
    credential: "graph",
  },
  // `unavailable` WITH a remedy, and still SETTLED -- `unavailable` is a
  // steady state the predicate excludes before the remedy is ever looked at.
  // Getting this wrong (treating any non-null remedy as "needs attention")
  // would wrongly keep Microsoft's screen expanded forever.
  {
    source: "teams",
    state: "unavailable",
    account: null,
    detail: "Skype endpoint refused.",
    remedy: "Teams will be skipped; every other source is unaffected.",
    credential: "graph",
  },
];

const MICROSOFT_NEEDS_SIGN_IN: ConnectorAuth[] = ["outlook_mail", "outlook_calendar", "teams"].map(
  (source) => ({
    source,
    state: "needs_sign_in",
    account: null,
    detail: null,
    remedy: "cos auth graph",
    credential: "graph",
  }),
);

const MICROSOFT_EXPIRED: ConnectorAuth[] = ["outlook_mail", "outlook_calendar", "teams"].map(
  (source) => ({
    source,
    state: "expired",
    account: null,
    detail: "The stored token has expired.",
    remedy: "cos auth graph",
    credential: "graph",
  }),
);

const GITHUB_SETTLED: ConnectorAuth = {
  source: "github",
  state: "ok",
  account: "itomek",
  remedy: null,
  detail: null,
  credential: "github",
};

const GITHUB_NOT_CONFIGURED: ConnectorAuth = {
  source: "github",
  state: "not_configured",
  account: null,
  detail: null,
  remedy: null,
  credential: "github",
};

// The anonymous-quota trap `ConnectionStatus` already documents: `ok` with an
// account of "anonymous" carries a remedy and must NOT read as connected.
const GITHUB_ANONYMOUS: ConnectorAuth = {
  source: "github",
  state: "ok",
  account: "anonymous",
  remedy: "cos auth github  (any fine-grained PAT raises this to 5000/hour)",
  detail: "No token: 60 requests/hour.",
  credential: "github",
};

const GITHUB_ANONYMOUS_POSITIVE_TWIN: ConnectorAuth = {
  ...GITHUB_ANONYMOUS,
  account: "itomek",
  remedy: null,
};

const JIRA_SETTLED: ConnectorAuth = {
  source: "jira",
  state: "ok",
  account: "you@example.com",
  detail: null,
  remedy: null,
  credential: "jira",
};

const JIRA_NOT_CONFIGURED: ConnectorAuth = {
  source: "jira",
  state: "not_configured",
  account: null,
  detail: null,
  remedy: null,
  credential: "jira",
};

const HACKERNEWS_ROW: ConnectorAuth = {
  source: "hackernews",
  state: "ok",
  account: "public",
  remedy: null,
  detail: null,
  credential: "none",
};

const ALL_SETTLED: ConnectorAuth[] = [
  ...MICROSOFT_SETTLED,
  GITHUB_SETTLED,
  JIRA_SETTLED,
  HACKERNEWS_ROW,
];

const ALL_UNSETTLED: ConnectorAuth[] = [
  ...MICROSOFT_NEEDS_SIGN_IN,
  GITHUB_NOT_CONFIGURED,
  JIRA_NOT_CONFIGURED,
  HACKERNEWS_ROW,
];

// -- Shared "is this screen rendering its steps" check -----------------------

/** Asserts the GitHub screen is UNSETTLED: its paste form is up, and nothing
 * claiming a connection is. Shared by every place that needs this exact
 * shape, so "loading and the error both fail open identically" (9 vs 10) is a
 * fact the test enforces rather than two copies that happen to agree today. */
function assertGithubUnsettledShape() {
  expect(screen.getByText("Personal access token")).toBeTruthy();
  expect(screen.queryByText(/signed in as/i)).toBeNull();
}

describe("ConnectWizard", () => {
  it.each([false, true])(
    "keeps progress and navigation above every screen's content (inline=%s)",
    async (inline) => {
      status.mockResolvedValue(ALL_SETTLED);
      renderWithClient(<ConnectWizard inline={inline} onClose={vi.fn()} />, [
        [keys.authStatus, ALL_SETTLED],
      ]);
      await screen.findByText("Manage keys");

      for (let index = 0; index < 5; index++) {
        const navigation = screen.getByRole("navigation", { name: "Onboarding" });
        const progress = screen.getByRole("img", { name: `Screen ${index + 1} of 5` });
        const advance = screen.queryByRole("button", { name: index === 4 ? "Done" : "Next" });
        expect(navigation.contains(progress)).toBe(true);
        expect(
          navigation.compareDocumentPosition(screen.getByRole("heading", { level: 3 })) &
            Node.DOCUMENT_POSITION_FOLLOWING,
        ).toBeTruthy();
        if (inline && index === 4) {
          expect(advance).toBeNull();
        } else {
          expect(navigation.contains(advance)).toBe(true);
        }
        if (index < 4) clickNext();
      }

      fireEvent.click(screen.getByRole("button", { name: "Back" }));
      expect(screenTitle()).toBe("Jira");
      expect(screenNumber()).toBe(4);
    },
  );

  // 1. GitHub SETTLED hides the form and names the account.
  it("1: a settled GitHub screen hides the paste form and names the account", async () => {
    renderSettled([GITHUB_SETTLED]);
    clickNext(); // Microsoft -> GitHub
    expect(screenTitle()).toBe("GitHub");

    // Named in the SUMMARY specifically, not merely somewhere on the screen:
    // `ConnectionStatus` renders the same login in its row below the fold, so
    // a bare `/itomek/` matches twice and proves nothing about where it landed.
    expect(screen.getByText(/signed in as itomek/i)).toBeTruthy();
    expect(screen.queryByText("Personal access token")).toBeNull();
  });

  // 2. The connect action expands in place, on Microsoft.
  it("2: clicking the settled screen's action expands it in place", async () => {
    renderSettled(MICROSOFT_SETTLED);
    expect(screenTitle()).toBe("Microsoft");
    expect(screen.queryByText(/signed in as/i)).not.toBeNull();

    fireEvent.click(await screen.findByText("Sign in again"));

    await screen.findByText("Copy this one-time code");
    expect(graphStart).toHaveBeenCalledWith(true);
    // The pane did not move or remount -- same screen, summary gone.
    expect(screenTitle()).toBe("Microsoft");
    expect(screen.queryByText(/signed in as/i)).toBeNull();
  });

  // 3. Not connected shows steps immediately (GitHub), paired with its
  //    SETTLED twin at identical timing.
  it("3: an unconfigured GitHub screen shows its steps with zero interaction, unlike its settled twin", () => {
    const unsettled = renderSettled([GITHUB_NOT_CONFIGURED]);
    clickNext();
    expect(screenTitle()).toBe("GitHub");
    // Zero interaction beyond paging to the right screen -- no click, no await.
    expect(screen.getByText("Personal access token")).toBeTruthy();
    unsettled.unmount();

    // The SETTLED twin, same screen, same timing -- both halves render over a
    // warm cache, so the only thing that differs between them is the rows.
    // Without the twin at matching timing, "always render the steps" would
    // score full marks on the first half.
    renderSettled([GITHUB_SETTLED]);
    clickNext();
    expect(screen.queryByText("Personal access token")).toBeNull();
  });

  // 4. Microsoft when not connected opens its steps on startup.
  it("4: an unsettled Microsoft screen opens its steps on first render, unprompted", async () => {
    renderSettled(MICROSOFT_NEEDS_SIGN_IN);

    await screen.findByText("Copy this one-time code");
    expect(graphStart).toHaveBeenCalledWith(true);
  });

  // 5. The four screens past the gateway, and Teams is a derived status row,
  // not a screen of its own.
  it("5: there are exactly four screens in order, and Teams renders as a status row on Microsoft in both states", async () => {
    const first = renderSettled(ALL_SETTLED);
    const titles: string[] = [];
    for (let i = 0; i < 4; i++) {
      titles.push(screenTitle());
      if (i < 3) clickNext();
    }
    expect(titles).toEqual(["Microsoft", "GitHub", "Jira", "Hacker News"]);
    first.unmount();

    // Teams has no screen of its own -- it must still surface, as a status
    // row under Microsoft, whether that screen is settled or not.
    const settled = renderSettled(MICROSOFT_SETTLED);
    await screen.findByText("Teams");
    settled.unmount();

    renderSettled(MICROSOFT_NEEDS_SIGN_IN);
    await screen.findByText("Teams");
  });

  // 6. `account === "anonymous"` keeps GitHub UNSETTLED.
  it("6: an anonymous GitHub account is not a connected account", async () => {
    const anon = renderSettled([GITHUB_ANONYMOUS]);
    clickNext();
    expect(screen.getByText("Personal access token")).toBeTruthy();
    expect(
      screen.getByText(/any fine-grained PAT raises this to 5000\/hour/),
    ).toBeTruthy();
    anon.unmount();

    // The positive twin: a real account and no remedy collapses the screen.
    // Same row, same timing -- `remedy` is the only field that differs, which
    // is what makes this a test of the remedy clause rather than of `state`.
    renderSettled([GITHUB_ANONYMOUS_POSITIVE_TWIN]);
    clickNext();
    expect(screen.getByText(/signed in as itomek/i)).toBeTruthy();
    expect(screen.queryByText("Personal access token")).toBeNull();
  });

  // 7. Footer is identical in both states.
  it("7: Back/Skip/advance-label presence is identical whether every screen is settled or none is", () => {
    // `n` starts at 2 and `back` is true from the first row: screen 1 (the
    // gateway) is skipped by `renderSettled`'s default `initialStep`, so the
    // first screen this test ever sees already has a "Back" to the gateway.
    const table: Array<{ n: number; title: string; back: boolean; skip: boolean; advance: string }> = [
      { n: 2, title: "Microsoft", back: true, skip: true, advance: "Next" },
      { n: 3, title: "GitHub", back: true, skip: true, advance: "Next" },
      { n: 4, title: "Jira", back: true, skip: true, advance: "Next" },
      { n: 5, title: "Hacker News", back: true, skip: false, advance: "Done" },
    ];

    function walk() {
      for (const entry of table) {
        expect(screenNumber()).toBe(entry.n);
        expect(screenTitle()).toBe(entry.title);
        expect(screen.queryByText("Back") !== null).toBe(entry.back);
        expect(screen.queryByText("Skip") !== null).toBe(entry.skip);
        expect(screen.getByText(entry.advance)).toBeTruthy();
        if (entry.n < 5) clickNext();
      }
    }

    const settled = renderSettled(ALL_SETTLED);
    walk();
    settled.unmount();

    renderSettled(ALL_UNSETTLED);
    walk();
  });

  // 8. No mount-time POST while SETTLED.
  it("8: a settled Microsoft screen never calls graphStart until its action is clicked, then calls it forced exactly once", async () => {
    // Warm, and that is the whole point: the screen must be SETTLED on its
    // FIRST paint for "no mount-time POST" to mean anything. A cold render is
    // UNSETTLED on paint one, mounts `GraphStep`, and fires the forced start
    // before the rows arrive -- which is correct behaviour for a status nobody
    // has yet received, and is not what this test is about.
    renderSettled(MICROSOFT_SETTLED);
    expect(screen.getByText(/signed in as/i)).toBeTruthy();
    expect(graphStart).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText("Sign in again"));
    await waitFor(() => expect(graphStart).toHaveBeenCalledTimes(1));
    expect(graphStart).toHaveBeenCalledWith(true);
  });

  // 9. Loading renders the steps, not a placeholder.
  it("9: while auth status is loading, the GitHub screen renders its steps and the footer shows a skeleton", () => {
    status.mockReturnValue(new Promise(() => {})); // never resolves
    renderWizard();
    clickNext();
    expect(screenTitle()).toBe("GitHub");

    assertGithubUnsettledShape();
    expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy();
  });

  // 10. Query error fails open, and is the SAME state as 9.
  //
  // **Do not simplify the synchronisation below.** Both obvious forms of it
  // are false-greens, and each was introduced by the fix for the previous one:
  // `mockRejectedValue` + `waitFor(status called)` passes while the query is
  // still pending, and `waitFor(skeleton present)` is satisfied on its first
  // poll by the very state it is trying to leave. The wait must be on the
  // skeleton's **absence**, because that is the only signal here that the
  // query has actually left pending -- `ConnectionStatus` renders null for an
  // empty row set whether the cause is loading or an error, so nothing else
  // on this screen distinguishes the two.
  //
  // Neither defect was found by reading the test. The second was caught by
  // contradiction: the old wait asserted the skeleton was present at the same
  // point the current one proves it absent, and both passed, so they cannot
  // have been describing the same moment.
  it("10: when auth status errors, the GitHub screen fails open to the same shape as loading", async () => {
    // The rejection is driven by hand, rather than `mockRejectedValue`, so the
    // test can prove the query has actually SETTLED to its error state before
    // asserting anything. Asserting right after a bare `mockRejectedValue` +
    // `waitFor(status toHaveBeenCalled)` is a race: `status()` is called
    // synchronously on mount, before the rejection's microtask has run, so
    // that assertion can pass while the query is still merely *pending* --
    // which is test 9's state, not this one's, and would make this test
    // falsely agree with 9 for the wrong reason.
    let reject!: (error: unknown) => void;
    const pending = new Promise<never>((_, r) => {
      reject = r;
    });
    status.mockReturnValue(pending);
    renderWizard();
    clickNext();
    expect(screenTitle()).toBe("GitHub");

    // The pending state is observable, and that is what makes it a usable
    // synchronisation point: `isLoading` puts the footer's skeleton up, and an
    // errored query takes it back down. So the wait is for the skeleton to
    // **go**, never to appear.
    //
    // Waiting for it to appear is the same race in a second costume -- it is
    // already there, satisfied on the first poll by precisely the state this
    // test is trying to leave, and the assertions below would then run against
    // test 9's state and agree with it for the wrong reason.
    expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy();
    reject(new Error("network down"));
    await pending.catch(() => {});
    await waitFor(() =>
      expect(screen.queryByRole("status", { name: "Loading" })).toBeNull(),
    );

    assertGithubUnsettledShape();
  });

  // 11. A screen with no credential is never SETTLED.
  //
  // **This asserts the outcome, and cannot isolate the clause.** Two
  // mechanisms independently prevent the summary here -- the predicate's
  // `credential !== "none"` and the absence of a re-connect label on this step
  // -- so removing either one alone leaves this test green. Measured by
  // mutation, not assumed. The outcome is what the user has, and it is what is
  // pinned; the overlap is recorded at the render site in `ConnectWizard.tsx`
  // so neither half is mistaken for dead code and deleted.
  it("11: Hacker News, which has no credential, never shows a connected summary", () => {
    renderSettled([HACKERNEWS_ROW]);
    clickNext();
    clickNext();
    clickNext();
    expect(screenTitle()).toBe("Hacker News");

    expect(screen.getByText(/Nothing to do here/)).toBeTruthy();
    expect(screen.queryByText(/signed in as/i)).toBeNull();
    expect(screen.queryByText("Sign in again")).toBeNull();
    expect(screen.queryByText("Replace the token")).toBeNull();
  });

  // 12. A dead Graph credential never renders "Signed in".
  it("12: an expired Microsoft credential opens the sign-in steps, not a connected message", async () => {
    renderSettled(MICROSOFT_EXPIRED);

    await screen.findByText("Copy this one-time code");
    expect(graphStart).toHaveBeenCalledWith(true);
    expect(screen.queryByText(/Signed in/i)).toBeNull();
  });

  // 13. An empty row set is never SETTLED.
  it("13: an empty status list never satisfies the settled predicate, on any screen", async () => {
    status.mockResolvedValue([]);
    renderWizard();

    // Microsoft: `[].every(...)` is vacuously true, which is the trap -- the
    // predicate must also require at least one row for the credential.
    await screen.findByText("Copy this one-time code");

    clickNext();
    expect(screenTitle()).toBe("GitHub");
    expect(screen.getByText("Personal access token")).toBeTruthy();
    expect(screen.queryByText(/signed in as/i)).toBeNull();
  });

  // 14. A successful save does not flicker.
  it("14: the paste receipt is not replaced by a summary when the status refetch lands settled", async () => {
    githubSave.mockResolvedValue({
      length: 93,
      sha256_12: "abc123def456",
      account: "itomek",
      detail: null,
      credential: "github",
      stored: true,
      url: null,
    });
    renderSettled([GITHUB_NOT_CONFIGURED]);
    clickNext();
    expect(screen.getByText("Personal access token")).toBeTruthy();

    // The server now reports connected, as it genuinely would once the save
    // lands -- set BEFORE the click, because the save's `onConnected`
    // invalidates `auth-status` immediately and the refetch it starts must see
    // the new rows rather than race the mock being swapped afterwards.
    //
    // A DIFFERENT account from the one the save's own response carries, and
    // that is load-bearing: `PasteStep`'s receipt reads "Saved 93 characters,
    // connected as itomek", so waiting on /itomek/ would match the receipt
    // itself and prove nothing about any refetch having landed. This login
    // appears only in `ConnectionStatus`, which renders from the refetched
    // rows -- so seeing it is proof those rows reached the render.
    status.mockResolvedValue([{ ...GITHUB_SETTLED, account: "octo-refetched" }]);

    fireEvent.change(screen.getByPlaceholderText("github_pat_…"), {
      target: { value: "github_pat_abcdef" },
    });
    fireEvent.click(screen.getByText("Connect"));

    await screen.findByText(/Saved 93 characters/);
    await waitFor(() => expect(screen.getByText(/octo-refetched/)).toBeTruthy());

    // Settled rows have arrived and are on screen, and the receipt is STILL
    // the body. Without the latch the summary replaces it here, seconds after
    // it painted and with no action of the user's.
    expect(screen.getByText(/Saved 93 characters/)).toBeTruthy();
    expect(screen.queryByText(/signed in as/i)).toBeNull();
  });

  // 15. The two re-connect labels are never on screen together.
  //
  // The panel's C1 in a new guise. `GraphStep` has a re-connect button of its
  // own behind `flow.already || upn`, and the summary has one; a user handed
  // both at once is the "clicked re-connect, got another re-connect button"
  // defect wearing different clothes. They are structurally exclusive -- the
  // summary renders only in the branch where `step.body(...)` is not called,
  // so `GraphStep` is unmounted whenever it is up -- but "structurally" is a
  // claim, and this executes it.
  //
  // The reachable route to `GraphStep`'s panel is `upn`, i.e. a *successful*
  // poll, which is the one case where "Signed in as X" is a true statement.
  // `flow.already` cannot be the route, because the wizard always forces.
  // `interval: 0` so the poll's own `setTimeout` lands without fake timers.
  it("15: the summary's action and GraphStep's own never appear together", async () => {
    graphStart.mockResolvedValue({ ...FLOW, interval: 0 });
    graphFinish.mockResolvedValue({ upn: "you@example.com", scopes: 3 });
    renderSettled(MICROSOFT_NEEDS_SIGN_IN);
    // Swapped BEFORE the poll completes, because the poll's success is what
    // invalidates `auth-status` -- setting it afterwards would let the refetch
    // resolve with the rows it already had and land settled rows never. The
    // address differs from the one the poll itself reports, so waiting on it
    // cannot be satisfied by `GraphStep`'s own "Signed in as ..." panel.
    status.mockResolvedValue(
      MICROSOFT_SETTLED.map((row) =>
        row.account ? { ...row, account: "refetched@example.com" } : row,
      ),
    );

    await screen.findByText("Copy this one-time code");
    expect(screen.queryByText("Sign in again")).toBeNull();

    // The poll completes: GraphStep swaps to its own signed-in panel, and
    // calls `onConnected`, which latches this screen open.
    const ownAction = await screen.findByText("Sign in with a different account");
    expect(ownAction).toBeTruthy();
    expect(screen.queryByText("Sign in again")).toBeNull();

    // And the rows arriving SETTLED afterwards must not add the second one --
    // the latch is what holds this, exactly as it does for the paste receipt.
    await waitFor(() => expect(screen.getAllByText(/refetched@example\.com/).length).toBe(2));
    expect(screen.queryByText("Sign in again")).toBeNull();
    expect(screen.getByText("Sign in with a different account")).toBeTruthy();
  });

  // 16. The gateway screen is screen 1 of 5, ahead of Microsoft, and
  // `initialStep` opens exactly where asked.
  it("16: the gateway screen is screen 1 of 5, and Microsoft is screen 2", async () => {
    renderSettled([], 0);
    expect(screenTitle()).toBe("LLM gateway");
    expect(screen.getByText(/Screen 1 of 5/)).toBeTruthy();
    // Settles the per-provider query before paging on, or the click lands
    // mid-loading-skeleton.
    await screen.findByText("Manage keys");

    clickNext();
    expect(screenTitle()).toBe("Microsoft");
    expect(screen.getByText(/Screen 2 of 5/)).toBeTruthy();
  });

  it("16b: initialStep opens the wizard on the screen it names", () => {
    renderSettled([], 2);
    expect(screenTitle()).toBe("GitHub");
  });

  // 17. A gateway screen with health `ok` collapses to the summary, same as
  // every other settled screen.
  it("17: a gateway screen with health ok collapses to the summary", async () => {
    renderSettled([], 0);
    expect(screenTitle()).toBe("LLM gateway");
    expect(await screen.findByText("Manage keys")).toBeTruthy();
    // Nothing from the per-provider form leaks through the collapsed summary.
    expect(screen.queryByText("Paste a key")).toBeNull();
  });
});

// -- No sync on close; a deliberate first sync instead (#168) -----------------
//
// Closing the wizard used to start a sync whenever something had been
// connected, and the inline Settings variant did the same on unmount. That ran
// a full pass over whatever was connected at that moment -- on a fresh install,
// a half-configured account set -- and spent model tokens nobody asked for.
// The wizard now never syncs by itself; while the server says the first sync
// has not been started, its last screen offers **Start first sync** instead.

/** `/status` as the server answers it, with only the field these tests read
 * varying. */
function serviceStatus(firstSyncStarted: boolean) {
  return { first_sync_started: firstSyncStarted } as unknown as ServiceStatus;
}

async function connectGithub() {
  githubSave.mockResolvedValue({
    length: 93, sha256_12: "abc123def456", account: "itomek",
    detail: null, credential: "github", stored: true, url: null,
  });
  fireEvent.change(screen.getByPlaceholderText("github_pat_…"), {
    target: { value: "github_pat_abcdef" },
  });
  fireEvent.click(screen.getByText("Connect"));
  await screen.findByText(/Saved 93 characters/);
}

describe("closing the wizard", () => {
  it("does not start a sync, even when something was connected", async () => {
    const onClose = vi.fn();
    status.mockResolvedValue([GITHUB_NOT_CONFIGURED]);
    renderWithClient(<ConnectWizard initialStep={1} onClose={onClose} />, [
      [keys.authStatus, [GITHUB_NOT_CONFIGURED]],
    ]);
    clickNext();
    await connectGithub();

    fireEvent.click(screen.getByLabelText("Close"));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(triggerSync).not.toHaveBeenCalled();
  });

  it("does not start one from Done on the last screen either", async () => {
    const onClose = vi.fn();
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard initialStep={4} onClose={onClose} />, [
      [keys.authStatus, ALL_SETTLED],
      [keys.status, serviceStatus(false)],
    ]);

    fireEvent.click(screen.getByText("Done"));

    expect(onClose).toHaveBeenCalled();
    expect(triggerSync).not.toHaveBeenCalled();
  });
});

describe("Start first sync, on the last screen", () => {
  it("is offered on a fresh install, and starts a sync and closes", async () => {
    const onClose = vi.fn();
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard initialStep={4} onClose={onClose} />, [
      [keys.authStatus, ALL_SETTLED],
      [keys.status, serviceStatus(false)],
    ]);

    fireEvent.click(screen.getByText("Start first sync"));

    expect(triggerSync).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalled();
  });

  it("is not offered once the first sync has started", () => {
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard initialStep={4} onClose={vi.fn()} />, [
      [keys.authStatus, ALL_SETTLED],
      [keys.status, serviceStatus(true)],
    ]);
    expect(screen.queryByText("Start first sync")).toBeNull();
    expect(screen.getByText("Done")).toBeTruthy();
  });

  it("is not offered before the last screen", () => {
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard initialStep={1} onClose={vi.fn()} />, [
      [keys.authStatus, ALL_SETTLED],
      [keys.status, serviceStatus(false)],
    ]);
    expect(screen.queryByText("Start first sync")).toBeNull();
  });

  it("is not offered while /status has not answered", () => {
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard initialStep={4} onClose={vi.fn()} />, [
      [keys.authStatus, ALL_SETTLED],
    ]);
    expect(screen.queryByText("Start first sync")).toBeNull();
  });
});

describe("inline, as a Settings section", () => {
  it("has no close, Skip or Done -- only Back and Next", () => {
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard inline initialStep={4} />, [[keys.authStatus, ALL_SETTLED]]);

    expect(screen.queryByLabelText("Close")).toBeNull();
    expect(screen.queryByText("Skip")).toBeNull();
    expect(screen.queryByText("Done")).toBeNull();
    expect(screen.getByText("Back")).toBeTruthy();
  });

  it("does not sync on leaving the section, even when something was connected", async () => {
    status.mockResolvedValue([GITHUB_NOT_CONFIGURED]);
    const { unmount } = renderWithClient(<ConnectWizard inline initialStep={2} />, [
      [keys.authStatus, [GITHUB_NOT_CONFIGURED]],
    ]);
    await connectGithub();

    unmount();
    expect(triggerSync).not.toHaveBeenCalled();
  });

  it("offers Start first sync on its last screen while it is pending", () => {
    status.mockResolvedValue(ALL_SETTLED);
    renderWithClient(<ConnectWizard inline initialStep={4} />, [
      [keys.authStatus, ALL_SETTLED],
      [keys.status, serviceStatus(false)],
    ]);
    fireEvent.click(screen.getByText("Start first sync"));
    expect(triggerSync).toHaveBeenCalledTimes(1);
  });
});
