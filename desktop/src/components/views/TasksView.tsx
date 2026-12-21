// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowSquareOut, CaretRight, Check, Files, Info, NotePencil, Plus, Tag, Trash } from "@phosphor-icons/react";
import { openUrl } from "@tauri-apps/plugin-opener";
import { useSetTaskStatus, useTaskDetail, useTaskNoteChange } from "../../hooks/useApi";
import { useCollapsedSet } from "../../hooks/useCollapsedSet";
import { useWideNav } from "../../hooks/useMediaQuery";
import {
  UNFILED_GROUP_KEY,
  useProjects,
  useSelectedGroup,
  useLetModelDecideProject,
  useSetTaskProject,
} from "../../hooks/useProjects";
import { ProjectBadge } from "../ui/ProjectBadge";
import { ErrorBanner } from "../ui/ErrorBanner";
import { HoverCard } from "../ui/HoverCard";
import { Highlight } from "../ui/Highlight";
import { Markdown } from "../ui/Markdown";
import { Select, type SelectOption } from "../ui/Select";
import { fuzzyFilter } from "../../lib/fuzzy";
import { describeSignals, priorityTone } from "../../lib/priority";
import {
  ADMINISTRATIVE_KEY,
  UNFILED_LABEL,
  groupTasksByProject,
  type ProjectGroup,
  type ProjectTaskRow,
} from "../../lib/projects";
import { connectorKey, connectorName } from "../../lib/sourceName";
import { firstSeenLabel, formatFull, parseIso, relativeToNow } from "../../lib/time";
import type { ChainMember, Evidence, TaskContext, TaskDetail, TaskReview, TaskRow } from "../../lib/types";

// Grouping is presentational only -- one query, sorted client-side into
// bands, not a second source of truth about what "needs a decision" means.
const DECIDE_LIKE = new Set(["decide", "reply"]);

interface NavProps {
  activeTaskKey?: string | null;
  onOpen?: (key: string, task?: TaskRow) => void;
}

function groupId(group: ProjectGroup): string {
  return group.projectKey ?? UNFILED_GROUP_KEY;
}

/** What a search matches against: what the task is, and the thread it came
 * from -- the same words the row shows, plus the author and the extractor's
 * one-line explanation, which the row does not. */
function searchText(task: TaskRow): string {
  const c = task.context;
  return [task.handle, task.title, c?.title, c?.snippet, c?.author, task.detail]
    .filter(Boolean)
    .join(" ");
}

/** Which collapsible sections of the nav are closed: tree projects by
 * project id, intent bands by `<project id>:<band>`. */
const COLLAPSED_SECTIONS_KEY = "cos.taskNav.collapsed";

type Band = "decide" | "review" | "rest" | "waiting";

const BANDS: { id: Band; title: string }[] = [
  { id: "decide", title: "Decision or reply" },
  { id: "review", title: "Review" },
  { id: "rest", title: "Do and follow up" },
  { id: "waiting", title: "Waiting or blocked" },
];

function bandOf(task: TaskRow): Band {
  if ((task.rank_penalty ?? 0) > 0) return "waiting";
  if (task.intent === "review") return "review";
  return DECIDE_LIKE.has(task.intent) ? "decide" : "rest";
}

type Sections = ReturnType<typeof useCollapsedSet>;

/** The open list, as the left navigation, banded by what each task asks of
 * you -- and every band can be folded away.
 *
 * Projects take one of two shapes, by the window's width (`useWideNav`):
 * - **wide**: a column of projects beside the selected project's tasks, the
 *   way Settings lists its sections. `App` widens the nav to fit.
 * - **narrow** (down to the 1024px window floor): a tree, each project a
 *   collapsible heading over its own bands.
 *
 * A single project still shows its ID. With a `query`, projects step aside and every open
 * task is searched at once, best match first.
 *
 * The active row expands in place. */
export function TaskGroups({
  tasks,
  activeTaskKey,
  onOpen,
  query = "",
}: { tasks: TaskRow[]; query?: string } & NavProps) {
  const projects = useProjects();
  const groups = groupTasksByProject(tasks, projects.data?.projects);
  const [stored, setStored] = useSelectedGroup();
  const wide = useWideNav();
  const sections = useCollapsedSet(COLLAPSED_SECTIONS_KEY);
  const tabRefs = useRef(new Map<string, HTMLButtonElement>());
  const panelId = useId();

  // When the active task changes from outside the list (a fallback after
  // Done, a fresh launch on a task elsewhere), show it: select its project
  // and open the project and band it sits in. A click inside the list needs
  // none of this -- the row clicked is already on screen.
  const activeGroup = groups.find((g) => g.tasks.some((t) => t.task_key === activeTaskKey));
  const activeTask = activeGroup?.tasks.find((t) => t.task_key === activeTaskKey);
  useEffect(() => {
    if (!activeGroup || !activeTask) return;
    const id = groupId(activeGroup);
    if (groups.length > 1 && id !== stored) setStored(id);
    sections.expand([id, `${id}:${bandOf(activeTask)}`]);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follow selection and moves, not manual navigation.
  }, [activeTaskKey, activeGroup?.projectKey]);

  if (query.trim()) {
    const hits = fuzzyFilter(
      [...tasks].sort((a, b) => b.priority - a.priority),
      query,
      searchText,
    );
    return hits.length === 0 ? (
      <p className="px-1 py-2 text-sm text-zinc-500 dark:text-ink-secondary">No open task matches.</p>
    ) : (
      <TaskGroup
        title={`${hits.length} matching`}
        tasks={hits}
        activeTaskKey={activeTaskKey}
        onOpen={onOpen}
      />
    );
  }

  const nav = { activeTaskKey, onOpen };

  if (groups.length <= 1 && !groups[0]?.projectKey) {
    return (
      <IntentBands
        tasks={tasks}
        scope={groups[0] ? groupId(groups[0]) : "all"}
        sections={sections}
        {...nav}
      />
    );
  }

  if (!wide || groups.length === 1) {
    return (
      <div className="space-y-3">
        {groups.map((group) => (
          <ProjectBranch key={groupId(group)} group={group} sections={sections} {...nav} />
        ))}
      </div>
    );
  }

  const selected = groups.find((g) => groupId(g) === stored) ?? groups[0];

  // Arrow keys move between projects, as in any tab list; Home/End jump.
  function onKeyDown(e: React.KeyboardEvent, index: number): void {
    const step =
      e.key === "ArrowDown" || e.key === "ArrowRight"
        ? 1
        : e.key === "ArrowUp" || e.key === "ArrowLeft"
          ? -1
          : 0;
    let next = -1;
    if (step !== 0) next = (index + step + groups.length) % groups.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = groups.length - 1;
    if (next < 0) return;
    e.preventDefault();
    setStored(groupId(groups[next]));
    tabRefs.current.get(groupId(groups[next]))?.focus();
  }

  return (
    // `min-h-full` plus a stretched column, so the divider runs to the bottom
    // of the pane rather than stopping under the last project.
    <div className="flex min-h-full gap-3">
      <div className="w-44 shrink-0 border-r border-zinc-200 dark:border-separator pr-2">
      <div
        role="tablist"
        aria-label="Projects"
        aria-orientation="vertical"
        className="sticky top-0 space-y-0.5"
      >
        {groups.map((group, index) => {
          const isSelected = group === selected;
          return (
            <button
              key={groupId(group)}
              ref={(el) => {
                if (el) tabRefs.current.set(groupId(group), el);
                else tabRefs.current.delete(groupId(group));
              }}
              type="button"
              role="tab"
              aria-selected={isSelected}
              aria-controls={panelId}
              tabIndex={isSelected ? 0 : -1}
              onClick={() => setStored(groupId(group))}
              onKeyDown={(e) => onKeyDown(e, index)}
              className={`flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-sm transition-colors ${
                isSelected
                  ? "bg-zinc-200 dark:bg-surface-hover dark:ring-1 dark:ring-inset dark:ring-control font-medium"
                  : "text-zinc-600 dark:text-ink-secondary hover:bg-zinc-200/60 dark:hover:bg-surface-hover"
              }`}
            >
              <ProjectLabel group={group} />
              <span className="shrink-0 text-xs font-normal tabular-nums text-zinc-500 dark:text-ink-secondary">
                {group.tasks.length}
              </span>
            </button>
          );
        })}
      </div>
      </div>

      <div id={panelId} role="tabpanel" aria-label={selected.title} className="flex-1 min-w-0">
        <IntentBands tasks={selected.tasks} scope={groupId(selected)} sections={sections} {...nav} />
      </div>
    </div>
  );
}

function ProjectLabel({ group }: { group: ProjectGroup }) {
  return (
    <span className="min-w-0 flex-1">
      <span className="block truncate">{group.title}</span>
      {group.handle && <ProjectBadge handle={group.handle} />}
    </span>
  );
}

/** One project in the narrow tree: a heading that folds the project's bands
 * away, and the bands beneath it. */
function ProjectBranch({
  group,
  sections,
  ...nav
}: { group: ProjectGroup; sections: Sections } & NavProps) {
  const id = groupId(group);
  const open = !sections.isCollapsed(id);
  const bodyId = useId();
  return (
    <section aria-label={group.title}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => sections.toggle(id)}
        className="flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-left text-sm font-medium border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised hover:bg-zinc-50 dark:hover:bg-surface-hover"
      >
        <CaretRight
          size={12}
          aria-hidden
          className={`shrink-0 text-zinc-500 dark:text-ink-secondary transition-transform ${open ? "rotate-90" : ""}`}
        />
        <ProjectLabel group={group} />
        <span className="shrink-0 text-xs font-normal tabular-nums text-zinc-500 dark:text-ink-secondary">
          {group.tasks.length}
        </span>
      </button>
      {open && (
        <div id={bodyId} className="mt-2 mb-1 pl-3">
          <IntentBands tasks={group.tasks} scope={id} sections={sections} {...nav} />
        </div>
      )}
    </section>
  );
}

/** The bands by what a task asks of you, each one collapsible. */
function IntentBands({
  tasks,
  scope,
  sections,
  ...nav
}: { tasks: TaskRow[]; scope: string; sections: Sections } & NavProps) {
  const sorted = [...tasks].sort((a, b) => b.priority - a.priority);
  return (
    <div className="space-y-3">
      {[...BANDS].sort((a, b) => {
        if (a.id === "waiting") return 1;
        if (b.id === "waiting") return -1;
        const score = (id: Band) => sorted.find((task) => bandOf(task) === id)?.priority ?? -1;
        return score(b.id) - score(a.id);
      }).map(({ id, title }) => {
        const rows = sorted.filter((t) => bandOf(t) === id);
        if (rows.length === 0) return null;
        const key = `${scope}:${id}`;
        return (
          <TaskGroup
            key={id}
            title={title}
            tasks={rows}
            collapse={{ open: !sections.isCollapsed(key), onToggle: () => sections.toggle(key) }}
            {...nav}
          />
        );
      })}
    </div>
  );
}

function TaskGroup({
  title,
  tasks,
  collapse,
  activeTaskKey,
  onOpen,
}: {
  title: string;
  tasks: TaskRow[];
  /** Draw the heading as a disclosure. Search results are not foldable. */
  collapse?: { open: boolean; onToggle: () => void };
} & NavProps) {
  const listId = useId();
  const open = collapse?.open ?? true;
  const heading = "text-xs font-medium uppercase tracking-wide text-zinc-500 dark:text-ink-secondary";
  return (
    <div>
      {collapse ? (
        <h3 className={`${heading} mb-1.5`}>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={listId}
            onClick={collapse.onToggle}
            className="flex w-full items-center gap-1.5 rounded px-2 py-1 text-left uppercase tracking-wide bg-zinc-200/40 dark:bg-surface-hover hover:bg-zinc-200/80 hover:text-zinc-800 dark:hover:bg-surface-hover dark:hover:text-ink-heading"
          >
            <CaretRight
              size={12}
              aria-hidden
              className={`shrink-0 transition-transform ${open ? "rotate-90" : ""}`}
            />
            <span className="flex-1 truncate">{title}</span>
            <span className="shrink-0 font-normal tabular-nums">{tasks.length}</span>
          </button>
        </h3>
      ) : (
        <h3 className={`${heading} mb-1.5`}>{title}</h3>
      )}
      {open && (
        <ul id={listId} className="space-y-0.5">
          {tasks.map((task) => (
            <TaskNavRow
              key={task.task_key}
              task={task}
              active={task.task_key === activeTaskKey}
              onOpen={onOpen}
            />
          ))}
        </ul>
      )}
    </div>
  );
}
/** One task in the nav: its title, context and the age of its earliest linked
 * source. The source date is an approximation of when the request began, so it
 * remains distinct from a due date or newer activity in the thread. */
function TaskNavRow({ task, active, onOpen }: { task: TaskRow; active: boolean } & Pick<NavProps, "onOpen">) {
  const detailsId = useId();
  // Reserve one gutter for the chevron across the header and expanded content.
  const inset = "pl-[1.625rem] pr-2";
  const ref = useRef<HTMLLIElement>(null);
  // Bring the row into view when it *becomes* active -- not on every mount.
  // Searching, clearing the search or switching project tabs remounts rows,
  // and scrolling on mount yanked the results down to the active task on the
  // first keystroke. `nearest`, so a row already on screen does not move;
  // `?.()` because jsdom has no `scrollIntoView`.
  const wasActive = useRef(active);
  useLayoutEffect(() => {
    if (active && !wasActive.current) ref.current?.scrollIntoView?.({ block: "nearest" });
    wasActive.current = active;
  }, [active]);

  return (
    <li ref={ref} className={active ? "rounded-md bg-zinc-200/70 dark:bg-surface-hover dark:ring-1 dark:ring-inset dark:ring-control" : undefined}>
      <button
        aria-expanded={active}
        aria-controls={active ? detailsId : undefined}
        type="button"
        onClick={() => onOpen?.(task.task_key, task)}
        aria-current={active ? "page" : undefined}
        className={`${inset} relative w-full text-left rounded-md py-1.5 transition-colors ${
          active ? "pb-2.5" : "hover:bg-zinc-200/60 dark:hover:bg-surface-hover"
        }`}
      >
        <span className={`flex min-w-0 items-start gap-1.5 ${active ? "mb-1.5" : ""}`}>
          <CaretRight size={12} aria-hidden className={`absolute left-2 top-2.5 transition-transform ${active ? "rotate-90" : ""}`} />
          {task.handle && (
            <span className="mt-0.5 shrink-0 rounded bg-zinc-200 px-1 font-mono text-xs text-zinc-700 dark:bg-surface-raised dark:text-ink-secondary">
              {task.handle}
            </span>
          )}
          <span className={`min-w-0 text-sm ${active ? "font-semibold break-words" : "truncate"}`}>
            <Highlight text={task.title} />
          </span>
          {task.has_review ? (
            <span
              className="mt-0.5 shrink-0 text-xs px-1.5 rounded bg-accent/15 dark:bg-surface-recessed text-accent-ink"
              title="Expand the task to read its review"
            >
              Reviewed
            </span>
          ) : null}
        </span>
        {task.context && (task.context.title || task.context.snippet) && (!active || task.context.snippet !== task.detail) && (
          <span className="flex mt-0.5">
            <ContextDetail context={task.context} />
          </span>
        )}
        <span className="block mt-0.5 text-xs text-zinc-500 dark:text-ink-secondary">
          {task.first_seen_at && Number.isFinite(parseIso(task.first_seen_at).getTime()) ? (
            <time
              dateTime={task.first_seen_at}
              title="Based on the earliest linked source."
            >
              {firstSeenLabel(task.first_seen_at)}
              {active && ` · ${formatFull(task.first_seen_at)}`}
            </time>
          ) : (
            <span title="No linked source has a usable date.">Age unknown</span>
          )}
        </span>
      </button>
      {active && (
        <section id={detailsId} aria-label="Active task" className={`${inset} pb-2`}>
          <TaskDetails task={task} />
        </section>
      )}
    </li>
  );
}

export function TaskDetails({ task }: { task: TaskRow }) {
  const detail = useTaskDetail(task.task_key);
  const setTaskStatus = useSetTaskStatus();
  return (
    <div className="border-t border-zinc-900/15 break-words text-xs dark:border-control">
      <div className="space-y-1.5 border-b border-inherit py-3 empty:hidden">
        {task.detail && (
          <p className="text-sm text-zinc-700 dark:text-ink-primary leading-snug">
            <Highlight text={task.detail} />
          </p>
        )}
        {detail.isLoading && <p className="text-zinc-500 dark:text-ink-secondary">Loading context...</p>}
        {detail.error && <ErrorBanner error={detail.error} />}
        {detail.data?.review && (
          <div className="overflow-x-auto"><CodeReview review={detail.data.review} /></div>
        )}
      </div>
      <aside
        aria-label="Task information"
        className="space-y-1.5 pt-2"
      >
        {task.status === "open" && <ProjectPicker task={task} />}
        <div aria-label="Task actions" role="group" className="flex items-center gap-2">
          <PriorityExplanation task={task} signals={detail.data?.signals ?? {}} chain={detail.data?.chain ?? null} />
          {task.intent && (
            <HoverCard
              key={task.task_key + "-tags"}
              title="Tags"
              width={220}
              trigger={(props) => (
                <button {...props} type="button" aria-label="Tags" className={TASK_ICON_BUTTON}>
                  <Tag aria-hidden="true" size={16} />
                </button>
              )}
            >
              <table aria-label="Tags" className="w-full text-left text-xs">
                <thead><tr className="text-zinc-600 dark:text-ink-secondary">
                  <th scope="col" className="px-3 py-1.5 font-medium">Tag</th>
                  <th scope="col" className="px-3 py-1.5 font-medium">Value</th>
                </tr></thead>
                <tbody><tr className="border-t border-zinc-200 dark:border-separator">
                  <th scope="row" className="px-3 py-1.5 font-medium">Intent</th>
                  <td className="px-3 py-1.5">{humanizeIntent(task.intent)}</td>
                </tr></tbody>
              </table>
            </HoverCard>
          )}
          <EvidenceList key={`sources-${task.task_key}`} evidence={detail.data?.evidence} failed={detail.isError} />
          <TaskNotes key={task.task_key} taskKey={task.task_key} detail={detail.data} />
          {task.status === "open" && (
            <button
              type="button"
              aria-label="Done"
              title="Done"
              disabled={setTaskStatus.isPending}
              onClick={() => setTaskStatus.mutate({ key: task.task_key, status: "done" })}
              className={`${TASK_ICON_BUTTON} ml-auto text-task-done disabled:opacity-50`}
            >
              <Check aria-hidden="true" size={20} weight="bold" />
            </button>
          )}
        </div>
      </aside>
    </div>
  );
}

type Note = NonNullable<TaskDetail["notes"]>[number];

function NoteSource({ reference, evidence }: { reference: string; evidence: Evidence[] }) {
  const key = reference.replace(/^user \(based on (.*)\)$/, "$1");
  const item = evidence.find(entry => entry.item_key === key);
  const source = item?.source || key.split(":", 1)[0];
  const name = connectorName(source);
  const label = connectorKey(source) === "outlook_mail" ? "Outlook"
    : source === "chat" ? "Chat"
    : source === "task" ? "Task"
    : source === "user" ? "You"
    : name === source ? "Saved item" : name;
  return (
    <span>
      {key !== reference ? " · Edited by you · " : " · "}
      {item?.url ? (
        <button type="button" onClick={() => void openUrl(item.url)} className="text-accent-ink hover:underline">
          {label} <ArrowSquareOut aria-hidden="true" size={11} className="inline" />
        </button>
      ) : label}
    </span>
  );
}

function TaskNotes({ taskKey, detail }: { taskKey: string; detail?: TaskDetail }) {
  const notes = detail?.notes ?? [];
  const ready = !!detail;
  const [draft, setDraft] = useState<{
    note?: Note;
    content: string;
    deleting?: boolean;
  } | null>(null);
  const save = useTaskNoteChange(taskKey);
  function cancel() {
    setDraft(null);
    save.reset();
  }
  function submit() {
    if (!draft || save.isPending) return;
    const content = draft.content.trim();
    const note = draft.note;
    const done = { onSuccess: cancel };
    if (!note) {
      save.mutate({ action: "create", content }, done);
    } else if (draft.deleting) {
      save.mutate({ action: "delete", id: note.id, updated_at: note.updated_at }, done);
    } else {
      save.mutate({ action: "edit", update: { id: note.id, updated_at: note.updated_at, content } }, done);
    }
  }
  const unchanged = !draft?.content.trim() || draft.content.trim() === draft.note?.content;
  const editor = draft && (
    <div className="space-y-2 text-sm">
      {draft.deleting ? (
        <p className="font-medium">
          {draft.note?.scope === "project" ? "Delete this shared note from all tasks in this project?"
            : draft.note?.scope === "personal" ? "Delete this personal note from all tasks?"
            : "Delete this note from this task?"}
        </p>
      ) : (
        <textarea autoFocus aria-label="Note text" rows={4} maxLength={1200}
          placeholder="Add a comment to this task"
          className="w-full rounded-md border border-zinc-300 bg-transparent p-2 dark:border-control"
          readOnly={save.isPending} value={draft.content}
          onChange={event => setDraft({ ...draft, content: event.target.value })} />
      )}
      {save.error && <ErrorBanner error={save.error} />}
      <div className="flex justify-end gap-4">
        <button type="button" autoFocus={draft.deleting} disabled={save.isPending} onClick={cancel}>Cancel</button>
        {/* Disabling the focused button while saving dismisses the popover. */}
        <button type="button" className="font-semibold disabled:opacity-50"
          disabled={!draft.deleting && !save.isPending && unchanged}
          aria-disabled={save.isPending || undefined} onClick={submit}>
          {draft.deleting ? (save.isPending ? "Deleting…" : "Delete") : (save.isPending ? "Saving…" : "Save")}
        </button>
      </div>
    </div>
  );
  return (
    <HoverCard
      title="Notes"
      width={440}
      stickyOnClick
      trigger={(props) => (
        <button {...props} type="button" disabled={!ready} className={`${TASK_ICON_BUTTON} gap-1 px-1.5 disabled:opacity-50`}>
          <NotePencil aria-hidden="true" size={16} />
          {ready ? `Notes (${notes.length})` : "Notes"}
        </button>
      )}
    >
      <div className="border-b border-zinc-200 px-3 py-2 dark:border-separator">
        {draft && !draft.note ? editor : (
          <div className="flex items-center justify-between gap-2 text-sm">
            {notes.length === 0 && <span>No saved notes yet.</span>}
            <button type="button" disabled={!!draft} onClick={() => setDraft({ content: "" })}
              className="ml-auto inline-flex items-center gap-1 text-accent-ink hover:underline disabled:opacity-50">
              <Plus size={15} aria-hidden="true" /> Add comment
            </button>
          </div>
        )}
      </div>
      <ul className="divide-y divide-zinc-200 px-3 dark:divide-separator">
        {notes.map(note => (
          <li key={note.id} className="space-y-1.5 py-2.5 text-sm">
            <p className="break-words text-xs text-zinc-600 dark:text-ink-secondary">
              <strong className="capitalize">{note.scope} · {note.topic.replaceAll("_", " ")}</strong>
              {" · "}<time dateTime={note.source_at}>{formatFull(note.source_at)}</time>
              {note.source_ref && <NoteSource reference={note.source_ref} evidence={detail?.evidence ?? []} />}
            </p>
            {draft?.note?.id === note.id && !draft.deleting ? editor : (
              <div className="flex items-start gap-1">
                <button type="button" className="flex min-w-0 flex-1 items-start justify-between gap-3 whitespace-pre-wrap [overflow-wrap:anywhere] text-left hover:underline"
                  disabled={!!draft} onClick={() => setDraft({ note, content: note.content })}>
                  {note.content}
                  <NotePencil size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
                </button>
                <button type="button" className={TASK_ICON_BUTTON} disabled={!!draft}
                  aria-label={`Delete ${note.scope} note`} title="Delete note"
                  onClick={() => setDraft({ note, content: note.content, deleting: true })}>
                  <Trash size={16} aria-hidden="true" />
                </button>
              </div>
            )}
            {draft?.note?.id === note.id && draft.deleting && editor}
          </li>
        ))}
      </ul>
    </HoverCard>
  );
}

/** Sentinel option value for "hand it back to the model". Never a real
 * `project_key`: those are slugs, which cannot contain a colon. */
const MODEL_DECIDES = ":model";
const UNFILED = ":unfiled";
const TASK_ICON_BUTTON =
  "inline-flex h-7 min-w-7 items-center justify-center rounded hover:bg-zinc-300/70 dark:hover:bg-surface-raised";

/** Everything both move controls share: the choices, and what choosing does.
 *
 * Unfiled is a distinct explicit move that locks the absence of a project.
 * "Let the model decide" releases the lock, so the next sync may classify it. */
function useProjectChoice(task: TaskRow) {
  const row = task as ProjectTaskRow;
  const projects = useProjects();
  const setProject = useSetTaskProject();
  const letModelDecide = useLetModelDecideProject();
  const current = row.project_key ?? null;
  const locked = Boolean(row.project_locked);

  const list = projects.data?.projects ?? [];
  const user = list.filter((p) => p.project_key !== ADMINISTRATIVE_KEY);
  const admin = list.find((p) => p.project_key === ADMINISTRATIVE_KEY);
  const options: SelectOption[] = [
    ...user.map((p) => ({ value: p.project_key, label: p.name })),
    ...(admin
      ? [{ value: admin.project_key, label: admin.name, dividedAbove: user.length > 0 }]
      : []),
    {
      value: UNFILED,
      label: UNFILED_LABEL,
      dividedAbove: list.length > 0,
    },
    {
      value: MODEL_DECIDES,
      label: "Let the model decide",
      dividedAbove: false,
    },
  ];
  const currentName =
    current === null
      ? UNFILED_LABEL
      : (list.find((p) => p.project_key === current)?.name ?? current);

  function choose(next: string): void {
    if (next === MODEL_DECIDES) {
      if (!locked) return;
      letModelDecide.mutate(task.task_key);
      return;
    }
    if (next === UNFILED) {
      if (current === null && locked) return;
      setProject.mutate({ taskKey: task.task_key, projectKey: null });
      return;
    }
    if (next === current && locked) return;
    setProject.mutate(
      { taskKey: task.task_key, projectKey: next }
    );
  }

  return {
    options,
    current,
    currentName,
    locked,
    choose,
    busy: setProject.isPending || letModelDecide.isPending || projects.isLoading,
    error: setProject.error ?? letModelDecide.error,
  };
}

/** The expanded row's Project control: which project the task is in, who put
 * it there, and the menu to move it. */
function ProjectPicker({ task }: { task: TaskRow }) {
  const choice = useProjectChoice(task);
  const state =
    choice.current === null
      ? choice.locked
        ? "Unfiled by you. Future syncs leave it here."
        : "Unfiled. The model can choose a project on the next sync."
      : choice.locked
        ? "Set by you. Future syncs leave it here."
        : "Assigned automatically. The model can update this on the next sync.";

  return (
    <div onClick={(e) => e.stopPropagation()}>
      <div className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-2">
        <div className="flex items-center gap-1">
          <span className="font-semibold">Project</span>
          <HoverCard
            title="Project information"
            width={240}
            trigger={(props) => (
              <button {...props} type="button" aria-label="Project information" className={TASK_ICON_BUTTON}>
                <Info aria-hidden="true" size={14} />
              </button>
            )}
          >
            <p className="px-3 py-2 text-xs">{state}</p>
          </HoverCard>
        </div>
        <Select
          value={choice.locked ? choice.current ?? "" : MODEL_DECIDES}
          options={choice.options}
          onChange={choice.choose}
          disabled={choice.busy}
          ariaLabel="Project"
          bordered
          display={<span className="truncate font-medium">{choice.currentName}</span>}
          className="w-full max-w-full justify-between text-zinc-700 dark:text-ink-primary"
        />
      </div>
      {choice.error && (
        <div className="mt-1.5">
          <ErrorBanner error={choice.error} />
        </div>
      )}
    </div>
  );
}

/** The review the pipeline wrote after reading the pull request's diff.
 *
 * Rendered in full rather than summarised behind a "read more". A review the
 * user has to click to see is one they will read on GitHub instead, which is
 * the trip this feature exists to save -- and the cost, that a long review
 * pushes the evidence list below the fold, lands on the one row the user
 * deliberately expanded rather than on the list.
 *
 * `Markdown` and not raw text: the model writes markdown whether it is parsed
 * or not. It is also the right *safety* choice here and not only a cosmetic
 * one -- a diff is attacker-influenceable text (anyone can open a pull request
 * against a watched public repo), and `Markdown` renders through React's
 * restricted element set rather than `dangerouslySetInnerHTML`.
 */
function CodeReview({ review }: { review: TaskReview }) {
  const pr = `${review.repo}#${review.number}`;
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline gap-2 flex-wrap">
        <span className="text-zinc-400 dark:text-ink-secondary shrink-0 font-mono text-[10px] uppercase tracking-wide">
          Code review
        </span>
        {review.url ? (
          // Safe for the same reason EvidenceList's link is: the window's only
          // opener grant is `opener:default`, whose scheme set is mailto/tel/
          // http/https.
          <button
            onClick={() => void openUrl(review.url)}
            className="text-accent-ink hover:underline flex items-center gap-1 shrink-0"
          >
            {pr}
            <ArrowSquareOut size={10} className="shrink-0" />
          </button>
        ) : (
          <span className="text-zinc-600 dark:text-ink-secondary shrink-0">{pr}</span>
        )}
        <span className="text-zinc-500 dark:text-ink-secondary">
          {review.files} file{review.files === 1 ? "" : "s"} · +{review.additions} −
          {review.deletions}
        </span>
        <span className="text-zinc-400 dark:text-ink-secondary ml-auto shrink-0">
          {relativeToNow(review.updated_at)}
        </span>
      </div>

      {/* Not a footnote. A review of part of a change, presented as a review
          of the change, is the failure this counter exists to prevent -- so
          it is stated above the review rather than under it. */}
      {review.files_omitted > 0 && (
        <p className="text-warn">
          {review.files_omitted} further changed file
          {review.files_omitted === 1 ? " was" : "s were"} too large to review.
        </p>
      )}

      <div className="text-zinc-700 dark:text-ink-secondary">
        <Markdown text={review.review_md} />
      </div>
    </div>
  );
}

/** Which thread, and enough of what was said to recognise it — the row's third
 * line, with nothing else on it.
 *
 * `truncate` and not `line-clamp-2`: a snippet is a few hundred characters and
 * would wrap to four or five lines given the chance, and every row in the list
 * paying for one row's long message is the thing the fixed row height buys.
 *
 * `flex-1 min-w-0` because it is now the content half of a two-column line
 * rather than a block spanning the row: without `min-w-0` a flex item refuses
 * to shrink below its content, and `truncate` would have nothing to truncate
 * against — the line would simply widen and take the whole list's horizontal
 * scrollbar with it.
 *
 * The vertical gap belongs to the wrapper that supplies the gutter, not here,
 * for the same reason it does on line two. */
export function ContextDetail({ context }: { context: TaskContext }) {
  return (
    <div className="flex-1 min-w-0 text-xs text-zinc-500 dark:text-ink-secondary truncate">
      <Highlight text={context.title} />
      {context.snippet && (
        <span className="text-zinc-400 dark:text-ink-secondary">
          {" — "}
          <Highlight text={context.snippet} />
        </span>
      )}
    </div>
  );
}

/** Why this number, in the app's own terms. The signals are computed in the
 * connectors from source data -- never asked of a model -- so naming them is
 * an explanation rather than a story about one. */
function PriorityExplanation({ task, signals, chain }: {
  task: TaskRow;
  signals: Record<string, unknown>;
  chain: ChainMember | null;
}) {
  const { priority } = task;
  const penalty = task.rank_penalty ?? 0;
  const beforeAI = task.rank_baseline == null ? null : Math.max(1, task.rank_baseline - penalty);
  const adjustment = beforeAI == null || (!task.rank_rationale && task.agent_priority === beforeAI)
    ? null : task.agent_priority - beforeAI;

  const reasons = describeSignals(signals, chain);
  return (
    <HoverCard
      title="Priority"
      width={280}
      trigger={(props) => (
        <button {...props} type="button" aria-label={`Priority ${priority} of 99`} className={`${TASK_ICON_BUTTON} font-semibold tabular-nums ${priorityTone(priority)}`}>
          {priority}
        </button>
      )}
    >
      <div className="space-y-1 px-3 py-2 text-xs leading-relaxed">
        <section aria-label="Priority breakdown" className="space-y-1">
          <h3 className="font-semibold">Priority {task.priority} of 99</h3>
          {task.rank_baseline != null && (
            <p className="text-zinc-600 dark:text-ink-secondary">
              Baseline {task.rank_baseline}
              {penalty > 0 ? ` − ${penalty} ${penalty === 25 ? "blocked" : "waiting"}` : ""}
              {adjustment != null ? ` · AI adjustment ${adjustment >= 0 ? "+" : ""}${adjustment}` : ""}
            </p>
          )}
          {task.priority_locked ? <p>Priority set by you.</p> : null}
          {task.rank_rationale && <p className="text-sm leading-relaxed">{task.rank_rationale}</p>}
        </section>
        {reasons.length > 0 && <ul className="list-disc pl-4">
          {reasons.map((reason) => <li key={reason}>{reason}</li>)}
        </ul>}
      </div>
    </HoverCard>
  );
}

function sourceTime(item: Evidence): number {
  const timestamp = item.occurs_at ? Date.parse(item.occurs_at) : NaN;
  return Number.isFinite(timestamp) ? timestamp : Infinity;
}

function EvidenceList({ evidence, failed }: { evidence?: Evidence[]; failed: boolean }) {
  return (
    <HoverCard
      title="Sources"
      width={440}
      heightRatio={0.45}
      stickyOnClick
      trigger={(props) => (
        <button {...props} type="button" aria-label={evidence ? `Sources (${evidence.length})` : "Sources"} className={TASK_ICON_BUTTON}>
          <Files aria-hidden="true" size={17} />
        </button>
      )}
    >
      {!evidence ? (
        <p className="px-3 py-2 text-xs">{failed ? "Could not load sources." : "Loading sources…"}</p>
      ) : evidence.length === 0 ? (
        <p className="px-3 py-2 text-xs">No source items are linked to this task.</p>
      ) : (
        <table aria-label="Sources" className="w-full table-fixed text-left text-xs leading-relaxed">
          <colgroup><col className="w-3/5" /><col /></colgroup>
          <thead className="sticky top-0 bg-white dark:bg-surface-raised text-zinc-600 dark:text-ink-secondary">
            <tr>{["Item", "Source details"].map((label) => (
              <th key={label} scope="col" className="px-2 py-1.5 font-medium">{label}</th>
            ))}</tr>
          </thead>
          <tbody>
            {[...evidence].sort((a, b) => sourceTime(a) - sourceTime(b)).map((item) => (
              <tr key={item.item_key} className="border-t border-zinc-200 dark:border-separator align-top">
                <td className="px-2 py-1.5 [overflow-wrap:anywhere]">
                  {item.url ? (
                    // Keep external navigation behind Tauri's restricted opener grant.
                    <button type="button" onClick={() => void openUrl(item.url)} className="max-w-full text-left text-accent-ink hover:underline">
                      <Highlight text={item.title || item.url} /> <ArrowSquareOut aria-hidden="true" size={11} className="inline" />
                    </button>
                  ) : <Highlight text={item.title} />}
                </td>
                <td className="px-2 py-1.5 [overflow-wrap:anywhere]">
                  <span className="block font-medium">{item.source.replace(/_/g, " ")}</span>
                  {item.author && <span className="block"><Highlight text={item.author} /></span>}
                  {item.occurs_at && Number.isFinite(sourceTime(item)) && <time className="block text-zinc-600 dark:text-ink-secondary" dateTime={item.occurs_at}>{formatFull(item.occurs_at)}</time>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </HoverCard>
  );
}

export function humanizeIntent(intent: string): string {
  return intent.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}
