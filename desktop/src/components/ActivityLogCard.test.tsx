// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { ActivityLogCard } from "./ActivityLogCard";
import { ApiError, api } from "../lib/api";
import type { ActivityEntry } from "../lib/types";

// The real stub generates entries relative to `Date.now()`, which is right for
// the running app and useless for an assertion. Mocking the module is the seam:
// the card still goes through `useActivityLog` -> `api.activityLog` exactly as
// it does in production, but the data is fixed.
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, activityLog: vi.fn() } };
});

const activityLog = vi.mocked(api.activityLog);

const NOW = Date.now();
const HOUR_MS = 60 * 60 * 1000;

/** 25 entries spanning 48 hours, two hours apart -- the stub's own shape, so
 * exactly 12 fall inside the 24-hour window and the limit of 10 bites. */
function fixture(): ActivityEntry[] {
  return Array.from({ length: 25 }, (_, i) => ({
    at: new Date(NOW - i * 2 * HOUR_MS).toISOString(),
    task: "outlook_mail",
    detail: `entry ${i}`,
  }));
}

function rows() {
  return screen.getAllByRole("listitem");
}

// Braced, and it matters: `mockReset()` returns the mock for chaining, and
// vitest treats a FUNCTION returned from a hook as that hook's teardown. The
// concise arrow form therefore hands vitest the mock itself to call after every
// test -- which invokes the rejecting implementation with nothing attached to
// it, and the unhandled rejection is reported as a failure of the test that
// configured it.
beforeEach(() => {
  activityLog.mockReset();
});

describe("ActivityLogCard", () => {
  it("shows at most ten rows, most recent first, and never a raw timestamp", async () => {
    activityLog.mockResolvedValue(fixture());
    const { container } = renderWithClient(<ActivityLogCard />);

    await waitFor(() => expect(rows()).toHaveLength(10));
    expect(rows()[0].textContent).toContain("entry 0");
    expect(rows()[9].textContent).toContain("entry 9");

    // No ISO date anywhere. Matching the date portion rather than a bare "T":
    // `detail` is English prose and one capital T in "Teams" would fail that.
    expect(container.textContent).not.toMatch(/\d{4}-\d{2}-\d{2}T/);
    expect(container.textContent).not.toContain("Z");
  });

  it("renders a row as '<local time> <detail>', separated by real whitespace", async () => {
    activityLog.mockResolvedValue(fixture());
    renderWithClient(<ActivityLogCard />);

    await waitFor(() => expect(rows()).toHaveLength(10));
    // U+202F normalised, so this pins the format and not the host's ICU build.
    // The literal "7:00 AM" is asserted against `formatTime` in
    // `lib/activity.test.ts`, where the input can be fixed.
    //
    // The literal space before `\S` is the point of the assertion, not padding:
    // the separator is a text node and the flex `gap` cannot stand in for it,
    // so dropping it leaves "7:00 AMentry 0" and this fails.
    expect(rows()[0].textContent!.replace(/ /g, " ")).toMatch(
      /^\d{1,2}:\d{2}\s[AP]M \S.*/,
    );
  });

  it("says so when there is nothing, with no list", async () => {
    activityLog.mockResolvedValue([]);
    renderWithClient(<ActivityLogCard />);

    expect(
      await screen.findByText("No activity in the last 24 hours."),
    ).toBeTruthy();
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("says so when every entry is outside the window, with no list", async () => {
    // A 24h window over 48h-old data is the empty state too -- and it is the
    // one an always-stale backend would actually produce.
    activityLog.mockResolvedValue(
      fixture().filter((e) => new Date(e.at).getTime() < NOW - 25 * HOUR_MS),
    );
    renderWithClient(<ActivityLogCard />);

    expect(
      await screen.findByText("No activity in the last 24 hours."),
    ).toBeTruthy();
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);
  });

  it("shows the error and nothing else when the call fails", async () => {
    // `mockImplementation` rather than `mockRejectedValue`: the latter builds
    // the rejected promise when the mock is configured, which is before
    // react-query has anything attached to it, and the rejection is reported as
    // unhandled before the test body ever renders.
    activityLog.mockImplementation(() =>
      Promise.reject(
        new ApiError(503, "The activity log is unavailable right now."),
      ),
    );
    renderWithClient(<ActivityLogCard />);

    // ErrorBanner carries no `role="alert"` and no accessible name, so it is
    // reachable by text only.
    expect(
      await screen.findByText("The activity log is unavailable right now."),
    ).toBeTruthy();
    // The criterion is explicit: no partial or stale list beside the error.
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);
  });

  it("shows the app's loading treatment while the call is in flight", async () => {
    let resolve!: (entries: ActivityEntry[]) => void;
    activityLog.mockReturnValue(
      new Promise<ActivityEntry[]>((r) => {
        resolve = r;
      }),
    );
    renderWithClient(<ActivityLogCard />);

    expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy();

    resolve(fixture());
    await waitFor(() => expect(rows()).toHaveLength(10));
  });

  // A security assertion as much as acceptance criterion 8. `detail` carries
  // mail subjects and Jira summaries once `/logs` is real -- text an outsider
  // chooses -- and this is what fails if someone later renders it through
  // `ui/Markdown.tsx`, whose link handler calls `openUrl` and would turn a
  // crafted subject into a link opening an arbitrary URL in the system browser.
  it("contains nothing clickable or focusable", async () => {
    activityLog.mockResolvedValue(fixture());
    const { container } = renderWithClient(<ActivityLogCard />);

    await waitFor(() => expect(rows()).toHaveLength(10));
    // The liveness guard, in the same test: an empty container would otherwise
    // pass the read-only assertion vacuously.
    expect(container.querySelectorAll("li").length).toBeGreaterThan(0);
    expect(
      container.querySelectorAll("button, a, input, select, textarea"),
    ).toHaveLength(0);
    expect(container.querySelectorAll("[tabindex]")).toHaveLength(0);
  });

  it("renders markup in a detail as literal characters", async () => {
    // The comment above says what must not happen; this is what would catch
    // it. A mail subject is chosen by whoever sent the mail.
    const hostile = '[click](https://evil.example) <img src=x onerror="x"> **bold**';
    activityLog.mockResolvedValue([
      { at: new Date(NOW).toISOString(), task: "outlook_mail", detail: hostile },
    ]);
    const { container } = renderWithClient(<ActivityLogCard />);

    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(rows()[0].textContent).toContain(hostile);
    expect(container.querySelectorAll("a, img, strong")).toHaveLength(0);
  });
});
