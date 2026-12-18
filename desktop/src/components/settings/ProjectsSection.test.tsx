// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { ApiError } from "../../lib/api";
import {
  createProject,
  deleteProject,
  listProjects,
  reorderProjects,
  updateProject,
  type ProjectRow,
} from "../../lib/projects";
import {
  ADMINISTRATIVE_LOCKED,
  INSTRUCTIONS_EXAMPLES,
  INSTRUCTIONS_HELP,
  INSTRUCTIONS_PLACEHOLDER,
  ORDER_HELP,
  ProjectsSection,
  deleteConfirmation,
} from "./ProjectsSection";

vi.mock("../../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/projects")>();
  return {
    ...actual,
    listProjects: vi.fn(),
    createProject: vi.fn(),
    updateProject: vi.fn(),
    deleteProject: vi.fn(),
    reorderProjects: vi.fn(),
  };
});

const list = vi.mocked(listProjects);
const create = vi.mocked(createProject);
const update = vi.mocked(updateProject);
const remove = vi.mocked(deleteProject);
const reorder = vi.mocked(reorderProjects);

const ADMIN_INSTRUCTIONS =
  "Work that is administrative to AMD -- timesheets, expense reports, mandatory training.";

function project(key: string, name: string, extra: Partial<ProjectRow> = {}): ProjectRow {
  return {
    project_key: key,
    name,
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

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue({
    projects: [
      project("administrative", "Administrative", {
        is_default: true,
        instructions: ADMIN_INSTRUCTIONS,
        open_task_count: 4,
      }),
      project("lemonade", "Lemonade", {
        instructions: "Emails and Teams messages about the Lemonade server.",
        open_task_count: 3,
      }),
    ],
    other_open_task_count: 2,
  });
});

describe("ProjectsSection", () => {
  it("keeps Administrative fixed while allowing its code to change", async () => {
    renderWithClient(<ProjectsSection />);
    const admin = await screen.findByRole("listitem", { name: "Administrative" });

    expect(within(admin).getByText(ADMIN_INSTRUCTIONS)).toBeTruthy();
    expect(within(admin).getByText(ADMINISTRATIVE_LOCKED)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Edit Administrative|Delete Administrative/ })).toBeNull();

    update.mockResolvedValue(project("administrative", "Administrative", {
      code: "ADMIN",
      is_default: true,
      instructions: ADMIN_INSTRUCTIONS,
    }));
    fireEvent.click(within(admin).getByRole("button", { name: "Edit code" }));
    fireEvent.change(within(admin).getByLabelText("Administrative code"), { target: { value: "ADMIN" } });
    fireEvent.click(within(admin).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(update).toHaveBeenCalledWith(
      "administrative", "Administrative", ADMIN_INSTRUCTIONS, "ADMIN",
    ));
  });

  it("does not list Unfiled", async () => {
    renderWithClient(<ProjectsSection />);
    await screen.findByRole("listitem", { name: "Lemonade" });
    expect(screen.queryByText("Unfiled", { exact: true })).toBeNull();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("says what to write in instructions, with examples", async () => {
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: /New project/ }));
    expect(screen.getByText(INSTRUCTIONS_HELP)).toBeTruthy();
    expect(INSTRUCTIONS_HELP).toMatch(/nicknames, old names or misspellings/);
    expect(INSTRUCTIONS_HELP).toMatch(/title alone/);
    for (const example of INSTRUCTIONS_EXAMPLES) {
      expect(screen.getByText(example)).toBeTruthy();
    }
    const field = screen.getByLabelText("Instructions") as HTMLTextAreaElement;
    expect(field.placeholder).toBe(INSTRUCTIONS_PLACEHOLDER);
  });

  it("creates a project from its Title and Instructions", async () => {
    create.mockResolvedValue(project("rocm", "ROCm"));
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: /New project/ }));

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "ROCm" } });
    fireEvent.change(screen.getByLabelText("Instructions"), { target: { value: "GPU stack" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => expect(create).toHaveBeenCalledWith("ROCm", "GPU stack"));
    await waitFor(() => expect(screen.queryByLabelText("Title")).toBeNull());
  });

  it("shows a name-rule refusal inline on the Title field", async () => {
    const refusal = "'Unfiled' is reserved for tasks with no project.";
    create.mockRejectedValue(new ApiError(422, refusal));
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: /New project/ }));

    const title = screen.getByLabelText("Title");
    fireEvent.change(title, { target: { value: " unfiled " } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    const message = await screen.findByText(refusal);
    expect(title.getAttribute("aria-invalid")).toBe("true");
    expect(title.getAttribute("aria-describedby")).toBe(message.id);
    // Inline, not a banner: the form stays open for the fix.
    expect(screen.getByLabelText("Title")).toBeTruthy();

    // Typing again clears it.
    fireEvent.change(title, { target: { value: "Unfiled work" } });
    expect(screen.queryByText(refusal)).toBeNull();
  });

  it("shows a duplicate-name refusal inline when editing", async () => {
    const refusal = "A project named 'Administrative' already exists.";
    update.mockRejectedValue(new ApiError(422, refusal));
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit Lemonade" }));

    const title = screen.getByLabelText("Title") as HTMLInputElement;
    expect(title.value).toBe("Lemonade");
    fireEvent.change(title, { target: { value: "administrative" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(refusal)).toBeTruthy();
    expect(update).toHaveBeenCalledWith(
      "lemonade",
      "administrative",
      "Emails and Teams messages about the Lemonade server.",
      "L",
    );
  });

  it("confirms a delete first, stating how many tasks go back to the model", async () => {
    remove.mockResolvedValue({ project_key: "lemonade", tasks_affected: 3 });
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete Lemonade" }));

    const dialog = screen.getByRole("alertdialog", { name: "Delete Lemonade?" });
    expect(dialog.textContent).toContain(
      "Its 3 open tasks will move to Unfiled and be re-assigned on the next sync.",
    );
    expect(remove).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("lemonade"));
  });

  it("cancelling a delete deletes nothing", async () => {
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete Lemonade" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(remove).not.toHaveBeenCalled();
  });
});

describe("deleteConfirmation", () => {
  it("counts in the singular and the plural, and says so when there are none", () => {
    expect(deleteConfirmation("A", 1)).toBe(
      "Delete A? Its 1 open task will move to Unfiled and be re-assigned on the next sync.",
    );
    expect(deleteConfirmation("A", 0)).toBe("Delete A? It holds no open tasks.");
  });
});

describe("ProjectsSection precedence", () => {
  beforeEach(() => {
    list.mockResolvedValue({
      projects: [
        project("orchid", "Orchid", { position: 1 }),
        project("bluefin", "Bluefin", { position: 2 }),
        project("nimbus", "Nimbus", { position: 3 }),
        project("administrative", "Administrative", {
          is_default: true,
          instructions: ADMIN_INSTRUCTIONS,
        }),
      ],
      other_open_task_count: 0,
    });
  });

  it("lists projects in priority order with Administrative last, and explains overlaps", async () => {
    renderWithClient(<ProjectsSection />);
    await screen.findByRole("listitem", { name: "Orchid" });
    const names = screen.getAllByRole("listitem").map((li) => li.getAttribute("aria-label"));
    expect(names).toEqual(["Orchid", "Bluefin", "Nimbus", "Administrative"]);
    expect(screen.getByText(ORDER_HELP)).toBeTruthy();
    expect(ORDER_HELP).toMatch(/higher in this list wins/);
    expect(screen.getByLabelText("Priority 1")).toBeTruthy();
  });

  it("moves a project up, sending every user project once, Administrative excluded", async () => {
    reorder.mockResolvedValue({ projects: [], other_open_task_count: 0 });
    renderWithClient(<ProjectsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "Move Nimbus up" }));
    await waitFor(() =>
      expect(reorder).toHaveBeenCalledWith(["orchid", "nimbus", "bluefin"]),
    );
  });

  it("cannot move the top project up or the bottom one down", async () => {
    renderWithClient(<ProjectsSection />);
    const up = await screen.findByRole("button", { name: "Move Orchid up" });
    expect((up as HTMLButtonElement).disabled).toBe(true);
    const down = screen.getByRole("button", { name: "Move Nimbus down" });
    expect((down as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: /Move Administrative/ })).toBeNull();
  });

  it("does not show the overlap note with a single project of your own", async () => {
    list.mockResolvedValue({
      projects: [project("orchid", "Orchid", { position: 1 })],
      other_open_task_count: 0,
    });
    renderWithClient(<ProjectsSection />);
    await screen.findByRole("listitem", { name: "Orchid" });
    expect(screen.queryByText(ORDER_HELP)).toBeNull();
  });
});
