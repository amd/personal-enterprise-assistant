// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { CheckCircle } from "@phosphor-icons/react";
import { useTasks } from "../hooks/useApi";
import { EmptyState } from "./ui/EmptyState";
import { ErrorBanner } from "./ui/ErrorBanner";
import { SkeletonRows } from "./ui/Skeleton";
import { ContextDetail, humanizeIntent } from "./views/TasksView";
import type { TaskRow } from "../lib/types";

/** The label column, wide enough for "OUTLOOK_MAIL" at the 12px floor. */
const GUTTER = "w-24 shrink-0";

/**
 * The demo task list: every open task, highest priority first, laid out the
 * way the side pane's list was before the task list became the navigation.
 *
 * A display only. Opening a task, reading its details and marking it done belong to the
 * left navigation and the task's chat; this exists to show the day at a glance
 * in a demo, so it has no projects, no controls and nothing to click.
 */
export function DemoTaskList() {
  const tasks = useTasks("open");

  if (tasks.isLoading) return <SkeletonRows count={6} />;
  if (tasks.error) return <ErrorBanner error={tasks.error} />;

  const rows = [...(tasks.data ?? [])].sort((a, b) => b.priority - a.priority);
  if (rows.length === 0) {
    return (
      <EmptyState
        icon={CheckCircle}
        title="Nothing open"
        detail="Every task from the last sync has been completed or dismissed."
      />
    );
  }

  return (
    <ul className="divide-y divide-zinc-100 dark:divide-separator">
      {rows.map((task) => (
        <DemoTaskRow key={task.task_key} task={task} />
      ))}
    </ul>
  );
}

/** Three lines on one left margin: what it asks beside the title, where it
 * came from beside who sent it, then the thread it came from. */
function DemoTaskRow({ task }: { task: TaskRow }) {
  const context = task.context;
  return (
    <li className="py-2.5">
      <div className="flex items-start gap-3">
        <span
          className={`text-xs uppercase tracking-wide text-zinc-500 dark:text-ink-secondary truncate pt-0.5 ${GUTTER}`}
          title={humanizeIntent(task.intent)}
        >
          {humanizeIntent(task.intent)}
        </span>
        <span className="text-sm flex-1 flex items-center gap-1.5 min-w-0">
          <span className="truncate">{task.title}</span>
          {task.has_review ? (
            <span className="shrink-0 text-xs px-1.5 rounded bg-accent/15 text-accent-ink">
              Reviewed
            </span>
          ) : null}
        </span>
      </div>
      {context && (
        <>
          <div className="flex items-center gap-3 mt-0.5">
            <span
              className={`font-mono text-xs uppercase tracking-wide text-zinc-400 dark:text-ink-secondary truncate ${GUTTER}`}
              title={context.source}
            >
              {context.source}
            </span>
            <span className="flex-1 min-w-0 truncate text-xs text-zinc-600 dark:text-ink-secondary">
              {context.author}
            </span>
          </div>
          {(context.title || context.snippet) && (
            <div className="flex items-center gap-3 mt-0.5">
              <span className={GUTTER} />
              <ContextDetail context={context} />
            </div>
          )}
        </>
      )}
    </li>
  );
}
