// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { ChatView } from "./ChatView";
import { setDemoMode } from "../../hooks/useDemoMode";
import { keys } from "../../hooks/useApi";
import { api } from "../../lib/api";
import type { CalendarEvent, ChatReply, TaskRow } from "../../lib/types";
import { recordTaskSelection, resetTaskSelectionsForTests } from "../../hooks/useTaskSelections";
import { snapshotTask } from "../../lib/upNext";

/**
 * #109 deletes `NextUpCard` outright and gives `ChatView` a `focusTaskKey`
 * prop in its place (`onShowCalendar` goes with it). This file used to assert
 * the wiring between `NextUpCard` and `ChatPanel` -- that moved to
 * `App.test.tsx`, where the card that sets the star and the panel that reads
 * it both now live as siblings under `App`.
 *
 * What is left here is "the header has nothing left to show" (AC5) and "the
 * prop ChatView was given reaches ChatPanel unchanged".
 *
 * AC5's red-first trap, and why the `api.calendarEvents` stub below outlives
 * the card: this file used to `vi.mock("../NextUpCard", ...)` with a stub that
 * renders `null`. Keeping that mock would have made the AC5 assertion pass
 * before a single line of #109 existed -- the mock, not the deletion, would be
 * what made the title absent. So the mock was dropped while the card still
 * existed, which meant the real one mounted and its `useCalendarEvents(1)` hit
 * `api.calendarEvents` for real; this file had stubbed only `api.tasks`, so
 * that stub was added. The card is gone now and nothing in `ChatView`'s subtree
 * calls either endpoint, but both stubs and the `EVENTS` fixture stay: they are
 * what makes AC5's "no countdown" half prove an absence rather than assert one
 * against data that was never there.
 */
const rec = vi.hoisted(() => ({
  chat: [] as Array<{ focusTaskKey: string | null }>,
}));

/**
 * #112's restructuring lifts `live` / `sending` / `error` state out of
 * `ChatPanel` and into `ChatView` (AGENTS.md task brief for this checkpoint).
 * The exact prop names are not nailed down anywhere else, so this fake picks
 * a concrete, reasonable shape -- `live`/`setLive`/`sending`/`setSending` --
 * and T-16 below exercises it. Both existing cases above still only read
 * `focusTaskKey` off the recorded props, so widening this mock does not
 * disturb them.
 *
 * The fake intentionally does what a real reduced `ChatPanel` must: render a
 * composer, and on send push an optimistic user message through the lifted
 * setter before `api.chat` resolves, then append the reply. If `ChatView`
 * does not yet pass `setLive`/`setSending` down (it does not, today), the
 * optional calls below become no-ops and T-16 fails by timing out on
 * `findByText`, which is the correct failure mode for "not wired yet".
 */
vi.mock("../ChatPanel", () => ({
  ChatPanel: (props: {
    focusTaskKey: string | null;
    live?: Array<{ id: string; role: string; text: string }>;
    setLive?: (
      updater: (
        prev: Array<{ id: string; role: string; text: string }>,
      ) => Array<{ id: string; role: string; text: string }>,
    ) => void;
    sending?: boolean;
    setSending?: (value: boolean) => void;
  }) => {
    rec.chat.push(props);
    const { setLive, setSending } = props;

    function onSend(text: string): void {
      setLive?.((prev) => [...prev, { id: "live-user", role: "user", text }]);
      setSending?.(true);
      void api
        .chat(text, "t1", { focusTaskKey: props.focusTaskKey })
        .then((reply) => {
          setLive?.((prev) => [
            ...prev,
            { id: "live-assistant", role: "assistant", text: reply.text },
          ]);
        })
        .finally(() => setSending?.(false));
    }

    return <FakeComposer onSend={onSend} />;
  },
}));

function FakeComposer({ onSend }: { onSend: (text: string) => void }) {
  return (
    <input
      placeholder="fake-composer"
      onKeyDown={(e) => {
        if (e.key === "Enter") onSend((e.target as HTMLInputElement).value);
      }}
    />
  );
}

// Neither is part of what this file checks, and both reach for the network.
vi.mock("../ResyncButton", () => ({ ResyncButton: () => null }));
vi.mock("../SyncStatusLine", () => ({ SyncStatusLine: () => null }));
// There is no `../AgentActivity` to mock: #112 deleted it. The mock had to go
// in the same commit as the module -- vitest cannot resolve a factory for a
// path that does not exist, so leaving it would fail every test in this file
// for a reason unrelated to any of them.
// Same reason as the two above: it mounts `useModels`/`useUsage` and would
// render a skeleton here, which carries no landmark. The stub keeps the
// landmark so ORDER can be asserted -- which is all this file claims about
// it. What the real panel renders is `WorkerEndpoints.test.tsx`'s business.
vi.mock("../hero/WorkerEndpoints", () => ({
  WorkerEndpoints: () => <section aria-label="Worker Endpoints" />,
}));
// The details card's Project picker reads the projects list; not under test.
vi.mock("../../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/projects")>();
  return { ...actual, listProjects: vi.fn(() => new Promise(() => {})) };
});

vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  // `chatSession` and `activity` joined this list with #112: `ChatView` now
  // owns the stream, so it reaches both endpoints itself. Unmocked they fail
  // for real, and an errored activity query renders a banner *instead of* the
  // stream -- which would make every assertion below fail on the environment
  // rather than on the behaviour.
  return {
    ...actual,
    api: {
      ...actual.api,
      tasks: vi.fn(),
      calendarEvents: vi.fn(),
      chatSession: vi.fn(),
      // The details card loads the task's evidence; it hangs, which is all
      // these cases need.
      task: vi.fn(() => new Promise(() => {})),
      chatSessions: vi.fn(),
      activity: vi.fn(),
    },
  };
});

function task(key: string, priority: number, title: string): TaskRow {
  return {
    task_key: key,
    priority,
    status: "open",
    // Kept populated rather than left off: these rows are seeded into the
    // `tasks("open")` cache that `App` and the right pane also read, and every
    // renderer of a `TaskRow` calls `humanizeIntent(task.intent)`
    // unconditionally -- an undefined intent is a TypeError there, not a
    // useful assertion failure.
    intent: "review",
    title,
    context: null,
    detail: "",
    rank_rationale: "",
  } as unknown as TaskRow;
}

const TASKS = [task("k-low", 10, "Low Priority Task"), task("k-high", 90, "High Priority Task")];

// One upcoming event, so the "no countdown" half of AC5 has something to
// actually prove absent. A `calendarEvents: []` fixture would make that half
// pass whether or not the card was ever actually removed.
const SOON = new Date(Date.now() + 15 * 60_000).toISOString();
const EVENTS: CalendarEvent[] = [
  {
    event_id: "evt-1",
    subject: "Standup",
    starts_at: SOON,
    ends_at: null,
    location: "",
    attendees: [],
    is_all_day: false,
    you_organize_it: false,
    in_briefing_window: false,
    is_cancelled: false,
    conflicts_with: [],
  } as unknown as CalendarEvent,
];

function renderView(
  focusTaskKey: string | null = null,
  seed: Array<[readonly unknown[], unknown]> = [],
  overrides: Partial<{
    currentTaskKey: string | null;
  }> = {},
  extra: {
    threadId?: string | null;
    draftSince?: string | null;
  } = {},
) {
  return renderWithClient(
    <ChatView
      threadId={extra.threadId === undefined ? "t1" : extra.threadId}
      draftSince={extra.draftSince ?? null}
      onThreadStarted={() => {}}
      prefill=""
      onPrefillConsumed={() => {}}
      focusTaskKey={focusTaskKey}
      currentTaskKey={null}
      {...overrides}
    />,
    seed as Array<[never, unknown]>,
  );
}

const lastChat = () => rec.chat[rec.chat.length - 1];

beforeEach(() => {
  rec.chat.length = 0;
  vi.mocked(api.tasks).mockResolvedValue(TASKS);
  vi.mocked(api.calendarEvents).mockResolvedValue(EVENTS);
  vi.mocked(api.chatSession).mockResolvedValue({
    session: {
      thread_id: "t1",
      title: "",
      title_locked: false,
      created_at: "2026-10-07T08:00:00Z",
      updated_at: "2026-10-07T08:00:00Z",
    },
    turns: [],
    pending_proposals: [],
  } as unknown as Awaited<ReturnType<typeof api.chatSession>>);
  vi.mocked(api.activity).mockResolvedValue([]);
  vi.mocked(api.chatSessions).mockResolvedValue([]);
  window.localStorage.clear();
  resetTaskSelectionsForTests();
});

describe("the active task's details lead its chat; nothing sits above the stream", () => {
  // The Next Up card is gone: the task is chosen in the left nav, and its
  // details are the chat's first block, in both demo modes.
  function boundTo(taskKey: string | null) {
    vi.mocked(api.chatSession).mockResolvedValue({
      session: {
        thread_id: "t1",
        title: "",
        title_locked: false,
        task_key: taskKey,
        created_at: "2026-10-07T08:00:00Z",
        updated_at: "2026-10-07T08:00:00Z",
      },
      turns: [],
      pending_proposals: [],
    } as unknown as Awaited<ReturnType<typeof api.chatSession>>);
  }

  it("shows the task's details as the stream's first block", async () => {
      boundTo("k-high");
      {
        const { container } = renderView(
          null,
          [
            [keys.tasks("open"), TASKS],
            [["calendar", 1], EVENTS],
          ],
          { currentTaskKey: "k-high" },
        );
        const task = await screen.findByRole("region", { name: "Active task" });
        expect(task.textContent).toContain("High Priority Task");

        const stream = container.querySelector('[data-pane="stream"]')!;
        expect(stream.contains(task)).toBe(true);
        const first = stream.querySelector("[data-stream-entry]")!;
        expect(first.getAttribute("data-stream-entry")).toBe("task-details");
        // Once: no header card repeating it above the stream.
        expect(screen.getAllByText("High Priority Task")).toHaveLength(1);
      }
    });

  it("leaves the details and the next event out of the stream in demo mode", async () => {
    boundTo("k-high");
    setDemoMode(true);
    try {
      const { container } = renderView(
        null,
        [
          [keys.tasks("open"), TASKS],
          [["calendar", 1], EVENTS],
        ],
        { currentTaskKey: "k-high" },
      );
      await screen.findByRole("region", { name: "Worker Endpoints" });
      await waitFor(() => expect(api.chatSession).toHaveBeenCalled());
      await new Promise((r) => setTimeout(r, 50));
      expect(screen.queryByRole("region", { name: "Active task" })).toBeNull();
      expect(screen.queryByRole("region", { name: "Next event" })).toBeNull();
      expect(container.querySelector('[data-stream-entry="next-event"]')).toBeNull();
    } finally {
      setDemoMode(false);
    }
  });

  it("shows the selected task in an unbound saved conversation", async () => {
    boundTo(null);
    renderView(
      null,
      [[keys.tasks("open"), TASKS]],
      { currentTaskKey: "k-high" },
    );

    const task = await screen.findByRole("region", { name: "Active task" });
    expect(task.textContent).toContain("High Priority Task");
  });

  // The review finding this pins: the task and calendar caches are usually
  // warm, so without the hold-back the cards would render while the history
  // is still in flight -- hiding the skeleton and then having the
  // conversation arrive around them.
  it("holds the state blocks back while the conversation is still loading", async () => {
    vi.mocked(api.chatSession).mockReturnValue(new Promise(() => {}));
    setDemoMode(true);
    try {
      renderView(
        null,
        [
          [keys.tasks("open"), TASKS],
          [["calendar", 1], EVENTS],
        ],
        { currentTaskKey: "k-high" },
      );
      await screen.findByRole("region", { name: "Worker Endpoints" });

      expect(screen.queryByRole("region", { name: "Active task" })).toBeNull();
      expect(screen.queryByRole("region", { name: "Next event" })).toBeNull();
    } finally {
      setDemoMode(false);
    }
  });

  it("a draft shows the active task's details too, before anything is sent", async () => {
    renderView(null, [[keys.tasks("open"), TASKS]], { currentTaskKey: "k-low" }, { threadId: null });
    const task = await screen.findByRole("region", { name: "Active task" });
    expect(task.textContent).toContain("Low Priority Task");
  });
});
describe("the task key ChatView was handed", () => {
  it("forwards the focusTaskKey prop unchanged to ChatPanel", () => {
    renderView("k-whatever-the-caller-decided");

    expect(lastChat().focusTaskKey).toBe("k-whatever-the-caller-decided");
  });
});

describe("star notifications and drafts", () => {
  // Screenshot finding: a star made for one task appeared in every chat
  // started before it. A notification belongs to the chat about its task.
  it("shows only the star notifications for the task this chat is about", async () => {
    recordTaskSelection(snapshotTask(TASKS[1]), new Date("2026-10-07T09:00:00Z"));
    recordTaskSelection(snapshotTask(TASKS[0]), new Date("2026-10-07T09:05:00Z"));
    vi.mocked(api.chatSession).mockResolvedValue({
      session: {
        thread_id: "t1",
        title: "",
        title_locked: false,
        task_key: "k-high",
        created_at: "2026-10-07T08:00:00Z",
        updated_at: "2026-10-07T08:00:00Z",
      },
      turns: [],
      pending_proposals: [],
    } as unknown as Awaited<ReturnType<typeof api.chatSession>>);
    // The star is elsewhere: what decides is the task the chat is bound to.
    const { container } = renderView(null, [], { currentTaskKey: "k-low" });

    await waitFor(() =>
      expect(container.querySelectorAll('[data-stream-entry="task-selected"]')).toHaveLength(1),
    );
    const note = container.querySelector('[data-stream-entry="task-selected"]')!;
    expect(note.textContent).toContain("High Priority Task");
  });

  // Found by the click-through on the re-architecture: a chat about no task
  // fell back to the star and so showed every star made since it began.
  it("a chat about no task shows no star notifications at all", async () => {
    recordTaskSelection(snapshotTask(TASKS[1]), new Date("2026-10-07T09:00:00Z"));
    const { container } = renderView(null, [], { currentTaskKey: "k-high" });

    await waitFor(() => expect(container.querySelector('[data-pane="stream"]')).not.toBeNull());
    await act(async () => {});
    expect(container.querySelectorAll('[data-stream-entry="task-selected"]')).toHaveLength(0);
  });
  it("every chat shows only the latest sync run; a star stays with its own task's chat", async () => {
    const run = (id: string, at: string) => ({
      kind: "sync",
      id,
      started_at: at,
      duration_ms: 1000,
      thread_id: "",
      stages: [
        {
          stage: "rank", seq: 6, started_at: at, duration_ms: 100,
          items_in: 3, items_out: 3, tag: "", model: "", placement: "cloud", calls: 0,
          outcome: "ok", error: "", detail: {}, cached_input_tokens: 0, input_tokens: 0,
          output_tokens: 0, default_used: false,
        },
      ],
    });
    // Newest first, as `/activity` answers. Both predate the draft: runs are
    // not clamped to when a chat began, so reopening one keeps the latest.
    vi.mocked(api.activity).mockResolvedValue([
      run("run-new", "2026-10-07T08:00:00Z"),
      run("run-old", "2026-10-07T07:00:00Z"),
    ] as never);
    // A star for another task: it belongs to that task's chat, not here.
    recordTaskSelection(snapshotTask(TASKS[0]), new Date("2026-10-07T09:00:00Z"));
    const { container } = renderView(
      null,
      [],
      { currentTaskKey: "k-high" },
      { threadId: null, draftSince: "2026-10-07T10:00:00Z" },
    );

    await screen.findByRole("region", { name: "Active task" });
    await waitFor(() =>
      expect(container.querySelectorAll('[data-stream-entry="activity"]')).toHaveLength(1),
    );
    const kinds = Array.from(container.querySelectorAll("[data-stream-entry]")).map((el) =>
      el.getAttribute("data-stream-entry"),
    );
    expect(kinds).toEqual(["task-details", "activity"]);
  });
});

describe("T-1: the agent-activity band is gone, not relocated", () => {
  it("renders no 'Agent Activity' region", () => {
    renderView();

    expect(screen.queryByRole("region", { name: "Agent Activity" })).toBeNull();
  });

  it("ChatView.tsx's source text never mentions AgentActivity", () => {
    // `node:fs` is not available here (see App.test.tsx's AC16 guard for the
    // same reasoning): `@types/node` is absent and `npm run build` runs `tsc`
    // over `src`, so a Node import would break the build rather than the
    // test. `import.meta.glob` reads the source at transform time instead.
    const sources = import.meta.glob("./ChatView.tsx", {
      query: "?raw",
      import: "default",
      eager: true,
    }) as Record<string, string>;

    const [source] = Object.values(sources);
    expect(source).toBeTruthy();
    expect(source).not.toMatch(/AgentActivity/);
  });
});

describe("T-2: ChatView's rendered root is chrome panes around one stream", () => {
  // #122 briefly added a fourth -- a section header above the stream -- and
  // it was withdrawn on use; the separation it was meant to give is drawn on
  // `WorkerEndpoints`' own bottom edge instead. The expected list is back to
  // three. The claim this case makes never changed through either revision:
  // the stream sits between fixed chrome and is the only thing that grows.
  it("renders chrome, stream, chrome -- in that order, as direct children", () => {
    const { container } = renderView();

    // The root `<div className="flex flex-col h-full min-h-0">` -- never a
    // Tailwind-utility query (`.shrink-0` already matches nested decoration,
    // per this checkpoint's brief, so "N children with class X" is false the
    // moment anything nests). `data-pane` is the declared contract instead.
    const root = container.firstElementChild;
    expect(root).not.toBeNull();

    const panes = Array.from(root!.children).map((child) =>
      child.getAttribute("data-pane"),
    );
    expect(panes).toEqual(["chrome", "stream", "chrome"]);
  });

  // #112's constraint -- "the activity stream must not push the hero panel
  // (#111) off screen" -- stopped being hypothetical when #121 landed
  // `WorkerEndpoints` in this very column. So the invariant is asserted with
  // the panel mounted, naming it explicitly: the stream is the only `flex-1`
  // child, and every sibling including the hero panel is `shrink-0`.
  //
  // **Source-level, not measured.** jsdom performs no layout, so this reads
  // class attributes off the rendered tree; it proves the declaration, not a
  // pixel. A height assertion here would be `0 === 0`.
  it("keeps the hero panel shrink-0 with the stream the only flex-1 child", async () => {
    setDemoMode(true);
    try {
      const { container } = renderView();
      await screen.findByRole("region", { name: "Worker Endpoints" });

      const root = container.firstElementChild;
      expect(root).not.toBeNull();
      const children = Array.from(root!.children);
      // date header, hero panel, stream, composer. Four, not five: #122's
      // chat section header was withdrawn, and the separation it was standing
      // in for is now the hero panel's own `border-b-2`.
      expect(children).toHaveLength(4);

      const flexed = children.filter((c) =>
        c.classList.contains("flex-1"),
      );
      expect(flexed).toHaveLength(1);
      expect(flexed[0]!.getAttribute("data-pane")).toBe("stream");
      expect(flexed[0]!.classList.contains("min-h-0")).toBe(true);

      for (const child of children) {
        if (child === flexed[0]) continue;
        expect(child.classList.contains("shrink-0")).toBe(true);
      }

      // And the hero panel is specifically one of those siblings, not merely
      // absent from the failing set.
      const hero = screen
        .getByRole("region", { name: "Worker Endpoints" })
        .closest("div");
      expect(hero!.parentElement).toBe(root);
      expect(hero!.classList.contains("shrink-0")).toBe(true);
    } finally {
      setDemoMode(false);
    }
  });
});

describe("T-16: an optimistic message is replaced, never duplicated", () => {
  it("shows the sent message immediately and exactly once after the reply lands", async () => {
    const deferred = (() => {
      let resolve!: (value: { text: string; thread_id: string; tools_used: string[] }) => void;
      const promise = new Promise<{ text: string; thread_id: string; tools_used: string[] }>(
        (r) => {
          resolve = r;
        },
      );
      return { promise, resolve };
    })();
    const chatSpy = vi.spyOn(api, "chat").mockReturnValue(
      deferred.promise as unknown as ReturnType<typeof api.chat>,
    );

    renderView();

    const input = screen.getByPlaceholderText("fake-composer");
    fireEvent.change(input, { target: { value: "hello there" } });
    fireEvent.keyDown(input, { key: "Enter" });

    // Before the promise resolves: the sent message is already in the
    // stream, and nothing has answered it yet.
    expect(await screen.findByText("hello there")).toBeTruthy();
    expect(screen.queryByText("general kenobi")).toBeNull();

    deferred.resolve({
      text: "general kenobi",
      thread_id: "t1",
      tools_used: [],
    } as unknown as ChatReply);

    expect(await screen.findByText("general kenobi")).toBeTruthy();
    // Replaced, not duplicated: still exactly one "hello there".
    expect(screen.getAllByText("hello there")).toHaveLength(1);

    chatSpy.mockRestore();
  });
});

describe("the day's header leads the column", () => {
  // Order, not presence. The hero panel was mounted above the date first and
  // moved below it; nothing pinned which came first, so the next person to
  // touch this file could put it back without a test objecting. Asserted via
  // document position rather than by reading class names, because the claim
  // is "the date is first", not "the date has these paddings".
  it("renders the date before the demo panel", async () => {
    setDemoMode(true);
    try {
      renderView();
      const date = await screen.findByRole("heading", { level: 1 });
      const panel = await screen.findByRole("region", { name: "Worker Endpoints" });
      // DOCUMENT_POSITION_FOLLOWING === 4: `panel` comes after `date`.
      expect(date.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      // And a rule between them, or the header runs straight into the
      // artwork. `closest` rather than a parent walk: the heading sits two
      // levels inside the block that carries the border.
      expect(date.closest("div.border-b")).not.toBeNull();
    } finally {
      setDemoMode(false);
    }
  });

  it("leaves the full-size header alone when demo is off", async () => {
    renderView();
    const date = await screen.findByRole("heading", { level: 1 });
    // The normal pane's masthead has nothing beneath it to share the top with,
    // so the condensed form must not leak into it.
    expect(date.className).toContain("text-2xl");
    expect(screen.queryByRole("region", { name: "Worker Endpoints" })).toBeNull();
    // A rule here too, which is a change #112 forced. It used to be absent
    // because the `AgentActivity` band below drew its own `border-t`; #112
    // deleted the band, and what replaced it -- `Stream`'s
    // `flex-1 min-h-0 overflow-y-auto` root over `px-6 py-2` rows -- draws no
    // border at all, so with the rule gone the scroll surface would run
    // straight into fixed chrome with no edge between them.
    expect(date.closest("div.border-b")).not.toBeNull();
  });

  // #122 item 3. Order, not pixels -- jsdom lays nothing out, so what is
  // assertable here is that the utilities which made it thick are gone. The
  // numeric bound lives in `tests/test_design_tokens.py` beside the other
  // source-level layout reads.
  it("no longer pads the date row to eight units", async () => {
    renderView();
    const date = await screen.findByRole("heading", { level: 1 });
    const row = date.closest("div.border-b")!;
    expect(row.className).not.toContain("pt-8");
    expect(row.className).not.toContain("space-y-4");
    // The heading's own weight is deliberately untouched; only the room
    // around it was taken back.
    expect(date.className).toContain("text-2xl");
  });
});

describe("#122 item 1, withdrawn: the stream carries NO section header", () => {
  // The header was built, used, and taken back out. It is pinned absent
  // rather than merely deleted, because "the two sections need separating"
  // is a true observation whose obvious fix is a label -- and the fix that
  // was kept is a rule on `WorkerEndpoints`' bottom edge instead. Without
  // this case, re-adding the header reads as an improvement.
  it("renders no level-2 heading of its own above the stream", async () => {
    const { container } = renderView();
    // Wait on the stream pane rather than the composer's placeholder --
    // `ChatPanel` is mocked in this file, so no placeholder is ever rendered.
    await waitFor(() =>
      expect(container.querySelector('[data-pane="stream"]')).not.toBeNull(),
    );

    // Demo is off here, so `WorkerEndpoints` -- which legitimately has its own
    // <h2> -- is unmounted and cannot mask a heading ChatView drew itself.
    expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
  });

  // **There is deliberately no companion source-text scan here.** The obvious
  // one -- assert `ChatView.tsx` contains no `<h2` -- cannot tell JSX from
  // prose, and the comment explaining *why the header was withdrawn* has to
  // name the thing it is talking about. Written, it failed twice and both
  // times the "fix" was to reword a comment until a regex was satisfied,
  // which makes the scan an editor of English rather than a test of code.
  // `tests/test_design_tokens.py` has the same hazard documented at its own
  // brand-colour scan. The rendered assertion above is the honest one: it
  // fails if a heading is actually drawn, and says nothing about prose.
});
