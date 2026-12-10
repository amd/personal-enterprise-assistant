// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { RightDock } from "./RightDock";
import { setDemoMode } from "../hooks/useDemoMode";
import { api } from "../lib/api";
import { listProjects } from "../lib/projects";
import type { TaskRow } from "../lib/types";

/**
 * The real `AgendaPanel` is not rendered: its own suite skips near local
 * midnight, and inheriting that flake here would hide this file's coverage.
 * `ApprovalsView` is mocked too -- it fires its own queries and is not what
 * this file is about.
 */
vi.mock("./AgendaPanel", () => ({
  AgendaPanel: () => <div data-testid="agenda" />,
}));
vi.mock("./views/ApprovalsView", () => ({
  ApprovalsView: () => <div data-testid="approvals" />,
}));
// Spied, so "no task list" is asserted as "never even fetched one".
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, tasks: vi.fn(), models: vi.fn(), usage: vi.fn() },
  };
});
// The demo list groups by project, so it mounts `useProjects` too.
vi.mock("../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/projects")>();
  return { ...actual, listProjects: vi.fn() };
});

const TASKS = [
  {
    task_key: "k-1",
    priority: 82,
    status: "open",
    intent: "reply",
    title: "Reply to Dana about the Q4 budget",
    context: { source: "outlook_mail", title: "Q4 budget", snippet: "", author: "Dana Whit" },
    detail: "",
    rank_rationale: "",
  },
  {
    task_key: "k-2",
    priority: 40,
    status: "open",
    intent: "review",
    title: "Review the scheduler retry PR",
    context: null,
    detail: "",
    rank_rationale: "",
  },
] as unknown as TaskRow[];

/** Enough of `GET /models` for `ModelPanel` to render its "Jobs" heading. */
const MODELS = {
  cloud_provider: "amdoai",
  assignments: [
    { tag: "chat", target: "amdoai.gpt-6-sol", model: "gpt-6-sol", placement: "cloud", last_used: null },
  ],
  available: [{ model: "amdoai.gpt-6-sol", placement: "cloud", downloaded: true, recipe: "cloud" }],
};

/** `UsageBar` formats `since`/`until` in `timezone`; a missing one renders
 * "Invalid Date" rather than failing, which would pass for the wrong reason. */
const USAGE = {
  days: 7,
  timezone: "UTC",
  since: "2026-10-05T00:00:00Z",
  until: "2026-10-12T00:00:00Z",
  cloud: { calls: 0, input_tokens: 0, output_tokens: 0, cached_input_tokens: 0 },
  local: { calls: 0, input_tokens: 0, output_tokens: 0, cached_input_tokens: 0 },
  by_tag: [],
  by_day: [],
  by_model: [],
  runs: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.tasks).mockResolvedValue(TASKS);
  vi.mocked(api.models).mockResolvedValue(MODELS as never);
  vi.mocked(api.usage).mockResolvedValue(USAGE as never);
  vi.mocked(listProjects).mockResolvedValue({ projects: [] } as never);
});

type Props = Parameters<typeof RightDock>[0];

function renderDock(overrides: Partial<Props> = {}) {
  return renderWithClient(
    <RightDock
      panel={null}
      onClose={() => {}}
      onProposalMade={() => {}}
      onMoveEvent={() => {}}

      {...overrides}
    />,
    [],
  );
}

afterEach(() => {
  setDemoMode(false);
});

describe("RightDock: demo off is the calendar alone", () => {
  it("renders the agenda at 320px and never fetches tasks", () => {
    const { container } = renderDock();

    const agenda = screen.getByTestId("agenda");
    expect(agenda.closest(".hidden")).toBeNull();
    expect(screen.queryByTestId("approvals")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Task List" })).toBeNull();
    expect(vi.mocked(api.tasks)).not.toHaveBeenCalled();
    // Source-level: jsdom applies no stylesheet.
    expect(container.querySelector("aside")!.className).toMatch(/\bw-\[320px\]/);
  });
});

describe("RightDock: Jobs and tokens under the calendar", () => {
  it("shows Jobs and the token bar below the agenda with demo off", async () => {
    renderDock();
    const jobs = await screen.findByText("Jobs");
    expect(await screen.findByText("Tokens")).toBeTruthy();
    // Below the calendar, not above it.
    expect(
      screen.getByTestId("agenda").compareDocumentPosition(jobs) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it.each([
    ["demo mode, where the hero panel shows them", { demo: true, panel: null }],
    ["an approvals borrow", { demo: false, panel: { kind: "approvals" } as const }],
  ])("unmounts both during %s, so neither polls", (_label, { demo, panel }) => {
    setDemoMode(demo);
    renderDock({ panel });
    expect(screen.queryByText("Jobs")).toBeNull();
    expect(vi.mocked(api.models)).not.toHaveBeenCalled();
    expect(vi.mocked(api.usage)).not.toHaveBeenCalled();
  });
});
describe("RightDock: demo on adds the task list above the calendar", () => {
  beforeEach(() => setDemoMode(true));

  it("lists every open task, highest priority first, in the old row format, at 480px", async () => {
    const { container } = renderDock();

    expect(screen.getByRole("heading", { name: "Task List" })).toBeTruthy();
    const list = screen.getByRole("region", { name: "Task list" });
    const rows = await within(list).findAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      expect.stringContaining("Reply to Dana about the Q4 budget"),
      expect.stringContaining("Review the scheduler retry PR"),
    ]);
    // What it asks, where it came from, who sent it, which thread.
    expect(within(rows[0]).getByText("Reply")).toBeTruthy();
    expect(within(rows[0]).getByText("outlook_mail")).toBeTruthy();
    expect(within(rows[0]).getByText("Dana Whit")).toBeTruthy();
    expect(within(rows[0]).getByText("Q4 budget")).toBeTruthy();
    // A display only: no projects to pick, nothing to click.
    expect(within(list).queryByRole("tab")).toBeNull();
    expect(within(list).queryByRole("button")).toBeNull();
    // The agenda is still there, as the bottom third.
    expect(screen.getByTestId("agenda").parentElement!.className).toMatch(/\bbasis-1\/3\b/);
    expect(container.querySelector("aside")!.className).toMatch(/\bw-\[480px\]/);
  });

  it("yields the whole pane to approvals: no list beside the consent surface", () => {
    renderDock({ panel: { kind: "approvals" } });

    expect(screen.getByTestId("approvals")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Task List" })).toBeNull();
  });
});

describe("RightDock: approvals borrow the pane", () => {
  it("hides the agenda without unmounting it, and shows Approvals under a Close header", () => {
    const onClose = vi.fn();
    renderDock({ panel: { kind: "approvals" }, onClose });

    expect(screen.getByTestId("approvals")).toBeTruthy();
    expect(screen.getByText("Approvals")).toBeTruthy();
    // Hidden, not unmounted: the agenda's scroll position (a timeline anchored
    // on the current minute) is expensive to lose. And the approval preview is
    // the consent surface, so it must not share the pane with it.
    expect(screen.getByTestId("agenda").closest(".hidden")).not.toBeNull();

    screen.getByRole("button", { name: "Close" }).click();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("draws no Close header at rest", () => {
    renderDock();
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  });
});
