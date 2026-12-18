// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { ArrowDown, ArrowUp, Lock, PencilSimple, Plus, Trash } from "@phosphor-icons/react";
import {
  useCreateProject,
  useDeleteProject,
  useProjects,
  useReorderProjects,
  useUpdateProject,
} from "../../hooks/useProjects";
import { ApiError } from "../../lib/api";
import { ADMINISTRATIVE_KEY, type ProjectRow } from "../../lib/projects";
import { ErrorBanner } from "../ui/ErrorBanner";
import { SkeletonLines } from "../ui/Skeleton";

export const INSTRUCTIONS_HELP =
  "Describe which emails, Teams messages and Jira issues belong to this project: the products, topics, people or Jira keys to look for, plus any nicknames, old names or misspellings. Keep them distinct from your other projects' instructions. Without instructions, items are matched on the title alone.";

// Every name here is invented, so no example points at a real product or team.
export const INSTRUCTIONS_PLACEHOLDER =
  "e.g. Anything about Orchid or Bluefin, including Bluefin's old name Blue-fin.";

export const INSTRUCTIONS_EXAMPLES = [
  "Anything about Orchid or Bluefin, including Bluefin's old name Blue-fin.",
  "Emails and Teams messages from Dana Lee or the Nimbus release team.",
  "Jira issues in the KESTREL project, and any mail about the Q4 launch.",
] as const;

export const ORDER_HELP =
  "If an item fits more than one project, the one higher in this list wins. Keep each project's instructions distinct; where two overlap, move the more specific project above the broader one. Administrative always comes last.";

export const ADMINISTRATIVE_LOCKED =
  "Built in and cannot be renamed, re-instructed or deleted. Its code can still be changed.";

/**
 * Projects: the work areas the sync sorts open tasks into.
 *
 * The list is in precedence order: when an item fits more than one project,
 * the higher one wins (the association stage takes the first match in this
 * order). Administrative is listed last and read-only, with the fixed
 * instructions the model actually reads. Unfiled is not listed at all -- it is
 * the absence of a project, not one, and has nothing to configure.
 */
export function ProjectsSection() {
  const { data, isLoading, error } = useProjects();
  const reorder = useReorderProjects();
  const [creating, setCreating] = useState(false);

  const heading = (
    <div className="mb-3">
      <h2 className="text-sm font-medium">Projects</h2>
      <p className="text-xs text-zinc-500 dark:text-ink-secondary mt-0.5">
        Work areas your tasks are grouped by. Each sync assigns new and changed tasks to one of
        them; a task that fits none goes under Unfiled.
      </p>
    </div>
  );

  if (isLoading) {
    return (
      <div>
        {heading}
        <SkeletonLines count={2} />
      </div>
    );
  }
  if (error) {
    return (
      <div>
        {heading}
        <ErrorBanner error={error} />
      </div>
    );
  }

  const projects = data?.projects ?? [];
  const admin = projects.find((p) => p.project_key === ADMINISTRATIVE_KEY);
  const user = projects.filter((p) => p !== admin);

  const move = (index: number, by: -1 | 1) => {
    const order = user.map((p) => p.project_key);
    const [moved] = order.splice(index, 1);
    order.splice(index + by, 0, moved);
    reorder.mutate(order);
  };

  return (
    <div>
      {heading}
      {user.length > 1 && (
        <p className="mb-2 text-xs text-zinc-600 dark:text-ink-secondary">{ORDER_HELP}</p>
      )}
      {reorder.error && <ErrorBanner error={reorder.error} />}
      <ul className="divide-y divide-zinc-200 dark:divide-separator border-y border-zinc-200 dark:border-separator">
        {user.map((project, index) => (
          <ProjectItem
            key={project.project_key}
            project={project}
            rank={index + 1}
            onUp={index > 0 && !reorder.isPending ? () => move(index, -1) : undefined}
            onDown={
              index < user.length - 1 && !reorder.isPending ? () => move(index, 1) : undefined
            }
          />
        ))}
        {admin && <AdministrativeItem project={admin} />}
      </ul>

      <div className="mt-3">
        {creating ? (
          <ProjectForm mode="create" onDone={() => setCreating(false)} />
        ) : (
          <button
            type="button"
            onClick={() => setCreating(true)}
            className="flex items-center gap-1 text-xs text-accent-ink"
          >
            <Plus size={14} /> New project
          </button>
        )}
      </div>
    </div>
  );
}

function AdministrativeItem({ project }: { project: ProjectRow }) {
  const [editingCode, setEditingCode] = useState(false);
  const [code, setCode] = useState(project.code);
  const update = useUpdateProject();
  return (
    <li className="py-2.5 text-sm" aria-label={project.name}>
      <div className="flex items-center gap-2">
        <Lock size={12} className="text-zinc-400 dark:text-ink-secondary shrink-0" aria-hidden="true" />
        <span className="font-medium">{project.name}</span>
        <ProjectCode code={project.code} />
        <OpenCount count={project.open_task_count} />
      </div>
      <p className="mt-1 text-xs text-zinc-600 dark:text-ink-secondary whitespace-pre-wrap">
        {project.instructions}
      </p>
      <p className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">{ADMINISTRATIVE_LOCKED}</p>
      {editingCode ? (
        <form
          className="mt-2 flex max-w-xs items-start gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            update.mutate(
              {
                projectKey: project.project_key,
                name: project.name,
                instructions: project.instructions,
                code,
              },
              { onSuccess: () => setEditingCode(false) },
            );
          }}
        >
          <label className="sr-only" htmlFor="administrative-code">Administrative code</label>
          <input
            id="administrative-code"
            value={code}
            onChange={(event) => {
              setCode(event.target.value);
              if (update.error) update.reset();
            }}
            className="min-w-0 flex-1 rounded-md border border-zinc-300 bg-transparent px-2 py-1 font-mono text-xs outline-none focus:border-accent-ink dark:border-control"
          />
          <button
            type="submit"
            disabled={!code.trim() || update.isPending}
            className="rounded bg-accent px-2 py-1 text-xs font-medium text-zinc-950 hover:bg-accent/90 disabled:opacity-50"
          >
            Save
          </button>
          <button
            type="button"
            onClick={() => {
              setCode(project.code);
              update.reset();
              setEditingCode(false);
            }}
            className="px-1 py-1 text-xs text-zinc-500 hover:text-zinc-700 dark:text-ink-secondary dark:hover:text-ink-primary"
          >
            Cancel
          </button>
          {update.error && <ErrorBanner error={update.error} />}
        </form>
      ) : (
        <button
          type="button"
          onClick={() => setEditingCode(true)}
          className="mt-2 text-xs text-accent-ink"
        >
          Edit code
        </button>
      )}
    </li>
  );
}

function OpenCount({ count }: { count: number }) {
  return (
    <span className="ml-auto shrink-0 text-xs tabular-nums text-zinc-500 dark:text-ink-secondary">
      {count} open
    </span>
  );
}

function ProjectCode({ code }: { code: string }) {
  return (
    <span className="rounded bg-zinc-200 px-1.5 py-0.5 font-mono text-xs text-zinc-700 dark:bg-surface-hover dark:text-ink-secondary">
      {code}
    </span>
  );
}

/** The confirmation sentence, separate so its arithmetic is testable. */
export function deleteConfirmation(name: string, openTasks: number): string {
  if (openTasks === 0) return `Delete ${name}? It holds no open tasks.`;
  const noun = openTasks === 1 ? "task" : "tasks";
  return `Delete ${name}? Its ${openTasks} open ${noun} will move to Unfiled and be re-assigned on the next sync.`;
}

function ProjectItem({
  project,
  rank,
  onUp,
  onDown,
}: {
  project: ProjectRow;
  rank: number;
  onUp?: () => void;
  onDown?: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const remove = useDeleteProject();

  if (editing) {
    return (
      <li className="py-2.5">
        <ProjectForm mode="edit" project={project} onDone={() => setEditing(false)} />
      </li>
    );
  }

  return (
    <li className="py-2.5 text-sm" aria-label={project.name}>
      <div className="flex items-center gap-2">
        <span
          className="shrink-0 w-4 text-right text-xs tabular-nums text-zinc-500 dark:text-ink-secondary"
          aria-label={`Priority ${rank}`}
        >
          {rank}
        </span>
        <span className="font-medium truncate">{project.name}</span>
        <ProjectCode code={project.code} />
        <OpenCount count={project.open_task_count} />
        <button
          type="button"
          onClick={onUp}
          disabled={!onUp}
          aria-label={`Move ${project.name} up`}
          className="text-zinc-400 dark:text-ink-secondary hover:text-accent-ink disabled:opacity-30 disabled:hover:text-zinc-400"
        >
          <ArrowUp size={14} />
        </button>
        <button
          type="button"
          onClick={onDown}
          disabled={!onDown}
          aria-label={`Move ${project.name} down`}
          className="text-zinc-400 dark:text-ink-secondary hover:text-accent-ink disabled:opacity-30 disabled:hover:text-zinc-400"
        >
          <ArrowDown size={14} />
        </button>
        <button
          type="button"
          onClick={() => setEditing(true)}
          aria-label={`Edit ${project.name}`}
          className="text-zinc-400 dark:text-ink-secondary hover:text-accent-ink"
        >
          <PencilSimple size={14} />
        </button>
        <button
          type="button"
          onClick={() => setConfirming(true)}
          aria-label={`Delete ${project.name}`}
          className="text-zinc-400 dark:text-ink-secondary hover:text-rose-500"
        >
          <Trash size={14} />
        </button>
      </div>
      <p className="mt-1 text-xs text-zinc-600 dark:text-ink-secondary whitespace-pre-wrap">
        {project.instructions || (
          <span className="italic">No instructions -- matched on its title alone.</span>
        )}
      </p>

      {confirming && (
        <div
          role="alertdialog"
          aria-label={`Delete ${project.name}?`}
          className="mt-2 rounded-md border border-zinc-300 dark:border-control px-3 py-2 text-xs space-y-2"
        >
          <p>{deleteConfirmation(project.name, project.open_task_count)}</p>
          {remove.error && <ErrorBanner error={remove.error} />}
          <div className="flex items-center gap-3">
            <button
              type="button"
              disabled={remove.isPending}
              onClick={() =>
                remove.mutate(project.project_key, { onSuccess: () => setConfirming(false) })
              }
              className="text-rose-600 dark:text-rose-400 font-medium disabled:opacity-50"
            >
              Delete
            </button>
            <button
              type="button"
              onClick={() => {
                remove.reset();
                setConfirming(false);
              }}
              className="text-zinc-500 dark:text-ink-secondary hover:text-zinc-700 dark:hover:text-ink-primary"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

function ProjectForm({
  mode,
  project,
  onDone,
}: {
  mode: "create" | "edit";
  project?: ProjectRow;
  onDone: () => void;
}) {
  const [name, setName] = useState(project?.name ?? "");
  const [code, setCode] = useState(project?.code ?? "");
  const [instructions, setInstructions] = useState(project?.instructions ?? "");
  const create = useCreateProject();
  const update = useUpdateProject();
  const mutation = mode === "create" ? create : update;
  const error = mutation.error;
  // Every 422 these routes send is a name rule (empty, too long, "Unfiled", a
  // duplicate), so it belongs on the Title field. Anything else is not about
  // what was typed and goes in a banner.
  const nameError = error instanceof ApiError && error.status === 422 ? error.detail : null;
  const idBase = `project-${project?.project_key ?? "new"}`;

  function save(): void {
    const options = { onSuccess: onDone };
    const trimmedCode = code.trim();
    if (mode === "create") create.mutate({ name, instructions, ...(trimmedCode ? { code: trimmedCode } : {}) }, options);
    else if (project) {
      update.mutate({
        projectKey: project.project_key,
        name,
        instructions,
        ...(trimmedCode ? { code: trimmedCode } : {}),
      }, options);
    }
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        save();
      }}
      aria-label={mode === "create" ? "New project" : `Edit ${project?.name ?? ""}`}
      className="space-y-2 text-sm"
    >
      <div>
        <label htmlFor={`${idBase}-title`} className="block text-xs text-zinc-500 dark:text-ink-secondary mb-1">
          Title
        </label>
        <input
          id={`${idBase}-title`}
          autoFocus
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            if (mutation.error) mutation.reset();
          }}
          aria-invalid={nameError ? true : undefined}
          aria-describedby={nameError ? `${idBase}-title-error` : undefined}
          className={`w-full bg-transparent border rounded-md px-2.5 py-1.5 outline-none focus:border-accent-ink ${
            nameError ? "border-rose-500" : "border-zinc-300 dark:border-control"
          }`}
        />
        {nameError && (
          <p id={`${idBase}-title-error`} className="mt-1 text-xs text-rose-600 dark:text-rose-400">
            {nameError}
          </p>
        )}
      </div>
      <div>
        <label htmlFor={`${idBase}-code`} className="block text-xs text-zinc-500 dark:text-ink-secondary mb-1">
          Project code
        </label>
        <input
          id={`${idBase}-code`}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          placeholder="Optional"
          className="w-full bg-transparent border border-zinc-300 dark:border-control rounded-md px-2.5 py-1.5 font-mono outline-none focus:border-accent-ink placeholder:font-sans placeholder:text-zinc-400 dark:placeholder:text-ink-secondary"
        />
        <p className="mt-0.5 text-xs text-zinc-500 dark:text-ink-secondary">
          A unique project label. Task handles are assigned separately.
        </p>
      </div>
      <div>
        <label
          htmlFor={`${idBase}-instructions`}
          className="block text-xs text-zinc-500 dark:text-ink-secondary mb-1"
        >
          Instructions
        </label>
        <textarea
          id={`${idBase}-instructions`}
          value={instructions}
          rows={3}
          onChange={(e) => setInstructions(e.target.value)}
          placeholder={INSTRUCTIONS_PLACEHOLDER}
          aria-describedby={`${idBase}-instructions-help`}
          className="w-full bg-transparent border border-zinc-300 dark:border-control rounded-md px-2.5 py-1.5 outline-none focus:border-accent-ink placeholder:text-zinc-400 dark:placeholder:text-ink-secondary resize-y"
        />
        <div id={`${idBase}-instructions-help`} className="mt-0.5 text-xs text-zinc-500 dark:text-ink-secondary">
          <p>{INSTRUCTIONS_HELP}</p>
          <p className="mt-1">Examples:</p>
          <ul className="list-disc pl-4">
            {INSTRUCTIONS_EXAMPLES.map((example) => (
              <li key={example}>{example}</li>
            ))}
          </ul>
        </div>
      </div>
      {error && !nameError && <ErrorBanner error={error} />}
      <div className="flex items-center gap-3">
        {/* Black on the gold fill: 9.14:1 in both appearances (DESIGN_LANGUAGE). */}
        <button
          type="submit"
          disabled={!name.trim() || mutation.isPending}
          className="px-3 py-1 rounded-md text-xs font-medium bg-accent text-zinc-950 hover:bg-accent/90 disabled:opacity-50 disabled:pointer-events-none"
        >
          {mode === "create" ? "Create" : "Save"}
        </button>
        <button
          type="button"
          onClick={onDone}
          className="text-xs text-zinc-500 dark:text-ink-secondary hover:text-zinc-700 dark:hover:text-ink-primary"
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
