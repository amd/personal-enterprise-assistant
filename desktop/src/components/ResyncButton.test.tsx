// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { screen, fireEvent, act } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { ResyncButton, CEILING_MS } from "./ResyncButton";
import { useSyncState } from "./SyncListener";
import { STATUS_REFETCH_MS } from "../hooks/useApi";
import { setProfileApplying } from "../hooks/useProfileApply";
import { api } from "../lib/api";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, triggerSync: vi.fn() },
  };
});

// `useSyncState` reads a context fed by the SSE stream, which this file has no
// business standing up.
vi.mock("./SyncListener", () => ({ useSyncState: vi.fn() }));

const syncState = vi.mocked(useSyncState);
const triggerSync = vi.mocked(api.triggerSync);

// An exact name, not the alternation this used to be: the label is a
// constant now, and a pattern that still admits "Syncing..." would let the
// state leak back into it unnoticed.
function resyncButton() {
  return screen.getByRole("button", { name: "Sync" });
}

/** The tooltip, which is on the wrapper rather than the button -- a disabled
 * control fires no pointer events, so the button could not carry it. */
function hint() {
  return resyncButton().closest("[title]")?.getAttribute("title");
}

// Braced: vitest treats a function returned from a hook as that hook's
// teardown.
beforeEach(() => {
  vi.useFakeTimers();
  syncState.mockReturnValue({ running: false, skipped: false, lastOutcome: "", live: null });
});
afterEach(() => {
  vi.useRealTimers();
  // Module-level by design (`hooks/useProfileApply.ts`), so it outlives a
  // render and would leak a disabled button into the next test.
  setProfileApplying(false);
});

describe("ResyncButton", () => {
  it("shows no activity card on hover", () => {
    renderWithClient(<ResyncButton />);

    fireEvent.mouseEnter(resyncButton());
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens the lookback menu on click", () => {
    renderWithClient(<ResyncButton />);

    fireEvent.click(resyncButton());

    expect(screen.getByRole("button", { name: "Last hour" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Last 8 hours" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Last 24 hours" })).toBeTruthy();
  });

  it("still starts a sync for the window picked", async () => {
    renderWithClient(<ResyncButton />);

    fireEvent.click(resyncButton());
    fireEvent.click(screen.getByRole("button", { name: "Last 8 hours" }));
    // `mutate` dispatches through react-query's microtask batch, so the call
    // has not happened yet when the click handler returns. Flushing
    // microtasks is enough -- no timer is involved, which is why this works
    // under the fake timers this file installs.
    await act(async () => {});

    expect(triggerSync).toHaveBeenCalledWith(8);
    // The menu closes itself on pick, as it did before.
    expect(screen.queryByRole("button", { name: "Last 8 hours" })).toBeNull();
  });

  // The pre-lock window: a click has fired the POST but neither the polled
  // `sync_running` nor an SSE `sync.started` has arrived yet. Without a local
  // "requested" flag the button renders idle for however long that round
  // trip takes, and a second click doubles the run. `api.triggerSync` never
  // resolving models that whole window rather than guessing its length.
  it("shows busy immediately after a click, before the server confirms", async () => {
    triggerSync.mockReturnValue(new Promise(() => {}));
    renderWithClient(<ResyncButton />);

    fireEvent.click(resyncButton());
    fireEvent.click(screen.getByRole("button", { name: "Last 8 hours" }));
    await act(async () => {});

    const button = resyncButton() as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(hint()).toBe("Synchronizing");
  });

  // The optimistic flag must not outlive a request that never started a run.
  // Without this the button would sit disabled forever after a network
  // failure, with no event ever arriving to clear it.
  it("clears the optimistic flag when the request itself fails", async () => {
    triggerSync.mockReturnValue(Promise.reject(new Error("network down")));
    renderWithClient(<ResyncButton />);

    fireEvent.click(resyncButton());
    fireEvent.click(screen.getByRole("button", { name: "Last 8 hours" }));
    // The rejection has to actually land before asserting the recovery, but
    // no timer is advanced -- advancing fake time here would not distinguish
    // this path from the ceiling timing out instead, which is the failure
    // mode this test exists to rule out.
    await act(async () => {});

    const button = resyncButton() as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    expect(hint()).toBe("Ready to sync");
  });

  it("explains when no source is eligible and immediately lets the user retry", async () => {
    triggerSync.mockRejectedValue(
      new Error("No connected sync sources. Open Settings > Onboarding to configure or reconnect a source, then sync again."),
    );
    renderWithClient(<ResyncButton />);

    fireEvent.click(resyncButton());
    fireEvent.click(screen.getByRole("button", { name: "Last 8 hours" }));
    await act(async () => {});

    expect((resyncButton() as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByRole("alert").textContent).toContain("Settings > Onboarding");

    fireEvent.click(resyncButton());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Last 8 hours" })).toBeTruthy();
  });

  // Regression pin for the two states driven straight off `useSyncState()`,
  // unchanged by the optimistic flag added alongside it.
  it("still reflects a polled run and a polled skip the same as before", () => {
    syncState.mockReturnValue({ running: true, skipped: true, lastOutcome: "", live: null });
    const { unmount } = renderWithClient(<ResyncButton />);
    expect((resyncButton() as HTMLButtonElement).disabled).toBe(true);
    expect(hint()).toBe("Already synchronizing");
    unmount();

    syncState.mockReturnValue({ running: false, skipped: false, lastOutcome: "", live: null });
    renderWithClient(<ResyncButton />);
    expect((resyncButton() as HTMLButtonElement).disabled).toBe(false);
    expect(hint()).toBe("Ready to sync");
  });

  // The bug this file's newest state exists for: switching routing profile in
  // the demo hero leaves the Sync button live, so a run can start against a
  // routing table that is only half moved.
  it("disables itself while a routing profile is being applied", () => {
    renderWithClient(<ResyncButton />);
    expect((resyncButton() as HTMLButtonElement).disabled).toBe(false);

    act(() => setProfileApplying(true));

    const button = resyncButton() as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    // Not "Synchronizing" -- nothing is syncing, and saying so would send
    // someone looking for a run that does not exist.
    expect(hint()).toBe("Switching profile");
  });

  it("re-enables itself when the apply finishes", () => {
    renderWithClient(<ResyncButton />);

    act(() => setProfileApplying(true));
    act(() => setProfileApplying(false));

    expect((resyncButton() as HTMLButtonElement).disabled).toBe(false);
    expect(hint()).toBe("Ready to sync");
  });

  // The label is the one thing that must hold still. Every state above
  // asserts the tooltip instead, and this pins the reason that is possible:
  // the word never changes, so the header beside it never re-flows.
  it("keeps the label and the icon constant across every state", () => {
    const { unmount } = renderWithClient(<ResyncButton />);
    const icon = () => resyncButton().querySelector("svg");
    expect(resyncButton().textContent).toBe("Sync");
    // The idle icon sits still; only a real sync spins it.
    expect(icon()?.getAttribute("class") ?? "").not.toContain("animate-spin");
    const size = icon()?.getAttribute("width");

    act(() => setProfileApplying(true));

    // A profile apply disables without spinning -- it has its own spinner on
    // the segment the user clicked.
    expect(resyncButton().textContent).toBe("Sync");
    expect(icon()?.getAttribute("class") ?? "").not.toContain("animate-spin");
    expect(icon()?.getAttribute("width")).toBe(size);
    act(() => setProfileApplying(false));
    // `useSyncState` is a module mock, so a running sync needs a fresh mount
    // rather than a re-render -- and the old one must go first, or there are
    // two Sync buttons in the document.
    unmount();

    syncState.mockReturnValue({ running: true, skipped: false, lastOutcome: "", live: null });
    renderWithClient(<ResyncButton />);

    expect(resyncButton().textContent).toBe("Sync");
    expect(icon()?.getAttribute("class") ?? "").toContain("animate-spin");
    expect(icon()?.getAttribute("width")).toBe(size);
  });

  // Not a guard against a typo -- against the ceiling being shortened (or the
  // poll interval lengthened) so far that the optimistic window stops
  // covering the pre-lock gap it exists for. Importing the real constants
  // means a future edit to either one re-runs this comparison rather than a
  // pair of literals nobody updates together.

  // Disabling the trigger is not enough on its own: the lookback menu is a
  // separate popover, and an apply that starts while it is open would leave
  // its entries clickable behind a dead button.
  it("closes an open lookback menu when an apply starts", () => {
    renderWithClient(<ResyncButton />);
    fireEvent.click(resyncButton());
    expect(screen.getByRole("button", { name: "Last 8 hours" })).toBeTruthy();

    act(() => setProfileApplying(true));

    expect(screen.queryByRole("button", { name: "Last 8 hours" })).toBeNull();
  });

  it("sizes the optimistic ceiling above the status poll interval", () => {
    expect(CEILING_MS).toBeGreaterThan(STATUS_REFETCH_MS);
  });
});
