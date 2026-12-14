// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef, useState } from "react";
import {
  Bell,
  CaretDoubleLeft,
  CaretDoubleRight,
  CheckCircle,
  GearSix,
  Question,
  MagnifyingGlass,
  PulseIcon,
  ShieldCheck,
  X,
} from "@phosphor-icons/react";
import { TaskGroups } from "./views/TasksView";
import { EmptyState } from "./ui/EmptyState";
import { ErrorBanner } from "./ui/ErrorBanner";
import { SkeletonRows } from "./ui/Skeleton";
import { useTasks } from "../hooks/useApi";
import type { TaskRow } from "../lib/types";

interface Props {
  /** The task whose chat is open. */
  activeTaskKey: string | null;
  /** Open a task's chat, retaining the row when an age filter surfaced it
   * beyond the unfiltered list's result limit. */
  onOpenTask: (key: string, task?: TaskRow) => void;
  helpOpen: boolean;
  onOpenHelp: () => void;
  settingsOpen: boolean;
  onOpenSettings: () => void;
  approvalsOpen: boolean;
  onToggleApprovals: () => void;
  pendingApprovals: number;
  activityOpen: boolean;
  onOpenActivity: () => void;
  collapsed: boolean;
  onToggleCollapsed: () => void;
  /** The search text, when the caller wants it too -- `App` does, to
   * highlight matches in the open task's details. Uncontrolled without it. */
  query?: string;
  onQueryChange?: (query: string) => void;
}

/**
 * The left navigation: the open tasks, searchable, and everything that used
 * to live on the icon rail beneath them.
 *
 * **The list is the tasks, not the chats.** Each task has at most one chat
 * (`chat_sessions.task_key` is unique), so a list of chats was a list of the
 * tasks someone had already talked about -- one step removed from the thing
 * actually being worked through. Clicking a task opens its chat, creating it
 * on the first prompt; the task's details lead that chat. There is no
 * expanding a row and no star: which task is active is simply which row was
 * clicked.
 *
 * The search filters in the browser, over the list already loaded (fuzzy,
 * `lib/fuzzy.ts`) -- not a database search. Escape clears it.
 */
export function TaskNav({
  activeTaskKey,
  onOpenTask,
  helpOpen,
  onOpenHelp,
  settingsOpen,
  onOpenSettings,
  approvalsOpen,
  onToggleApprovals,
  pendingApprovals,
  activityOpen,
  onOpenActivity,
  collapsed,
  onToggleCollapsed,
  query: controlledQuery,
  onQueryChange,
}: Props) {
  const [ownQuery, setOwnQuery] = useState("");
  const [ageInput, setAgeInput] = useState("");
  const query = controlledQuery ?? ownQuery;
  const setQuery = onQueryChange ?? setOwnQuery;
  const search = useRef<HTMLInputElement>(null);
  const ageDays = Number(ageInput);
  const maxAgeDays =
    ageInput !== "" && Number.isSafeInteger(ageDays) && ageDays > 0 ? ageDays : undefined;
  const invalidAge = ageInput !== "" && maxAgeDays === undefined;

  return (
    // `aria-label` because the "Tasks" heading below goes away at 56px --
    // leaving a screen reader announcing "navigation" containing unlabelled
    // buttons. `overflow-hidden` is a second net against anything painting
    // out of a 56px rail and into the chat column.
    <nav
      aria-label="Tasks"
      className="flex flex-col min-h-0 overflow-hidden border-r border-zinc-200 dark:border-separator bg-zinc-100/50 dark:bg-surface-recessed px-3 pt-3"
    >
      {/* The collapse button shares the title's row. It stays outside
          `#chats-pane-body`: focus must never be sitting inside the subtree
          this button is about to hide. */}
      <div className={`flex items-center mb-3 ${collapsed ? "justify-center" : "gap-2 px-1"}`}>
        {!collapsed && (
          <>
            <span className="w-7 h-7 rounded-lg bg-accent-ink/15 text-accent-ink flex items-center justify-center shrink-0">
              <ShieldCheck size={16} weight="bold" />
            </span>
            <span className="flex-1 text-sm font-medium">Tasks</span>
          </>
        )}
        <button
          type="button"
          onClick={onToggleCollapsed}
          aria-expanded={!collapsed}
          aria-controls="chats-pane-body"
          aria-label={collapsed ? "Expand tasks" : "Collapse tasks"}
          title={collapsed ? "Expand tasks" : "Collapse tasks"}
          className={`flex items-center justify-center py-1.5 rounded-md text-zinc-600 dark:text-ink-secondary hover:bg-zinc-200/60 dark:hover:bg-surface-hover transition-colors ${
            collapsed ? "w-full" : "px-1.5"
          }`}
        >
          {collapsed ? <CaretDoubleRight size={16} /> : <CaretDoubleLeft size={16} />}
        </button>
      </div>

      {/* Hidden rather than unmounted, so the list keeps its scroll position
          and the search its text across a collapse. Both the attribute and
          the class: Tailwind's preflight emits `[hidden]` at zero
          specificity, so the attribute alone loses to any `flex` class, and
          the class alone removes nothing from the accessibility tree.

          The flex chain is load-bearing: the scroller below is `flex-1
          min-h-0`, and an auto-height wrapper would make it grow against the
          wrapper instead of the nav -- the list would stop scrolling and the
          pane would overflow. */}
      <div
        id="chats-pane-body"
        hidden={collapsed}
        className={collapsed ? "hidden" : "flex flex-col flex-1 min-h-0"}
      >
        <div className="relative mb-3 shrink-0">
          <MagnifyingGlass
            size={14}
            aria-hidden="true"
            className="absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500 dark:text-ink-secondary"
          />
          <input
            ref={search}
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setQuery("");
            }}
            placeholder="Search tasks"
            aria-label="Search tasks"
            className="w-full rounded-md border border-zinc-300 dark:border-control bg-white dark:bg-surface-raised py-1.5 pl-8 pr-7 text-sm outline-none focus:border-accent-ink [&::-webkit-search-cancel-button]:hidden"
          />
          {query && (
            <button
              type="button"
              onClick={() => {
                setQuery("");
                search.current?.focus();
              }}
              aria-label="Clear search"
              className="absolute right-2 top-1/2 -translate-y-1/2 text-zinc-500 dark:text-ink-secondary hover:text-zinc-800 dark:hover:text-ink-heading"
            >
              <X size={12} />
            </button>
          )}
        </div>

        <div className="mb-3 flex flex-wrap items-center gap-2 shrink-0">
          <label htmlFor="task-age-limit" className="flex items-center gap-1.5 text-xs text-zinc-600 dark:text-ink-secondary">
            Maximum age
            <input
              id="task-age-limit"
              type="number"
              min="1"
              step="1"
              inputMode="numeric"
              value={ageInput}
              onChange={(event) => setAgeInput(event.target.value)}
              aria-label="Maximum task age in days"
              aria-describedby="task-age-status"
              aria-invalid={invalidAge || undefined}
              className="w-16 rounded-md border border-control bg-white dark:bg-surface-raised px-1.5 py-1 text-xs text-zinc-800 dark:text-ink-primary outline-none focus:border-accent-ink"
            />
            days
          </label>
          <button
            type="button"
            aria-pressed={maxAgeDays === undefined}
            onClick={() => setAgeInput("")}
            className={`rounded-md px-2 py-1 text-xs transition-colors ${
              maxAgeDays === undefined
                ? "bg-zinc-200 dark:bg-surface-hover font-medium text-zinc-800 dark:text-ink-heading"
                : "text-zinc-600 dark:text-ink-secondary hover:bg-zinc-200/60 dark:hover:bg-surface-hover"
            }`}
          >
            All time
          </button>
          <span id="task-age-status" aria-live="polite" className="basis-full text-xs text-zinc-500 dark:text-ink-secondary">
            {invalidAge
              ? "Enter a positive whole number of days. Showing all time."
              : maxAgeDays === undefined
                ? "Showing all time"
                : `Showing ${maxAgeDays} day${maxAgeDays === 1 ? "" : "s"} or newer`}
          </span>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain -mx-1 px-1">
          <TaskList
            query={query}
            maxAgeDays={maxAgeDays}
            activeTaskKey={activeTaskKey}
            onOpenTask={onOpenTask}
          />
        </div>
      </div>

      {/* Collapsed, nothing above has `flex-1` -- the body that normally grows
          is display:none -- so without this the footer bunches at the top of
          the rail instead of staying bottom-anchored. It also sizes the strip
          for however many icons the footer ends up holding, rather than for
          the three that exist today. */}
      {collapsed && <div className="flex-1" />}

      <div className={`-mx-3 shrink-0 min-h-[var(--shell-footer-height)] border-t border-zinc-200 dark:border-separator flex items-center gap-1 px-2 py-2 ${collapsed ? "flex-col justify-center" : "justify-end"}`}>
        {/* Only when something is actually waiting. This is the calendar
            gate's one door -- `POST /approvals/{id}/approve` is the human
            confirmation the gate is built around, and the cards the chat
            renders inline are read-only -- so it cannot be removed. But a
            permanent entry to an empty list is just furniture, and hiding it
            until it has something to say makes its appearance mean
            something.

            `pendingApprovals` is also 0 while `/approvals` is still loading or
            has errored, so the entry is transiently absent at launch. That is
            pre-existing and is not a reason to drop the guard. */}
        {pendingApprovals > 0 && (
          <FooterButton
            icon={Bell}
            label="Approvals"
            active={approvalsOpen}
            badge={pendingApprovals}
            onClick={onToggleApprovals}
          />
        )}
        {/* The usage strip's companion. That strip says what
            the window cost (it sits under the calendar now); this says what\n            was done to spend it. Unlike Approvals it is
            always present: an empty activity list is itself the answer to
            "did the 7am run happen". */}
        <div className={collapsed ? "flex flex-col gap-1" : "flex gap-1"}>
          <FooterButton
            icon={PulseIcon}
            label="Sync History"
            active={activityOpen}
            onClick={onOpenActivity}
          />

          <FooterButton
            icon={GearSix}
            label="Settings"
            active={settingsOpen}
            onClick={onOpenSettings}
          />
          <FooterButton icon={Question} label="Help" active={helpOpen} onClick={onOpenHelp} />
        </div>
      </div>
    </nav>
  );
}

/**
 * The open list, with the three states it has to be able to tell apart:
 * still loading, the fetch failed, and genuinely nothing open. `TaskGroups`
 * renders an empty `<div>` for an empty list and has no error surface, so
 * without these all three would be the same blank pane.
 */
function TaskList({
  query,
  maxAgeDays,
  activeTaskKey,
  onOpenTask,
}: {
  query: string;
  maxAgeDays?: number;
  activeTaskKey: string | null;
  onOpenTask: (key: string, task?: TaskRow) => void;
}) {
  const tasks = useTasks("open", maxAgeDays);

  if (tasks.isLoading) return <SkeletonRows count={6} />;
  if (tasks.error) return <ErrorBanner error={tasks.error} />;

  const rows = tasks.data ?? [];
  if (rows.length === 0) {
    return (
      <EmptyState
        icon={CheckCircle}
        title={maxAgeDays === undefined ? "Nothing open" : "No tasks in this age range"}
        detail={maxAgeDays === undefined
          ? "Every task from the last sync has been completed or dismissed."
          : "Try a larger maximum age or choose All time."}
      />
    );
  }

  return (
    <TaskGroups tasks={rows} query={query} activeTaskKey={activeTaskKey} onOpen={onOpenTask} />
  );
}

/**
 * `aria-label` and `title` are unconditional, not a collapsed-only addition.
 *
 * Footer actions are icon-only at either width. Keep their names available
 * to assistive technology and as native tooltips.
 */
function FooterButton({
  icon: Icon,
  label,
  active,
  badge = 0,
  onClick,
}: {
  icon: typeof Bell;
  label: string;
  active: boolean;
  badge?: number;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      aria-label={label}
      title={label}
      className={`relative w-10 h-10 shrink-0 flex items-center justify-center rounded-md text-sm transition-colors ${
        active
          ? "text-accent-ink bg-accent-ink/10"
          : "text-zinc-600 dark:text-ink-secondary hover:bg-zinc-200/60 dark:hover:bg-surface-hover"
      }`}
    >
      <Icon size={18} className="shrink-0" aria-hidden="true" />
      {/* Gold rather than amber (the sanctioned corporate accent), with black
          ink rather than white -- white on either is ~2.3:1.

          The corner badge preserves the pending count in an icon-only button. */}
      {badge > 0 && (
        <span
          className="absolute top-0 right-0 text-xs font-mono leading-none rounded-full min-w-4 h-4 px-1 flex items-center justify-center text-zinc-950 bg-accent"
        >
          {badge > 99 ? "99+" : badge}
        </span>
      )}
    </button>
  );
}
