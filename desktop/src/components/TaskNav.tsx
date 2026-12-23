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
import { useChatRetention, useSetChatRetention, useTasks } from "../hooks/useApi";
import { APP_NAME } from "../lib/app";
import type { ChatSession, TaskRow } from "../lib/types";

interface Props {
  /** The task currently focused for a chat update. */
  activeTaskKey: string | null;
  /** Focus a task without changing the selected conversation. */
  onOpenTask: (key: string, task?: TaskRow) => void;
  /** Recent conversations kept independently from task focus. */
  sessions?: ChatSession[];
  activeThreadId?: string | null;
  onOpenThread?: (threadId: string) => void;
  onNewChat?: () => void;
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
 * The left navigation has separate Tasks and Chats tabs. A task row changes
 * the current focus for a chat update, while a chat row changes the displayed
 * conversation. Keeping those two choices apart lets one conversation cover
 * several tasks.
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
  sessions = [],
  activeThreadId = null,
  onOpenThread,
  onNewChat,
}: Props) {
  const [ownQuery, setOwnQuery] = useState("");
  const [tab, setTab] = useState<"tasks" | "chats">("tasks");
  const query = controlledQuery ?? ownQuery;
  const setQuery = onQueryChange ?? setOwnQuery;
  const search = useRef<HTMLInputElement>(null);

  return (
    // `aria-label` because the "Tasks" heading below goes away at 56px --
    // leaving a screen reader announcing "navigation" containing unlabelled
    // buttons. `overflow-hidden` is a second net against anything painting
    // out of a 56px rail and into the chat column.
    <nav
      aria-label={tab === "tasks" ? "Tasks" : "Chats"}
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
            <div role="tablist" aria-label="Workspace" className="flex flex-1 gap-1">
              <NavTab active={tab === "tasks"} onClick={() => setTab("tasks")}>Tasks</NavTab>
              <NavTab active={tab === "chats"} onClick={() => setTab("chats")}>Chats</NavTab>
            </div>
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
        {tab === "tasks" ? (
          <>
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
            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain -mx-1 px-1">
              <TaskList
                query={query}
                activeTaskKey={activeTaskKey}
                onOpenTask={onOpenTask}
              />
            </div>
          </>
        ) : (
          <ChatsList
            sessions={sessions}
            activeThreadId={activeThreadId}
            onOpenThread={onOpenThread}
            onNewChat={onNewChat}
          />
        )}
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

function NavTab({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: string;
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={`rounded px-2 py-1 text-sm transition-colors ${
        active
          ? "bg-zinc-200 font-medium text-zinc-950 dark:bg-surface-hover dark:text-ink-heading"
          : "text-zinc-600 hover:bg-zinc-200/60 dark:text-ink-secondary dark:hover:bg-surface-hover"
      }`}
    >
      {children}
    </button>
  );
}

function ChatsList({
  sessions,
  activeThreadId,
  onOpenThread,
  onNewChat,
}: {
  sessions: ChatSession[];
  activeThreadId: string | null;
  onOpenThread?: (threadId: string) => void;
  onNewChat?: () => void;
}) {
  const retention = useChatRetention();
  const setRetention = useSetChatRetention();
  const limit = retention.data?.limit ?? 50;
  return (
    <div className="flex flex-1 min-h-0 flex-col">
      <button
        type="button"
        onClick={onNewChat}
        className="mb-3 w-full rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-accent/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-ink"
      >
        New chat
      </button>
      <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain -mx-1 px-1">
        {sessions.length === 0 ? (
          <EmptyState
            icon={CheckCircle}
            title="No saved chats"
            detail="Start a chat to keep working across tasks."
          />
        ) : (
          <ul className="space-y-1" aria-label="Saved chats">
            {sessions.map((session) => {
              const active = session.thread_id === activeThreadId;
              return (
                <li key={session.thread_id}>
                  <button
                    type="button"
                    onClick={() => onOpenThread?.(session.thread_id)}
                    aria-current={active ? "page" : undefined}
                    className={`w-full rounded-md px-2 py-2 text-left text-sm transition-colors ${
                      active
                        ? "bg-zinc-200 font-medium dark:bg-surface-hover dark:ring-1 dark:ring-inset dark:ring-control"
                        : "hover:bg-zinc-200/60 dark:hover:bg-surface-hover"
                    }`}
                  >
                    <span className="block truncate">{session.title || "New chat"}</span>
                    <time
                      className="mt-0.5 block text-xs font-normal text-zinc-500 dark:text-ink-secondary"
                      dateTime={session.updated_at}
                    >
                      {new Date(session.updated_at).toLocaleString()}
                    </time>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      <section className="mt-3 shrink-0 rounded-md border border-zinc-200 p-2 text-xs leading-relaxed text-zinc-600 dark:border-separator dark:text-ink-secondary">
        {retention.data?.enabled ? (
          <p>
            {APP_NAME} keeps the {limit} newest chats. When the limit is reached, it permanently removes the oldest chat and chat-only information. Saved notes and tasks remain.
          </p>
        ) : (
          <>
            <p>
              Enabling this permanently deletes all but the {limit} newest chats now. Each new chat then replaces the oldest. Saved notes and tasks remain.
            </p>
            {retention.error && <p className="mt-1 text-rose-600 dark:text-rose-400">Could not read chat retention.</p>}
            {setRetention.error && <p role="alert" className="mt-1 text-rose-600 dark:text-rose-400">Could not enable recent-chat retention.</p>}
            <button
              type="button"
              disabled={retention.isLoading || setRetention.isPending}
              onClick={() => setRetention.mutate(true)}
              className="mt-2 rounded bg-accent px-2 py-1 font-medium text-zinc-950 hover:bg-accent/90 disabled:opacity-50"
            >
              Enable recent-chat retention
            </button>
          </>
        )}
      </section>
    </div>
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
  activeTaskKey,
  onOpenTask,
}: {
  query: string;
  activeTaskKey: string | null;
  onOpenTask: (key: string, task?: TaskRow) => void;
}) {
  const tasks = useTasks("open");

  if (tasks.isLoading) return <SkeletonRows count={6} />;
  if (tasks.error) return <ErrorBanner error={tasks.error} />;

  const rows = tasks.data ?? [];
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
