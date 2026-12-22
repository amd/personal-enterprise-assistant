// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { request } from "./api";
import type { ProjectDeleteResponse, ProjectsResponse, ProjectRow, TaskRow } from "./types";

export type { ProjectDeleteResponse, ProjectRow, ProjectsResponse } from "./types";

export type WithProject = Pick<TaskRow, "project_key" | "project_locked">;

export type ProjectTaskRow = TaskRow & WithProject;

/** The seeded project. It is real (it has a row and the model can assign to
 * it), but the API refuses to rename, re-instruct or delete it. */
export const ADMINISTRATIVE_KEY = "administrative";

/** What tasks with no project are shown under. Not a project: it has no row,
 * the model cannot assign to it, and it is never offered as a move target. */
export const UNFILED_LABEL = "Unfiled";

export function listProjects(): Promise<ProjectsResponse> {
  return request<ProjectsResponse>("/projects");
}

export function createProject(name: string, instructions: string, code?: string): Promise<ProjectRow> {
  return request<ProjectRow>("/projects", {
    method: "POST",
    body: JSON.stringify({ name, instructions, ...(code ? { code } : {}) }),
  });
}

export function updateProject(
  projectKey: string,
  name: string,
  instructions: string,
  code?: string,
): Promise<ProjectRow> {
  return request<ProjectRow>(`/projects/${encodeURIComponent(projectKey)}`, {
    method: "PUT",
    body: JSON.stringify({ name, instructions, ...(code ? { code } : {}) }),
  });
}

/** Set which project wins when an item fits more than one, highest first.
 * Lists every user project once; Administrative always ranks last and is not
 * included. */
export function reorderProjects(projectKeys: string[]): Promise<ProjectsResponse> {
  return request<ProjectsResponse>("/projects/reorder", {
    method: "POST",
    body: JSON.stringify({ project_keys: projectKeys }),
  });
}

/** A POST, not a DELETE: the API's CORS policy allows no DELETE. */
export function deleteProject(projectKey: string): Promise<ProjectDeleteResponse> {
  return request<ProjectDeleteResponse>(
    `/projects/${encodeURIComponent(projectKey)}/delete`,
    { method: "POST" },
  );
}

/** Move a task by hand. The server locks it there, so the next sync's
 * association stage leaves it alone. */
export function moveTaskToProject(
  taskKey: string,
  projectKey: string | null,
): Promise<{ task: ProjectTaskRow }> {
  return request<{ task: ProjectTaskRow }>(`/tasks/${taskKey}/edit`, {
    method: "POST",
    body: JSON.stringify({ field: "project_key", value: projectKey }),
  });
}

/** Release the lock, so the next sync re-assigns the task. */
export function letModelDecideProject(taskKey: string): Promise<{ task: ProjectTaskRow }> {
  return request<{ task: ProjectTaskRow }>(`/tasks/${taskKey}/unlock`, {
    method: "POST",
    body: JSON.stringify({ field: "project_key" }),
  });
}

export interface ProjectGroup<T extends TaskRow = TaskRow> {
  /** The task's `project_key`, or null for Unfiled. */
  projectKey: string | null;
  handle?: string;
  title: string;
  /** Highest priority first, as the list renders them. */
  tasks: T[];
}

/**
 * The open list cut by project, in display order.
 *
 * Order: the group holding the single highest-priority task leads; then the
 * user's own projects by their top task; then Administrative; then Unfiled.
 * Unfiled is always last, even when it holds the top task -- it is the "none
 * of the above" bucket, not a project. Empty groups do
 * not exist here, because a group is only created by a task landing in it.
 *
 * `projects` supplies the titles. Absent (still loading, or failed), a key
 * stands in for its own title so the list never waits on the names.
 */
export function groupTasksByProject<T extends TaskRow>(
  tasks: readonly T[],
  projects?: readonly ProjectRow[],
): ProjectGroup<T>[] {
  const byProject = new Map((projects ?? []).map((p) => [p.project_key, p]));
  const sorted = [...tasks].sort((a, b) => b.priority - a.priority);

  const byKey = new Map<string | null, T[]>();
  for (const task of sorted) {
    const key = (task as T & WithProject).project_key ?? null;
    const bucket = byKey.get(key);
    if (bucket) bucket.push(task);
    else byKey.set(key, [task]);
  }

  const groups: ProjectGroup<T>[] = [...byKey.entries()].map(([projectKey, rows]) => ({
    projectKey,
    handle: projectKey ? byProject.get(projectKey)?.handle : undefined,
    title:
      projectKey === null
        ? UNFILED_LABEL
        : (byProject.get(projectKey)?.name ??
          (projectKey === ADMINISTRATIVE_KEY ? "Administrative" : projectKey)),
    tasks: rows,
  }));

  const top = (g: ProjectGroup<T>) => g.tasks[0]?.priority ?? -Infinity;
  const other = groups.find((g) => g.projectKey === null);
  const admin = groups.find((g) => g.projectKey === ADMINISTRATIVE_KEY);
  const user = groups
    .filter((g) => g !== other && g !== admin)
    .sort((a, b) => top(b) - top(a) || a.title.localeCompare(b.title));

  const ordered = [...user, ...(admin ? [admin] : [])];
  // The leader is chosen among projects only; Unfiled keeps its place at the end.
  if (admin && user.length > 0 && top(admin) > top(user[0])) {
    ordered.splice(ordered.indexOf(admin), 1);
    ordered.unshift(admin);
  }
  if (other) ordered.push(other);
  return ordered;
}
