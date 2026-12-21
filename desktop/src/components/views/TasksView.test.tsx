// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { renderWithClient } from "../../test/renderWithClient";
import { TaskDetails, TaskGroups } from "./TasksView";
import { api } from "../../lib/api";
import { openUrl } from "@tauri-apps/plugin-opener";
import { formatFull } from "../../lib/time";
import {
  groupTasksByProject,
  letModelDecideProject,
  listProjects,
  moveTaskToProject,
  type ProjectRow,
  type ProjectsResponse,
} from "../../lib/projects";
import type { TaskDetail, TaskRow } from "../../lib/types";
import { WIDE_NAV_QUERY } from "../../hooks/useMediaQuery";
import { SearchQueryContext } from "../ui/Highlight";

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

// Stubbing at the api layer rather than at the hooks keeps the components'
// own query wiring in the test.
vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return { ...actual, api: { ...actual.api, task: vi.fn(), createTaskNote: vi.fn(), deleteTaskNote: vi.fn(), updateTaskNote: vi.fn(), setTaskStatus: vi.fn() } };
});

// The projects client, stubbed the same way: the grouping and the picker
// keep their own query wiring, only the transport is replaced.
vi.mock("../../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/projects")>();
  return {
    ...actual,
    listProjects: vi.fn(),
    moveTaskToProject: vi.fn(),
    letModelDecideProject: vi.fn(),
  };
});

const taskDetail = vi.mocked(api.task);
const setStatus = vi.mocked(api.setTaskStatus);
const projectsList = vi.mocked(listProjects);
const moveTask = vi.mocked(moveTaskToProject);
const unlockTask = vi.mocked(letModelDecideProject);

const TASK: TaskRow = {
  task_key: "k1",
  intent: "review",
  title: "Review Dana's PR #412",
  detail: "A review was requested from you.",
  priority: 82,
  status: "open",
  rank_rationale: "",
  context: null,
} as unknown as TaskRow;

const REVIEW = {
  repo: "amd/tools",
  number: 412,
  url: "https://github.com/amd/tools/pull/412",
  review_md: "## Blocking\n\nNo jitter in the retry loop — `backoff.py:44`.",
  model: "amdoai.gpt-6-sol",
  files: 6,
  files_omitted: 0,
  additions: 69,
  deletions: 12,
  created_at: "2026-10-05T12:00:00Z",
  updated_at: "2026-10-05T12:00:00Z",
};

function detail(
  review: TaskDetail["review"],
  evidence: TaskDetail["evidence"] = [],
  notes: TaskDetail["notes"] = [],
): TaskDetail {
  return {
    task: TASK,
    evidence,
    history: [],
    signals: {},
    chain: null,
    review,
    notes,
  } as unknown as TaskDetail;
}

function project(key: string, name: string, extra: Partial<ProjectRow> = {}): ProjectRow {
  return {
    project_key: key,
    name,
    handle: key === "administrative" ? "8HR3" : key === "lemonade" ? "7Q2M" : "K9P6",
    code: key.slice(0, 1).toUpperCase(),
    instructions: "",
    is_default: false,
    position: 0,
    open_task_count: 0,
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    ...extra,
  };
}

const PROJECTS: ProjectsResponse = {
  projects: [
    project("administrative", "Administrative", {
      is_default: true,
      instructions: "Timesheets, expense reports, mandatory training.",
    }),
    project("lemonade", "Lemonade"),
    project("rocm", "ROCm"),
  ],
  other_open_task_count: 1,
};

function inProject(
  key: string,
  title: string,
  priority: number,
  projectKey: string | null,
  extra: Record<string, unknown> = {},
): TaskRow {
  return {
    ...TASK,
    task_key: key,
    title,
    priority,
    project_key: projectKey,
    project_locked: false,
    ...extra,
  } as unknown as TaskRow;
}

/** The project chips, in display order. */
function projectTabs(): string[] {
  return screen
    .queryAllByRole("tab")
    .map((t) => t.querySelector("span.truncate")?.textContent ?? "");
}

/** The row button for a task, found by its title. */
function rowOf(title: string): HTMLElement {
  return screen.getByText(title).closest("button") as HTMLElement;
}

/** jsdom has no `matchMedia`, which reads as the narrow layout. */
function setWideWindow(wide: boolean): void {
  window.matchMedia = ((query: string) => ({
    matches: wide && query === WIDE_NAV_QUERY,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia;
}

afterEach(() => {
  (window as { matchMedia?: unknown }).matchMedia = undefined;
});

beforeEach(() => {
  vi.clearAllMocks();
  taskDetail.mockResolvedValue(detail(null));
  // The chosen project is remembered in storage; no test may inherit one.
  window.localStorage.clear();
  projectsList.mockResolvedValue(PROJECTS);
});

describe("finding a reviewed task in the list", () => {
  const REVIEWED = { ...TASK, task_key: "k2", has_review: 1 } as TaskRow;
  const PLAIN = {
    ...TASK,
    task_key: "k3",
    title: "Reply to Jeremy",
    intent: "reply",
    priority: 99,
  } as TaskRow;

  it("orders actionable categories by their highest priority", () => {
    renderWithClient(<TaskGroups tasks={[PLAIN, REVIEWED]} />);
    // Each band heading ends in its count.
    const headings = screen.getAllByRole("heading").map((h) => h.textContent ?? "");
    expect(headings[0]).toBe("Decision or reply1");
    expect(headings[1]).toBe("Review1");
  });

  it("places genuine waiting or blocked work after actionable categories", () => {
    const waiting = { ...REVIEWED, rank_penalty: 25, priority: 99 } as TaskRow;
    renderWithClient(<TaskGroups tasks={[waiting, { ...PLAIN, priority: 10 }]} />);
    const headings = screen.getAllByRole("heading").map((heading) => heading.textContent);
    expect(headings).toEqual(["Decision or reply1", "Waiting or blocked1"]);
  });

  it("marks the row so you can tell before opening it", () => {
    renderWithClient(<TaskGroups tasks={[REVIEWED]} />);
    expect(screen.getByText("Reviewed")).toBeTruthy();
  });

  it("leaves rows with no review unmarked and unbanded", () => {
    renderWithClient(<TaskGroups tasks={[PLAIN]} />);
    expect(screen.queryByText("Reviewed")).toBeNull();
    expect(screen.queryByText("Code reviewed and waiting on you")).toBeNull();
  });
});

// The selected task panel owns the details.
describe("a row in the nav", () => {
  const WITH_CONTEXT = {
    ...TASK,
    task_key: "k-ctx",
    title: "Determine whether the retry budget covers the new gateway",
    context: {
      source: "TEAMS",
      title: "Chat with Marcus Adrian",
      author: "Marcus Adrian",
      url: "",
      snippet: "can you take a look before standup",
    },
  } as unknown as TaskRow;

  it("requests expansion on click and leaves collapsed rows unfetched", () => {
    const onOpen = vi.fn();
    renderWithClient(<TaskGroups tasks={[WITH_CONTEXT]} onOpen={onOpen} />);
    fireEvent.click(rowOf(WITH_CONTEXT.title));
    expect(onOpen).toHaveBeenCalledWith(
      "k-ctx",
      expect.objectContaining({ task_key: "k-ctx" }),
    );
    // Nothing unfolded: no detail text, no picker, no fetch of the detail.
    expect(screen.queryByText(TASK.detail as string)).toBeNull();
    expect(screen.queryByRole("button", { name: "Project" })).toBeNull();
    expect(taskDetail).not.toHaveBeenCalled();
  });

  it("expands only the active task under its row", () => {
    const other = { ...TASK, task_key: "k-other", title: "Other task" } as TaskRow;
    renderWithClient(<TaskGroups tasks={[WITH_CONTEXT, other]} activeTaskKey="k-other" />);
    const active = rowOf("Other task");
    expect(active.getAttribute("aria-expanded")).toBe("true");
    expect(rowOf(WITH_CONTEXT.title).getAttribute("aria-expanded")).toBe("false");
    const panel = screen.getByRole("region", { name: "Active task" });
    expect(active.nextElementSibling).toBe(panel);
    expect(active.getAttribute("aria-controls")).toBe(panel.id);
    expect(taskDetail).toHaveBeenCalledWith("k-other");
    expect(taskDetail).not.toHaveBeenCalledWith("k-ctx");
    expect(rowOf(WITH_CONTEXT.title).hasAttribute("aria-current")).toBe(false);
  });

  it("shows the thread but not the source, the author or any action", () => {
    renderWithClient(<TaskGroups tasks={[WITH_CONTEXT]} />);
    const row = rowOf(WITH_CONTEXT.title);
    expect(row.textContent).toContain("Chat with Marcus Adrian");
    expect(row.textContent).toContain("can you take a look before standup");
    // Source metadata is available after expansion.
    expect(screen.queryByText("TEAMS")).toBeNull();
    expect(screen.queryByText("Marcus Adrian")).toBeNull();
    expect(screen.queryByText("Done")).toBeNull();
    // One button per row, so no nested actions hiding inside it.
    expect(within(row).queryAllByRole("button")).toHaveLength(0);
  });
});

describe("counting rows rendered from a full open list (AC2)", () => {
  it("renders one row per open task", () => {
    const tasks = Array.from(
      { length: 10 },
      (_, i) => ({ ...TASK, task_key: `k-${i}`, title: `Task ${i}`, priority: i }) as TaskRow,
    );
    renderWithClient(<TaskGroups tasks={tasks} />);
    // The single group draws no projects: one band, ten rows.
    expect(screen.getAllByRole("listitem")).toHaveLength(10);
    expect(screen.queryByRole("tablist")).toBeNull();
  });
});

describe("searching the list", () => {
  // `detail` is searched too; blank it so only the titles decide.
  const TASKS = [
    inProject("l1", "Ship the Lemonade build", 50, "lemonade", { detail: "" }),
    // "lmr" is only scattered letters in this title: not a match.
    inProject("r1", "Look at ROCm memory regression", 90, "rocm", { detail: "" }),
    // A word-start hit in another project...
    inProject("a1", "File LMR expense", 10, "administrative", { detail: "" }),
    // ...ranks above a mid-word one of higher priority.
    inProject("a2", "Check the HelmRelease", 60, "administrative", { detail: "" }),
  ];

  it("shows a task ID badge when searching by its lowercase ID", () => {
    const tasks = [{ ...TASKS[0], handle: "R841" }, TASKS[1]];
    renderWithClient(<TaskGroups tasks={tasks} query="r841" />);
    expect(screen.getByText("R841")).toBeTruthy();
    expect(screen.getByText(TASKS[0].title)).toBeTruthy();
    expect(screen.queryByText(TASKS[1].title)).toBeNull();
  });

  it("searches across projects for the term as written, word starts first", async () => {
    renderWithClient(<TaskGroups tasks={TASKS} query="lmr" />);
    // Projects step aside: a search answers from every task at once.
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(screen.getByText("2 matching")).toBeTruthy();
    const titles = screen.getAllByRole("button").map((b) => b.textContent);
    expect(titles[0]).toContain("File LMR expense");
    expect(titles[1]).toContain("Check the HelmRelease");
    expect(screen.queryByText("Look at ROCm memory regression")).toBeNull();
    expect(screen.queryByText("Ship the Lemonade build")).toBeNull();
  });

  it("marks where each result matched, in its title and its thread", () => {
    const withThread = inProject("t1", "Reply to Dana", 50, null, {
      detail: "",
      context: { source: "TEAMS", title: "Budget thread", snippet: "", author: "", url: "" },
    });
    renderWithClient(
      <SearchQueryContext.Provider value="dana budget">
        <TaskGroups tasks={[withThread]} query="dana budget" />
      </SearchQueryContext.Provider>,
    );
    const marks = Array.from(document.querySelectorAll("mark")).map((m) => m.textContent);
    expect(marks).toEqual(["Dana", "Budget"]);
  });

  it("says so when nothing matches", () => {
    renderWithClient(<TaskGroups tasks={TASKS} query="zzzz" />);
    expect(screen.getByText("No open task matches.")).toBeTruthy();
  });

  // Review finding: typing a search remounts every row, and the active row
  // scrolled itself into view on mount -- yanking the results down to it on
  // the first keystroke. Only becoming active scrolls.
  it("does not scroll to the active row when a search remounts it, only when a row becomes active", () => {
    const scroll = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scroll;
    try {
      const view = renderWithClient(
        <TaskGroups tasks={TASKS} query="" activeTaskKey="r1" />,
      );
      const again = (ui: React.ReactElement) =>
        view.rerender(<QueryClientProvider client={view.client}>{ui}</QueryClientProvider>);
      again(<TaskGroups tasks={TASKS} query="l" activeTaskKey="r1" />);
      expect(scroll).not.toHaveBeenCalled();

      again(<TaskGroups tasks={TASKS} query="l" activeTaskKey="l1" />);
      expect(scroll).toHaveBeenCalledTimes(1);
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });
});

// -- Projects (#22) ----------------------------------------------------------

describe("grouping the list by project", () => {
  it("leads with the group holding the top task, then projects by their top task, then Administrative, then Unfiled", () => {
    const tasks = [
      inProject("a1", "Lemonade low", 40, "lemonade"),
      inProject("r1", "ROCm mid", 70, "rocm"),
      inProject("ad", "Timesheet", 90, "administrative"),
      inProject("o1", "Loose end", 99, null),
    ];
    const order = groupTasksByProject(tasks, PROJECTS.projects).map((g) => g.title);
    // Administrative holds the top *project* task, so it leads. Unfiled holds
    // the top task overall and still goes last: it is not a project.
    expect(order).toEqual(["Administrative", "ROCm", "Lemonade", "Unfiled"]);

    const userLeads = groupTasksByProject(
      [...tasks, inProject("a2", "Lemonade urgent", 95, "lemonade")],
      PROJECTS.projects,
    ).map((g) => g.title);
    expect(userLeads).toEqual(["Lemonade", "ROCm", "Administrative", "Unfiled"]);
  });
});

describe("the project column (wide window)", () => {
  beforeEach(() => setWideWindow(true));
  const MIXED = [
    inProject("o1", "Loose end", 99, null),
    inProject("a1", "Lemonade task", 80, "lemonade", { intent: "reply" }),
    inProject("ad", "Timesheet", 60, "administrative"),
  ];

  it("lists the projects with their counts, Unfiled last, and shows the first one's tasks", async () => {
    renderWithClient(<TaskGroups tasks={MIXED} />);
    await waitFor(() => expect(projectTabs()).toEqual(["Lemonade", "Administrative", "Unfiled"]));
    const lemonade = screen.getByRole("tab", { name: /Lemonade/ });
    expect(lemonade.getAttribute("aria-selected")).toBe("true");
    expect(lemonade.textContent).toContain("1");
    expect(lemonade.textContent).toContain("7Q2M");
    expect(screen.getByRole("tab", { name: /Unfiled/ }).querySelector('[aria-label^="Project ID"]')).toBeNull();

    const panel = screen.getByRole("tabpanel", { name: "Lemonade" });
    expect(within(panel).getByText("Lemonade task")).toBeTruthy();
    expect(screen.queryByText("Loose end")).toBeNull();
    expect(screen.queryByText("Timesheet")).toBeNull();
  });

  it("switches the tasks shown when another project is chosen", async () => {
    renderWithClient(<TaskGroups tasks={MIXED} />);
    fireEvent.click(await screen.findByRole("tab", { name: /Unfiled/ }));
    const panel = screen.getByRole("tabpanel", { name: "Unfiled" });
    expect(within(panel).getByText("Loose end")).toBeTruthy();
    expect(screen.queryByText("Lemonade task")).toBeNull();
  });

  it("keeps the intent bands inside the selected project", async () => {
    renderWithClient(<TaskGroups tasks={MIXED} />);
    const panel = await screen.findByRole("tabpanel", { name: "Lemonade" });
    expect(within(panel).getByText("Decision or reply")).toBeTruthy();
    expect(within(panel).queryByText("Review")).toBeNull();
  });

  it("remembers the chosen project across a remount", async () => {
    const first = renderWithClient(<TaskGroups tasks={MIXED} />);
    fireEvent.click(await screen.findByRole("tab", { name: /Administrative/ }));
    expect(window.localStorage.getItem("cos.projectGroupSelected")).toBe("administrative");
    first.unmount();

    renderWithClient(<TaskGroups tasks={MIXED} />);
    await screen.findByRole("tabpanel", { name: "Administrative" });
    expect(screen.getByText("Timesheet")).toBeTruthy();
  });

  it("falls back to the first project when the remembered one has no open tasks", async () => {
    window.localStorage.setItem("cos.projectGroupSelected", "rocm");
    renderWithClient(<TaskGroups tasks={MIXED} />);
    expect(await screen.findByRole("tabpanel", { name: "Lemonade" })).toBeTruthy();
  });

  it("moves between projects with the arrow keys", async () => {
    renderWithClient(<TaskGroups tasks={MIXED} />);
    const lemonade = await screen.findByRole("tab", { name: /Lemonade/ });
    fireEvent.keyDown(lemonade, { key: "ArrowDown" });
    expect(screen.getByRole("tabpanel", { name: "Administrative" })).toBeTruthy();
    fireEvent.keyDown(screen.getByRole("tab", { name: /Administrative/ }), { key: "End" });
    expect(screen.getByRole("tabpanel", { name: "Unfiled" })).toBeTruthy();
  });

  it("shows a single project ID without redundant tabs", async () => {
    renderWithClient(
      <TaskGroups
        tasks={[inProject("a1", "One", 80, "lemonade"), inProject("a2", "Two", 70, "lemonade")]}
      />,
    );
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(screen.getByText("Review")).toBeTruthy();
    expect(screen.getByText("One")).toBeTruthy();
    expect(await screen.findByText("7Q2M")).toBeTruthy();
  });

  it("does not list a project that has no open tasks", async () => {
    renderWithClient(<TaskGroups tasks={MIXED} />);
    await waitFor(() => expect(projectTabs()).toHaveLength(3));
    expect(screen.queryByRole("tab", { name: /ROCm/ })).toBeNull();
  });

  it("keeps the same task visible after chat moves it to another project", async () => {
    const view = renderWithClient(<TaskGroups tasks={MIXED} activeTaskKey="a1" />);
    await screen.findByRole("tabpanel", { name: "Lemonade" });
    const moved = MIXED.map(task => task.task_key === "a1" ? { ...task, project_key: "rocm" } : task);
    view.rerender(
      <QueryClientProvider client={view.client}>
        <TaskGroups tasks={moved} activeTaskKey="a1" />
      </QueryClientProvider>,
    );
    const panel = await screen.findByRole("tabpanel", { name: "ROCm" });
    expect(within(panel).getByRole("region", { name: "Active task" })).toBeTruthy();
  });

  it("follows the active task into its project when it changes from outside", async () => {
    // A fallback after Done, or a launch on a task elsewhere: the nav must
    // show the row whose chat is open, not leave it in a hidden project.
    const view = renderWithClient(<TaskGroups tasks={MIXED} activeTaskKey="a1" />);
    await screen.findByRole("tabpanel", { name: "Lemonade" });
    view.rerender(
      <QueryClientProvider client={view.client}>
        <TaskGroups tasks={MIXED} activeTaskKey="ad" />
      </QueryClientProvider>,
    );
    const panel = await screen.findByRole("tabpanel", { name: "Administrative" });
    expect(within(panel).getByText("Timesheet").closest("button")?.getAttribute("aria-current")).toBe(
      "page",
    );
  });
});

describe("the project tree (narrow window)", () => {
  const MIXED = [
    inProject("o1", "Loose end", 99, null),
    inProject("a1", "Lemonade task", 80, "lemonade", { intent: "reply" }),
    inProject("ad", "Timesheet", 60, "administrative"),
  ];
  // A disclosure, not a row: "Lemonade task" would match the name too.
  const project = (name: RegExp) =>
    screen
      .getAllByRole("button")
      .find((b) => b.hasAttribute("aria-expanded") && name.test(b.textContent ?? "")) as HTMLElement;

  it("lists every project as an open heading with its count, tasks beneath, and no tabs", async () => {
    renderWithClient(<TaskGroups tasks={MIXED} />);
    await waitFor(() => expect(screen.getByRole("region", { name: "Lemonade" })).toBeTruthy());
    expect(screen.queryByRole("tablist")).toBeNull();
    const headings = ["Lemonade", "Administrative", "Unfiled"].map((n) =>
      project(new RegExp(`^${n}`)),
    );
    headings.forEach((h) => expect(h.getAttribute("aria-expanded")).toBe("true"));
    expect(headings[0].textContent).toContain("7Q2M");
    expect(within(headings[0]).getByText("1")).toBeTruthy();
    for (const title of ["Loose end", "Lemonade task", "Timesheet"]) {
      expect(screen.getByText(title)).toBeTruthy();
    }
  });

  it("folds a project's tasks away on click, and remembers it across a remount", async () => {
    const first = renderWithClient(<TaskGroups tasks={MIXED} />);
    await screen.findByRole("region", { name: "Lemonade" });
    fireEvent.click(project(/^Lemonade/));
    expect(project(/^Lemonade/).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Lemonade task")).toBeNull();
    expect(screen.getByText("Timesheet")).toBeTruthy();
    first.unmount();

    renderWithClient(<TaskGroups tasks={MIXED} />);
    await screen.findByRole("region", { name: "Lemonade" });
    expect(screen.queryByText("Lemonade task")).toBeNull();
  });

  it("reopens a folded project when its task becomes active from outside", async () => {
    const view = renderWithClient(<TaskGroups tasks={MIXED} activeTaskKey="o1" />);
    await screen.findByRole("region", { name: "Administrative" });
    fireEvent.click(project(/^Administrative/));
    expect(screen.queryByText("Timesheet")).toBeNull();
    view.rerender(
      <QueryClientProvider client={view.client}>
        <TaskGroups tasks={MIXED} activeTaskKey="ad" />
      </QueryClientProvider>,
    );
    expect(rowOf("Timesheet").getAttribute("aria-current")).toBe("page");
  });
});

describe("folding an intent band", () => {
  const BANDED = [
    inProject("r1", "Reply to Kim", 90, null, { intent: "reply" }),
    inProject("f1", "Follow up on ORBIT", 50, null, { intent: "follow_up" }),
  ];
  const band = (name: RegExp) => screen.getByRole("button", { name });

  it("hides the band's rows behind its triangle and keeps the count, the other band untouched", () => {
    renderWithClient(<TaskGroups tasks={BANDED} />);
    const decide = band(/^Decision or reply/);
    expect(decide.getAttribute("aria-expanded")).toBe("true");

    fireEvent.click(decide);
    expect(decide.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Reply to Kim")).toBeNull();
    expect(decide.textContent).toContain("1");
    expect(screen.getByText("Follow up on ORBIT")).toBeTruthy();

    fireEvent.click(decide);
    expect(screen.getByText("Reply to Kim")).toBeTruthy();
  });

  it("is foldable in the wide layout too", async () => {
    setWideWindow(true);
    renderWithClient(
      <TaskGroups tasks={[...BANDED, inProject("l1", "Lemonade task", 80, "lemonade")]} />,
    );
    const panel = await screen.findByRole("tabpanel", { name: "Lemonade" });
    fireEvent.click(within(panel).getByRole("button", { name: /^Review/ }));
    expect(screen.queryByText("Lemonade task")).toBeNull();
  });

  it("reopens the band holding a task that becomes active from outside", () => {
    const view = renderWithClient(<TaskGroups tasks={BANDED} activeTaskKey="f1" />);
    fireEvent.click(band(/^Decision or reply/));
    view.rerender(
      <QueryClientProvider client={view.client}>
        <TaskGroups tasks={BANDED} activeTaskKey="r1" />
      </QueryClientProvider>,
    );
    expect(rowOf("Reply to Kim").getAttribute("aria-current")).toBe("page");
  });
});

// -- Selected task panel ------------------------------------

describe("the task's details", () => {
  it("shows the baseline, blocked deduction, AI adjustment and rationale on priority click", async () => {
    taskDetail.mockResolvedValue(detail(null));
    renderWithClient(<TaskDetails task={{ ...TASK, rank_baseline: 90, rank_penalty: 25,
      agent_priority: 70, priority: 70, rank_rationale: "Prepare before the release." }} />);
    expect(screen.queryByRole("region", { name: "Priority breakdown" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Priority 70 of 99" }));
    const breakdown = screen.getByRole("region", { name: "Priority breakdown" });
    expect(within(breakdown).getByText("Priority 70 of 99")).toBeTruthy();
    expect(within(breakdown).getByText(/Baseline 90/).textContent).toContain("25 blocked");
    expect(within(breakdown).getByText(/AI adjustment/).textContent).toContain("+5");
    expect(within(breakdown).getByText("Prepare before the release.")).toBeTruthy();
    await screen.findByText(TASK.detail);
  });

  it("shows the first source age and local timestamp under the active title", () => {
    const firstSeen = new Date(Date.now() - 6 * 86_400_000).toISOString();
    const task = { ...TASK, first_seen_at: firstSeen };
    renderWithClient(<TaskGroups tasks={[task]} activeTaskKey={task.task_key} />);
    const header = rowOf(task.title);
    const byline = within(header).getByText(/First seen 6 days ago/).closest("time")!;
    expect(byline.dateTime).toBe(firstSeen);
    expect(byline.textContent).toContain(formatFull(firstSeen));
  });

  it("keeps the task narrative and sources together, with metadata and actions in the information column", async () => {
    const task = {
      ...TASK,
      rank_rationale: "Release deadline is tomorrow.",
      context: { source: "teams", author: "Dana", title: "Release review", snippet: "", url: "" },
    };
    taskDetail.mockResolvedValue(detail(REVIEW, [{
      item_key: "review-mail", source: "outlook_mail", author: "Sam", title: "Release checklist",
      excerpt: "", occurs_at: null, role: "primary", url: "",
    }]));
    renderWithClient(<TaskGroups tasks={[task]} activeTaskKey={task.task_key} />);
    const card = within(screen.getByRole("region", { name: "Active task" }));
    expect(within(rowOf(task.title)).getByText("Age unknown")).toBeTruthy();
    const information = card.getByRole("complementary", { name: "Task information" });
    const sources = await card.findByRole("button", { name: "Sources (1)" });
    for (const content of [rowOf(task.title), card.getByText(task.detail), card.getByText("Blocking")]) {
      expect(information.contains(content)).toBe(false);
    }
    const priority = within(information).getByRole("button", { name: "Priority 82 of 99" });
    expect(priority.textContent).toBe("82");
    expect(screen.queryByText(task.rank_rationale)).toBeNull();
    fireEvent.focus(priority);
    const explanation = within(screen.getByRole("dialog", { name: "Priority" }));
    expect(explanation.getByText(task.rank_rationale)).toBeTruthy();
    expect(explanation.getByText("Priority 82 of 99")).toBeTruthy();
    fireEvent.keyDown(priority, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();

    const actions = card.getByRole("group", { name: "Task actions" });
    const tags = within(actions).getByRole("button", { name: "Tags" });
    expect(actions.contains(priority)).toBe(true);
    expect(actions.contains(sources)).toBe(true);
    fireEvent.click(tags);
    const table = screen.getByRole("table", { name: "Tags" });
    expect(within(table).getByRole("row", { name: "Intent Review" })).toBeTruthy();
    fireEvent.keyDown(tags, { key: "Escape" });
    fireEvent.click(within(actions).getByRole("button", { name: "Notes (0)" }));
    expect(screen.getByRole("dialog", { name: "Notes" }).textContent).toContain("No saved notes yet");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Notes" })).toBeNull();
    expect(sources.textContent).not.toContain("Sources");
    expect(within(information).getByRole("button", { name: "Project" })).toBeTruthy();
    const done = within(information).getByRole("button", { name: "Done" });
    expect(done.querySelector("svg")).toBeTruthy();
    expect(card.queryByRole("button", { name: "Snooze" })).toBeNull();
  });

  it("shows the detail text and the controls before the detail query resolves", () => {
    taskDetail.mockReturnValue(new Promise(() => {}));
    renderWithClient(<TaskDetails task={TASK} />);
    expect(screen.getByText(TASK.detail as string)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Project" })).toBeTruthy();
    expect(screen.getByText("Loading context...")).toBeTruthy();
  });

  it("creates a task comment and confirms shared deletion inside Notes", async () => {
    const shared = {
      id: 42, scope: "project" as const, topic: "context", content: "Shared context",
      source_ref: "", source_at: "2026-12-15T10:00:00Z", updated_at: "2026-12-15T10:00:00Z",
    };
    const comment = { ...shared, id: 43, scope: "task" as const, topic: "comment", content: "New comment" };
    taskDetail.mockResolvedValue(detail(null, [], [shared]));
    renderWithClient(<TaskDetails task={TASK} />);
    fireEvent.click(await screen.findByRole("button", { name: "Notes (1)" }));
    fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Note text" }), { target: { value: comment.content } });
    taskDetail.mockResolvedValue(detail(null, [], [comment, shared]));
    vi.mocked(api.createTaskNote).mockResolvedValue(comment);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText(comment.content);
    expect(api.createTaskNote).toHaveBeenCalledWith(TASK.task_key, comment.content);
    fireEvent.click(screen.getByRole("button", { name: "Delete project note" }));
    expect(screen.getByText(/all tasks in this project/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(api.deleteTaskNote).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete project note" }));
    taskDetail.mockResolvedValue(detail(null, [], [comment]));
    vi.mocked(api.deleteTaskNote).mockResolvedValue(undefined);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByText(shared.content)).toBeNull());
    expect(api.deleteTaskNote).toHaveBeenCalledWith(TASK.task_key, shared.id, shared.updated_at);
  });

  it("shows current task, project and personal notes with their source times", async () => {
    const notes = [
      {
        id: 1,
        scope: "task" as const,
        topic: "release date",
        content: "The review is due Thursday.",
        source_ref: "outlook_mail:message:synthetic-message-id",
        source_at: "2026-12-16T10:00:00Z",
        updated_at: "2026-12-16T10:00:00Z",
      },
      {
        id: 2,
        scope: "project" as const,
        topic: "convention",
        content: "Use the release checklist before requesting approval.",
        source_ref: "user (based on teams:message:synthetic-thread-id)",
        source_at: "2026-12-15T10:00:00Z",
        updated_at: "2026-12-15T10:00:00Z",
      },
      {
        id: 3,
        scope: "personal" as const,
        topic: "preference",
        content: "Keep task titles concise.",
        source_ref: "chat:synthetic-chat-id",
        source_at: "2026-12-14T10:00:00Z",
        updated_at: "2026-12-14T10:00:00Z",
      },
    ];
    const mail: TaskDetail["evidence"][number] = {
      item_key: notes[0].source_ref, source: "outlook_mail", url: "https://example.org/mail/42",
      author: "", title: "Review", excerpt: "", occurs_at: null, role: "primary",
    };
    taskDetail.mockResolvedValue(detail(null, [mail], notes));
    renderWithClient(<TaskDetails task={TASK} />);

    const button = await screen.findByRole("button", { name: "Notes (3)" });
    expect(screen.queryByText(notes[0].content)).toBeNull();
    fireEvent.click(button);
    const section = screen.getByRole("dialog", { name: "Notes" });
    expect(section.hasAttribute("aria-modal")).toBe(false);
    expect(button.getAttribute("aria-controls")).toBe(section.id);
    expect(section.textContent).toContain("The review is due Thursday.");
    expect(section.textContent).toContain("Use the release checklist before requesting approval.");
    expect(section.textContent).toContain("Keep task titles concise.");
    expect(section.innerHTML).not.toContain("synthetic-");
    expect(section.textContent).toContain("Teams");
    expect(section.textContent).toContain("Chat");
    expect(within(section).queryByRole("button", { name: "Teams" })).toBeNull();
    fireEvent.click(within(section).getByRole("button", { name: "Outlook" }));
    expect(openUrl).toHaveBeenCalledWith(mail.url);
    fireEvent.click(screen.getByText(notes[0].content));
    const input = within(section).getByRole("textbox", { name: "Note text" });
    fireEvent.change(input, { target: { value: " " } });
    expect(screen.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true);
    const saved = { ...notes[0], content: "The review is due Friday." };
    fireEvent.change(input, { target: { value: saved.content } });
    let rejectSave!: (error: Error) => void;
    vi.mocked(api.updateTaskNote)
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectSave = reject; }))
      .mockResolvedValue(saved);
    const save = screen.getByRole("button", { name: "Save" });
    save.focus();
    fireEvent.click(save);
    await screen.findByText("Saving…");
    expect(document.activeElement).toBe(save);
    expect(save.hasAttribute("disabled")).toBe(false);
    fireEvent.click(save);
    expect(api.updateTaskNote).toHaveBeenCalledTimes(1);
    rejectSave(new Error("This note changed."));
    await screen.findByText(/This note changed/);
    expect((input as HTMLTextAreaElement).value).toBe(saved.content);
    taskDetail.mockResolvedValue(detail(null, [], [saved, ...notes.slice(1)]));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: saved.content });
    expect(api.updateTaskNote).toHaveBeenCalledWith(TASK.task_key, {
      id: saved.id, content: saved.content, updated_at: notes[0].updated_at,
    });
  });

  it("highlights the nav's search in the task's detail and its sources", async () => {
    taskDetail.mockResolvedValue(
      detail(null, [
        { item_key: "e1", source: "outlook_mail", title: "Re: the review", author: "Dana W", url: "" },
      ] as unknown as TaskDetail["evidence"]),
    );
    renderWithClient(
      <SearchQueryContext.Provider value="review">
        <TaskDetails task={TASK} />
      </SearchQueryContext.Provider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Sources (1)" }));
    await screen.findByText("Dana W");
    const marks = Array.from(document.querySelectorAll("mark")).map((m) => m.textContent);
    // "A review was requested from you." and the source's title.
    expect(marks).toEqual(["review", "review"]);
  });

  it("marks the task done through the status route", async () => {
    taskDetail.mockResolvedValue(detail(null));
    setStatus.mockResolvedValue({ task: TASK });
    renderWithClient(<TaskDetails task={TASK} />);
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(setStatus).toHaveBeenCalledWith("k1", "done"));
  });

  it("lists evidence with no URL in the sources popover", async () => {
    taskDetail.mockResolvedValue(
      detail(null, [
        {
          item_key: "i1",
          source: "outlook_mail",
          title: "Re: PR #412",
          url: "",
          author: "Dana Scully",
        },
      ] as unknown as TaskDetail["evidence"]),
    );
    renderWithClient(<TaskDetails task={TASK} />);
    fireEvent.click(await screen.findByRole("button", { name: "Sources (1)" }));
    expect(await screen.findByText("Re: PR #412")).toBeTruthy();
    expect(screen.getByText("Dana Scully")).toBeTruthy();
    expect(taskDetail).toHaveBeenCalledWith("k1");
  });

  it("orders sources oldest first across roles, preserving ties and putting undated items last", async () => {
    const source = {
      source: "teams", author: "", url: "", excerpt: "", role: "primary" as const,
      occurs_at: "2026-12-14T16:28:00Z",
    };
    const evidence: TaskDetail["evidence"] = [
      { ...source, item_key: "1", title: "Reply" },
      { ...source, item_key: "2", title: "Undated", occurs_at: null },
      { ...source, item_key: "3", title: "Request", role: "supporting", occurs_at: "2026-12-14T14:30:00Z" },
      { ...source, item_key: "4", title: "Follow-up", occurs_at: "2026-12-14T11:28:00-05:00" },
    ];
    taskDetail.mockResolvedValue(detail(null, evidence));
    renderWithClient(<TaskDetails task={TASK} />);
    fireEvent.click(await screen.findByRole("button", { name: "Sources (4)" }));
    const rows = within(screen.getByRole("table", { name: "Sources" })).getAllByRole("row").slice(1);
    expect(rows.map(row => within(row).getAllByRole("cell")[0].textContent)).toEqual([
      "Request", "Reply", "Follow-up", "Undated",
    ]);
    expect(evidence[0].title).toBe("Reply");
  });

  it("opens all sources including repeated Teams links and dismisses them on Escape or task change", async () => {
    const message = {
      item_key: "message-1", source: "teams", title: "Launch chat", author: "Dana",
      url: "https://teams.microsoft.com/l/message/thread/1", excerpt: "", occurs_at: null,
      role: "supporting" as const,
    };
    const first = detail(null, [
      message,
      { ...message, item_key: "message-2", author: "Sam" },
      { ...message, item_key: "mail-1", source: "outlook_mail", title: "Launch mail", url: "" },
    ]);
    const next = { ...TASK, task_key: "k2" };
    const second = { ...detail(null, [message]), task: next };
    taskDetail.mockImplementation(async (key) => key === next.task_key ? second : first);
    const view = renderWithClient(<TaskDetails task={TASK} />, [
      [["task", TASK.task_key], first], [["task", next.task_key], second],
    ]);
    const toggle = screen.getByRole("button", { name: "Sources (3)" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Launch chat" })).toBeNull();
    expect(screen.queryByText("Launch mail")).toBeNull();

    fireEvent.click(toggle);
    const popup = screen.getByRole("dialog", { name: "Sources" });
    expect(toggle.getAttribute("aria-controls")).toBe(popup.id);
    const sources = within(within(popup).getByRole("table"));
    expect(sources.getAllByRole("columnheader").map((column) => column.textContent)).toEqual(["Item", "Source details"]);
    const messages = sources.getAllByRole("button", { name: "Launch chat" });
    expect(messages).toHaveLength(2);
    expect(sources.getAllByRole("row")).toHaveLength(4);
    const firstRow = within(sources.getByRole("row", { name: /Launch chat.*Dana/i }));
    const [item, metadata] = firstRow.getAllByRole("cell");
    expect(within(item).getByRole("button", { name: "Launch chat" })).toBeTruthy();
    expect(within(metadata).getByText("teams")).toBeTruthy();
    expect(within(metadata).getByText("Dana")).toBeTruthy();
    expect(sources.getByRole("row", { name: /Launch chat.*Sam|Sam.*Launch chat/i })).toBeTruthy();
    expect(sources.getByText("Launch mail")).toBeTruthy();
    fireEvent.keyDown(toggle, { key: "Tab" });
    expect(document.activeElement).toBe(messages[0]);
    fireEvent.keyDown(messages[0], { key: "Escape" });
    expect(document.activeElement).toBe(toggle);
    expect(screen.queryByRole("button", { name: "Launch chat" })).toBeNull();
    fireEvent.click(toggle);
    view.rerender(
      <QueryClientProvider client={view.client}>
        <TaskDetails task={next} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("button", { name: "Sources (1)" })).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Launch chat" })).toBeNull();
  });
});

describe("the code review in a task's details", () => {
  it("renders the review as markdown, not as literal syntax", async () => {
    taskDetail.mockResolvedValue(detail(REVIEW));
    renderWithClient(<TaskDetails task={TASK} />);

    // The heading is an element, which is the whole point of rendering through
    // `Markdown` -- a literal "## Blocking" would pass a naive text assertion
    // while looking broken.
    const heading = await screen.findByText("Blocking");
    expect(heading.tagName).toBe("H2");
    expect(screen.getByText(/No jitter in the retry loop/)).toBeTruthy();
    expect(screen.queryByText(/## Blocking/)).toBeNull();
  });

  it("names the pull request and what it read", async () => {
    taskDetail.mockResolvedValue(detail(REVIEW));
    renderWithClient(<TaskDetails task={TASK} />);
    expect(await screen.findByText("amd/tools#412")).toBeTruthy();
    expect(screen.getByText(/6 files/)).toBeTruthy();
  });

  it("says so when the diff was too large to read whole", async () => {
    // The failure this counter exists to prevent: a review of a third of a
    // change, presented as a review of the change.
    taskDetail.mockResolvedValue(detail({ ...REVIEW, files_omitted: 3 }));
    renderWithClient(<TaskDetails task={TASK} />);
    expect(
      await screen.findByText(/3 further changed files were too large to review/),
    ).toBeTruthy();
  });

  it("stays silent about truncation when nothing was truncated", async () => {
    taskDetail.mockResolvedValue(detail(REVIEW));
    renderWithClient(<TaskDetails task={TASK} />);
    await screen.findByText("amd/tools#412");
    expect(screen.queryByText(/too large to review/)).toBeNull();
  });

  it("shows no review block for a task that has none", async () => {
    // Most review-intent tasks are documents and mails with no code behind
    // them. An empty block there would read as something that failed.
    taskDetail.mockResolvedValue(detail(null));
    renderWithClient(<TaskDetails task={TASK} />);
    // Waiting on the *settled* render: while loading there is no review block
    // either, which would pass the assertion below for the wrong reason.
    fireEvent.click(await screen.findByRole("button", { name: "Sources (0)" }));
    await screen.findByText("No source items are linked to this task.");
    expect(screen.queryByText(/Code review/)).toBeNull();
  });
});

describe("moving a task to another project", () => {
  async function openPicker(task: TaskRow) {
    taskDetail.mockResolvedValue(detail(null));
    renderWithClient(<TaskDetails task={task} />);
    const picker = await screen.findByRole("button", { name: "Project" });
    await waitFor(() => expect((picker as HTMLButtonElement).disabled).toBe(false));
    return picker;
  }

  it("shows which project the task is in, including Unfiled", async () => {
    const picker = await openPicker(inProject("k1", "Loose end", 50, null));
    expect(picker.textContent).toContain("Unfiled");
    const help = screen.getByRole("button", { name: "Project information" });
    const description = "Unfiled. The model can choose a project on the next sync.";
    expect(screen.queryByText(description)).toBeNull();
    fireEvent.focus(help);
    const popover = screen.getByRole("dialog", { name: "Project information" });
    expect(within(popover).getByText(description)).toBeTruthy();
    fireEvent.keyDown(help, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("names the current project and who chose it", async () => {
    const picker = await openPicker(
      inProject("k1", "Pinned", 50, "lemonade", { project_locked: true }),
    );
    expect(picker.textContent).toContain("Lemonade");
    fireEvent.click(screen.getByRole("button", { name: "Project information" }));
    expect(within(screen.getByRole("dialog", { name: "Project information" })).getByText("Set by you. Future syncs leave it here.")).toBeTruthy();
  });

  it("offers the user's projects, Administrative and an explicit Unfiled move", async () => {
    fireEvent.click(await openPicker(inProject("k1", "Loose end", 50, null)));
    const list = screen.getByRole("listbox", { name: "Project" });
    const labels = within(list)
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(labels).toEqual(["Lemonade", "ROCm", "Administrative", "Unfiled", "Let the model decide"]);
  });

  it("shows an automatically assigned project on the button and model assignment as the selected option", async () => {
    const picker = await openPicker(inProject("k1", "Assigned", 50, "lemonade"));
    expect(picker.textContent).toContain("Lemonade");
    fireEvent.click(picker);
    const list = within(screen.getByRole("listbox", { name: "Project" }));
    expect(list.getByRole("option", { selected: true }).textContent).toContain("Let the model decide");
  });

  it("moves the task with the edit route", async () => {
    moveTask.mockResolvedValue({ task: {} as never });
    fireEvent.click(await openPicker(inProject("k1", "Loose end", 50, null)));
    const list = screen.getByRole("listbox", { name: "Project" });
    fireEvent.click(within(list).getByRole("option", { name: "Lemonade" }));
    await waitFor(() => expect(moveTask).toHaveBeenCalledWith("k1", "lemonade"));
    expect(unlockTask).not.toHaveBeenCalled();
  });

  it("moves a task to Unfiled with the edit route and keeps it locked", async () => {
    moveTask.mockResolvedValue({ task: {} as never });
    fireEvent.click(await openPicker(inProject("k1", "Pinned", 50, "lemonade", { project_locked: true })));
    const list = screen.getByRole("listbox", { name: "Project" });
    fireEvent.click(within(list).getByRole("option", { name: "Unfiled" }));
    await waitFor(() => expect(moveTask).toHaveBeenCalledWith("k1", null));
    expect(unlockTask).not.toHaveBeenCalled();
  });

  it("hands a locked task back to the model with the unlock route", async () => {
    unlockTask.mockResolvedValue({ task: {} as never });
    fireEvent.click(
      await openPicker(inProject("k1", "Pinned", 50, "lemonade", { project_locked: true })),
    );
    const list = screen.getByRole("listbox", { name: "Project" });
    fireEvent.click(within(list).getByRole("option", { name: "Let the model decide" }));
    await waitFor(() => expect(unlockTask).toHaveBeenCalledWith("k1"));
    expect(moveTask).not.toHaveBeenCalled();
  });
});
