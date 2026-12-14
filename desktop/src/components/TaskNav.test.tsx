// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { TaskNav } from "./TaskNav";
import { api } from "../lib/api";
import { listProjects } from "../lib/projects";
import { setDemoMode } from "../hooks/useDemoMode";
import type { TaskRow } from "../lib/types";

// `renderWithClient` sets no `staleTime`, so a seeded query still refetches on
// mount -- and an unmocked `api` would reach real `fetch` against a backend
// that is not running. `models` and `usage` are stubbed for the same reason:
// `ModelPanel` and `UsageBar` mount their own 60s queries whenever the pane is
// expanded AND demo mode is off. They reject by default because most of this
// file is about the rail's structure; the demo tests override with real rows,
// since "Jobs renders" cannot be asserted against a `ModelPanel` that returns
// null on error.
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, tasks: vi.fn(), models: vi.fn(), usage: vi.fn() },
  };
});
// `TaskGroups` groups by project, so it mounts `useProjects` too.
vi.mock("../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/projects")>();
  return { ...actual, listProjects: vi.fn() };
});

function task(key: string, title: string): TaskRow {
  return {
    task_key: key,
    priority: 50,
    status: "open",
    // The row's intent band reads this; undefined would be a TypeError.
    intent: "reply",
    title,
    context: null,
    detail: "",
    rank_rationale: "",
  } as unknown as TaskRow;
}

const TASKS = [
  task("k-1", "Reply to Dana about the Q4 budget"),
  task("k-2", "Review the scheduler retry PR"),
];

beforeEach(() => {
  // Call history AND implementation: `not.toHaveBeenCalled()` below is only
  // meaningful against a counter the previous test cannot have advanced.
  vi.clearAllMocks();
  vi.mocked(api.tasks).mockResolvedValue(TASKS);
  vi.mocked(listProjects).mockResolvedValue({ projects: [] } as never);
  vi.mocked(api.models).mockRejectedValue(new Error("not under test"));
  vi.mocked(api.usage).mockRejectedValue(new Error("not under test"));
});

// Demo mode is backed by `localStorage`, which survives a render teardown.
afterEach(() => {
  setDemoMode(false);
});

function renderNav(overrides: Partial<Parameters<typeof TaskNav>[0]> = {}) {
  return renderWithClient(
    <TaskNav
      activeTaskKey={null}
      onOpenTask={() => {}}
      helpOpen={false}
      onOpenHelp={() => {}}
      settingsOpen={false}
      onOpenSettings={() => {}}
      approvalsOpen={false}
      onToggleApprovals={() => {}}
      pendingApprovals={0}
      activityOpen={false}
      onOpenActivity={() => {}}
      collapsed={false}
      onToggleCollapsed={() => {}}
      {...overrides}
    />,
    [],
  );
}

const row = (name: string) => screen.findByRole("button", { name: new RegExp(name) });

describe("TaskNav: the collapsible rail", () => {
  it("names the toggle for the state it moves to, and points aria-controls at the body", () => {
    const expanded = renderNav({ collapsed: false });
    const collapseBtn = expanded.getByRole("button", { name: /(expand|collapse) tasks/i });
    // `aria-label` is what wins for the accessible name, so it is what a
    // screen reader actually reads.
    expect(collapseBtn.getAttribute("aria-expanded")).toBe("true");
    expect(collapseBtn.getAttribute("aria-label")).toBe("Collapse tasks");
    expanded.unmount();

    const collapsed = renderNav({ collapsed: true });
    const expandBtn = collapsed.getByRole("button", { name: /(expand|collapse) tasks/i });
    expect(expandBtn.getAttribute("aria-expanded")).toBe("false");
    expect(expandBtn.getAttribute("aria-label")).toBe("Expand tasks");
    expect(expandBtn.getAttribute("aria-controls")).toBe("chats-pane-body");
    expect(document.getElementById("chats-pane-body")).not.toBeNull();
  });

  it("hides the body without unmounting it, so scroll and search survive", async () => {
    renderNav({ collapsed: true });

    const body = document.getElementById("chats-pane-body")!;
    expect(body.hasAttribute("hidden")).toBe(true);
    expect(body.className).toContain("hidden");
    // Still mounted (the input is in the DOM), but out of the a11y tree.
    expect(body.querySelector("input[type=search]")).not.toBeNull();
    expect(screen.queryByRole("searchbox", { name: "Search tasks" })).toBeNull();
  });

  it("keeps Approvals (named, counted), Sync History and Settings outside the hidden body", () => {
    renderNav({ collapsed: true, pendingApprovals: 3 });

    const body = document.getElementById("chats-pane-body")!;
    const approvals = screen.getByRole("button", { name: "Approvals" });
    expect(approvals.textContent).toContain("3");
    // Approvals is the calendar gate's only user-facing door: moving the
    // footer inside the hidden body would make it disappear when collapsed.
    for (const name of ["Approvals", "Sync History", "Settings", "Help"]) {
      expect(body.contains(screen.getByRole("button", { name }))).toBe(false);
    }
  });

  it("leaves Jobs and the token bar to the right pane", async () => {
    renderNav();
    expect(await row("Reply to Dana")).toBeTruthy();
    expect(screen.queryByText("Jobs")).toBeNull();
    expect(vi.mocked(api.models)).not.toHaveBeenCalled();
    expect(vi.mocked(api.usage)).not.toHaveBeenCalled();
  });
});
describe("TaskNav: the open task list", () => {
  it("opens a task's chat on click, and marks the active row", async () => {
    const onOpenTask = vi.fn();
    renderNav({ onOpenTask, activeTaskKey: "k-2" });

    (await row("Reply to Dana")).click();
    expect(onOpenTask).toHaveBeenCalledWith(
      "k-1",
      expect.objectContaining({ task_key: "k-1" }),
    );

    expect((await row("scheduler retry")).getAttribute("aria-current")).toBe("page");
    expect((await row("Reply to Dana")).getAttribute("aria-current")).toBeNull();
  });

  it("filters fuzzily as you type, and Escape or Clear restores the list", async () => {
    renderNav();
    await row("scheduler retry");
    const input = screen.getByRole("searchbox", { name: "Search tasks" });

    // Out-of-order, partial words: a substring match would find nothing.
    fireEvent.change(input, { target: { value: "dana budg" } });
    expect(screen.getByRole("button", { name: /Reply to Dana/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /scheduler retry/ })).toBeNull();

    fireEvent.keyDown(input, { key: "Escape" });
    expect((input as HTMLInputElement).value).toBe("");
    expect(screen.getByRole("button", { name: /scheduler retry/ })).toBeTruthy();

    fireEvent.change(input, { target: { value: "dana budg" } });
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect((input as HTMLInputElement).value).toBe("");
    expect(screen.getByRole("button", { name: /scheduler retry/ })).toBeTruthy();
    // The X goes away with the text it clears.
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("shows a loading skeleton while the list is in flight", () => {
    vi.mocked(api.tasks).mockReturnValue(new Promise(() => {}));
    renderNav();

    // Scoped to the list: the footer's model/usage blocks have skeletons too.
    const body = document.getElementById("chats-pane-body")!;
    expect(within(body).getByRole("status", { name: "Loading" })).toBeTruthy();
  });

  it("shows the real error, not a blank or loading list, when the fetch rejects", async () => {
    vi.mocked(api.tasks).mockRejectedValue(new Error("could not load tasks"));
    renderNav();

    expect(await screen.findByText("could not load tasks")).toBeTruthy();
    expect(within(document.getElementById("chats-pane-body")!).queryByRole("status", { name: "Loading" })).toBeNull();
  });

  it("says Nothing open rather than drawing a blank pane when empty", async () => {
    vi.mocked(api.tasks).mockResolvedValue([]);
    renderNav();

    expect(await screen.findByText("Nothing open")).toBeTruthy();
    await waitFor(() => expect(within(document.getElementById("chats-pane-body")!).queryByRole("status", { name: "Loading" })).toBeNull());
  });

  it("shows each collapsed row's source age without opening task details", async () => {
    const dated = {
      ...task("k-dated", "Older request"),
      first_seen_at: new Date(Date.now() - 6 * 86_400_000).toISOString(),
    } as TaskRow;
    const unknown = { ...task("k-unknown", "Undated request"), first_seen_at: null } as TaskRow;
    vi.mocked(api.tasks).mockResolvedValue([dated, unknown]);

    renderNav();

    expect((await row("Older request")).textContent).toContain("First seen 6 days ago");
    expect((await row("Undated request")).textContent).toContain("Age unknown");
  });

  it("uses a distinct task query for a selected maximum age and restores All time", async () => {
    const old = { ...task("k-old", "Older request"), first_seen_at: "2026-12-01T12:00:00Z" } as TaskRow;
    const recent = { ...task("k-recent", "Recent request"), first_seen_at: "2026-12-12T12:00:00Z" } as TaskRow;
    vi.mocked(api.tasks).mockImplementation(async (_status, maxAgeDays) =>
      maxAgeDays === 5 ? [recent] : [old, recent],
    );

    renderNav();
    await row("Older request");
    expect(screen.getByText("Showing all time")).toBeTruthy();

    const age = screen.getByRole("spinbutton", { name: "Maximum task age in days" });
    fireEvent.change(age, { target: { value: "5" } });
    await waitFor(() => expect(vi.mocked(api.tasks)).toHaveBeenCalledWith("open", 5));
    await row("Recent request");
    await waitFor(() => expect(screen.queryByRole("button", { name: /Older request/ })).toBeNull());
    expect(screen.getByText("Showing 5 days or newer")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "All time" }));
    expect((age as HTMLInputElement).value).toBe("");
    expect(await row("Older request")).toBeTruthy();
    expect(screen.getByText("Showing all time")).toBeTruthy();
  });

  it("keeps an invalid age out of the request", async () => {
    renderNav();
    await row("Reply to Dana");
    const age = screen.getByRole<HTMLInputElement>("spinbutton", {
      name: "Maximum task age in days",
    });

    fireEvent.change(age, { target: { value: "0" } });

    expect(age.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText("Enter a positive whole number of days. Showing all time.")).toBeTruthy();
    expect(vi.mocked(api.tasks)).toHaveBeenCalledWith("open");
  });
});
