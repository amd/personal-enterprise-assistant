// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { keys } from "./useApi";
import {
  createProject,
  deleteProject,
  letModelDecideProject,
  listProjects,
  moveTaskToProject,
  reorderProjects,
  updateProject,
} from "../lib/projects";

export const projectKeys = {
  all: ["projects"] as const,
};

/** The user's projects plus Administrative, and Other's open-task count.
 *
 * `enabled` so the task list only asks when it has something to name: a list
 * whose tasks all sit in one group renders no group header at all. */
export function useProjects(enabled = true) {
  return useQuery({ queryKey: projectKeys.all, queryFn: listProjects, enabled });
}

/** A change to a project's name or instructions changes nothing on a task
 * until the next sync, but a delete moves its tasks to Unfiled immediately --
 * so every project mutation refreshes the task lists too. */
function useInvalidateProjectsAndTasks() {
  const client = useQueryClient();
  return useCallback(() => {
    void client.invalidateQueries({ queryKey: projectKeys.all });
    void client.invalidateQueries({ queryKey: ["tasks"] });
    void client.invalidateQueries({ queryKey: keys.briefing });
  }, [client]);
}

export function useCreateProject() {
  const invalidate = useInvalidateProjectsAndTasks();
  return useMutation({
    mutationFn: ({ name, instructions, code }: { name: string; instructions: string; code?: string }) =>
      code ? createProject(name, instructions, code) : createProject(name, instructions),
    onSuccess: invalidate,
  });
}

export function useUpdateProject() {
  const invalidate = useInvalidateProjectsAndTasks();
  return useMutation({
    mutationFn: ({
      projectKey,
      name,
      instructions,
      code,
    }: {
      projectKey: string;
      name: string;
      instructions: string;
      code?: string;
    }) => code
      ? updateProject(projectKey, name, instructions, code)
      : updateProject(projectKey, name, instructions),
    onSuccess: invalidate,
  });
}

export function useDeleteProject() {
  const invalidate = useInvalidateProjectsAndTasks();
  return useMutation({
    mutationFn: (projectKey: string) => deleteProject(projectKey),
    onSuccess: invalidate,
  });
}

export function useReorderProjects() {
  const invalidate = useInvalidateProjectsAndTasks();
  return useMutation({
    mutationFn: (projectKeys: string[]) => reorderProjects(projectKeys),
    onSuccess: invalidate,
  });
}

/** Move a task to a project, or explicitly to Unfiled with `projectKey`
 * null. The server locks either choice against the next sync. */
export function useSetTaskProject() {
  const client = useQueryClient();
  const invalidate = useInvalidateProjectsAndTasks();
  return useMutation({
    mutationFn: ({ taskKey, projectKey }: { taskKey: string; projectKey: string | null }) =>
      moveTaskToProject(taskKey, projectKey),
    onSuccess: (_result, { taskKey }) => {
      invalidate();
      void client.invalidateQueries({ queryKey: keys.task(taskKey) });
    },
  });
}

/** Release a project choice so the next sync can classify the task. */
export function useLetModelDecideProject() {
  const client = useQueryClient();
  const invalidate = useInvalidateProjectsAndTasks();
  return useMutation({
    mutationFn: (taskKey: string) => letModelDecideProject(taskKey),
    onSuccess: (_result, taskKey) => {
      invalidate();
      void client.invalidateQueries({ queryKey: keys.task(taskKey) });
    },
  });
}

const SELECTED_STORAGE_KEY = "cos.projectGroupSelected";

/** Fixed id for the Unfiled group, which has no `project_key`. A double
 * underscore cannot collide with a slug derived from a title. */
export const UNFILED_GROUP_KEY = "__unfiled__";

/** Which project the two-column task list shows, remembered across restarts.
 *
 * One value shared by the right pane and the "Choose a different task"
 * popover, so both open on the project you last looked at. Guarded the way
 * `useCurrentTask` guards its own storage: a Tauri webview can run with
 * storage disabled, which must degrade to in-memory state rather than crash
 * the list. The caller validates the value against the groups it has. */
export function useSelectedGroup(): [string | null, (next: string) => void] {
  const [selected, setSelectedState] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(SELECTED_STORAGE_KEY);
    } catch {
      return null;
    }
  });

  const setSelected = useCallback((next: string) => {
    setSelectedState(next);
    try {
      window.localStorage.setItem(SELECTED_STORAGE_KEY, next);
    } catch {
      // Storage disabled -- the in-memory state above still updates.
    }
  }, []);

  return [selected, setSelected];
}
