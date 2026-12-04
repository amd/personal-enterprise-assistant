// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// CP3 (#112): `Stream` is pure presentation over `StreamEntry[]` -- it does
// not fetch. Three cases below restate `../AgentActivity.test.tsx` cases now
// that fetching has moved out of this component; the collapse-toggle cases
// from that file die with the band and are not here (that state no longer
// exists at this layer), and the "live replaces, not stacks" / "only the most
// recent run" cases invert into T-10, which is CP4's.

import { describe, it, expect, vi, afterEach } from "vitest";

// The task-details card loads the task's evidence and the projects list;
// neither is what this file checks, so both hang rather than reach the network.
vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return { ...actual, api: { ...actual.api, task: vi.fn(() => new Promise(() => {})) } };
});
vi.mock("../../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/projects")>();
  return { ...actual, listProjects: vi.fn(() => new Promise(() => {})) };
});
import { act, render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import {
  buildStream,
  exchangesFrom,
  activitiesFrom,
  liveActivityFrom,
  pendingFrom,
  taskDetailsFrom,
  nextEventFrom,
  taskSelectionsFrom,
} from "../../lib/stream";
import { ENTRY_ICON, Stream } from "./Stream";
import type {
  Activity,
  CalendarEvent,
  ChatMessage,
  ChatProposal,
  StageRow,
  TaskRow,
} from "../../lib/types";
import { renderWithClient } from "../../test/renderWithClient";
import type { TaskSnapshot } from "../../lib/upNext";

const SNAPSHOT: TaskSnapshot = {
  task_key: "k1",
  title: "Reply to Dana about the Q3 deck",
  intent: "reply",
  author: "Dana",
  source: "outlook_mail",
};

const TASK_ROW = {
  task_key: "k1",
  title: SNAPSHOT.title,
  intent: "reply",
  priority: 90,
  status: "open",
  detail: "Dana asked for the deck by Friday.",
  rank_rationale: "",
  has_review: 0,
  context: { author: "Dana", source: "outlook_mail", title: "", snippet: "", url: "" },
} as unknown as TaskRow;

const EVENT = {
  event_id: "evt-1",
  subject: "Standup",
  starts_at: "2026-10-07T22:00:00Z",
  ends_at: null,
  location: "",
  attendees: [],
  is_all_day: false,
  is_cancelled: false,
  you_organize_it: false,
  in_briefing_window: false,
  conflicts_with: [],
} as unknown as CalendarEvent;

describe("active task transitions", () => {
  it("shows the first task immediately, then replaces just the card for 250ms after the latest switch", () => {
    vi.useFakeTimers();
    try {
      const view = renderWithClient(<Stream entries={[]} activeTaskKey={null} />);
      function select(key: string) {
        const task = { ...TASK_ROW, task_key: key, title: key };
        view.rerender(
          <QueryClientProvider client={view.client}>
            <Stream activeTaskKey={key} entries={buildStream([taskDetailsFrom(task)!, nextEventFrom(EVENT)!])} />
          </QueryClientProvider>,
        );
      }
      select("First");
      expect(screen.getByRole("region", { name: "Active task" }).textContent).toContain("First");
      select("Second");
      expect(screen.queryByRole("region", { name: "Active task" })).toBeNull();
      expect(screen.getByRole("status").textContent).toBe("Changing active task");
      expect(screen.getByRole("region", { name: "Next event" })).toBeTruthy();
      act(() => vi.advanceTimersByTime(180));
      select("Third");
      act(() => vi.advanceTimersByTime(249));
      expect(screen.queryByRole("region", { name: "Active task" })).toBeNull();
      act(() => vi.advanceTimersByTime(1));
      expect(screen.queryByRole("status")).toBeNull();
      expect(screen.getByRole("region", { name: "Active task" }).textContent).toContain("Third");
    } finally {
      vi.useRealTimers();
    }
  });

  it("holds the task's place before the empty state when the last task completes", () => {
    vi.useFakeTimers();
    try {
      const view = renderWithClient(<Stream activeTaskKey={TASK_ROW.task_key} entries={[taskDetailsFrom(TASK_ROW)!]} />);
      view.rerender(
        <QueryClientProvider client={view.client}>
          <Stream activeTaskKey={null} entries={[]} />
        </QueryClientProvider>,
      );
      expect(screen.getByRole("status")).toBeTruthy();
      expect(screen.queryByText("Nothing here yet")).toBeNull();
      act(() => vi.advanceTimersByTime(250));
      expect(screen.getByText("Nothing here yet")).toBeTruthy();
      expect(screen.queryByRole("status")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

function stage(
  overrides: Partial<StageRow> & Pick<StageRow, "stage" | "seq">,
): StageRow {
  return {
    started_at: "2026-10-07T07:00:00Z",
    duration_ms: 100,
    items_in: 0,
    items_out: 0,
    tag: "",
    model: "",
    placement: "",
    calls: 0,
    outcome: "ok",
    error: "",
    detail: {},
    cached_input_tokens: 0,
    input_tokens: 0,
    output_tokens: 0,
    default_used: false,
    ...overrides,
  };
}

function activity(
  id: string,
  startedAt: string,
  stages: StageRow[],
  kind = "sync",
): Activity {
  return { kind, id, started_at: startedAt, duration_ms: 1000, stages, thread_id: "" };
}

const rankStage = stage({
  stage: "rank",
  seq: 6,
  items_in: 3,
  items_out: 3,
  placement: "cloud",
});

function msg(overrides: Partial<ChatMessage> & Pick<ChatMessage, "id" | "role" | "text">): ChatMessage {
  return { at: null, ...overrides };
}

function proposal(id: string): ChatProposal {
  return {
    action: "create_event",
    // A real `ProposalPreview`: `ApprovalCard` maps `lines`, so the bare `{}`
    // this started as threw before any assertion in T-19 could run. The
    // fixture was wrong, not the assertion.
    preview: {
      action: "create_event",
      headline: "Move the 3pm",
      lines: [
        ["Starts", "3:00 PM"],
        ["Ends", "3:30 PM"],
      ],
      notifies: [],
      warnings: [],
    },
    proposal_id: id,
    text: "Proposed thing",
  };
}

describe("Stream", () => {
  // -- Restated from AgentActivity.test.tsx ----------------------------------

  it("shows only the error banner on failure", () => {
    const entries = activitiesFrom([activity("s1", "2026-10-07T08:00:00Z", [rankStage])]);
    render(<Stream entries={entries} isError error={new Error("boom")} />);

    expect(screen.getByText(/boom/)).toBeTruthy();
    expect(screen.queryByText(/Ranked/)).toBeNull();
  });

  it("says so when there are no syncs", () => {
    render(<Stream entries={[]} />);

    // The copy is new: a pane holding both chat and syncs cannot honestly say
    // "No syncs yet" when it is really empty of both kinds.
    const text = document.body.textContent ?? "";
    expect(text).toMatch(/(chat|conversation)/i);
    expect(text).toMatch(/sync/i);
    expect(screen.queryByText(/No syncs yet/)).toBeNull();
  });

  it("shows the parent's empty action only when empty", () => {
    const { rerender } = render(<Stream entries={[]} emptyAction={<button>Start first sync</button>} />);
    expect(screen.getByText("Start first sync")).toBeTruthy();

    rerender(<Stream entries={[]} isLoading emptyAction={<button>Start first sync</button>} />);
    expect(screen.queryByText("Start first sync")).toBeNull();
  });

  it("does not claim there are no syncs while one is running", () => {
    const live = liveActivityFrom(
      activity("live-1", "2026-10-07T09:00:00Z", []),
    );
    if (!live) throw new Error("expected a live entry");

    render(<Stream entries={[live]} />);

    expect(screen.getByRole("status", { name: "Working" })).toBeTruthy();
    expect(screen.queryByText(/No syncs yet/)).toBeNull();
    expect(screen.queryByText(/(chat|conversation).*(sync)/i)).toBeNull();
  });

  // -- T-19: pending proposals are terminal -----------------------------------

  it("T-19: a pending proposal renders after every chat and activity entry, never inside an exchange", () => {
    const chatEntries = exchangesFrom([
      msg({ id: "u1", role: "user", text: "hi", at: "2026-10-07T08:00:00Z" }),
      msg({ id: "a1", role: "assistant", text: "hello", at: "2026-10-07T08:00:05Z" }),
    ]);
    const activityEntries = activitiesFrom([
      activity("run-1", "2026-10-07T08:05:00Z", [rankStage]),
    ]);
    const pendingEntry = pendingFrom([proposal("p1")]);
    if (!pendingEntry) throw new Error("expected a pending entry");

    const ordered = buildStream([...chatEntries, ...activityEntries, pendingEntry]);
    render(<Stream entries={ordered} />);

    const chatNode = document.querySelector('[data-stream-entry="chat"]');
    const activityNode = document.querySelector('[data-stream-entry="activity"]');
    const pendingNode = document.querySelector('[data-stream-entry="pending"]');
    expect(chatNode).not.toBeNull();
    expect(activityNode).not.toBeNull();
    expect(pendingNode).not.toBeNull();

    expect(
      chatNode!.compareDocumentPosition(pendingNode!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      activityNode!.compareDocumentPosition(pendingNode!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // Never inside an exchange: the pending node is not a descendant of the
    // chat wrapper (it has its own top-level kind="pending" wrapper instead).
    expect(chatNode!.contains(pendingNode!)).toBe(false);
  });

  // -- T-21: the time contract is reused across kinds -------------------------

  it("T-21: both a chat entry and a sync entry carry the same data-stream-time slot", () => {
    const chatEntries = exchangesFrom([
      msg({ id: "u1", role: "user", text: "hi", at: "2026-10-07T08:00:00Z" }),
    ]);
    const activityEntries = activitiesFrom([
      activity("run-1", "2026-10-07T08:05:00Z", [rankStage]),
    ]);

    const ordered = buildStream([...chatEntries, ...activityEntries]);
    render(<Stream entries={ordered} />);

    const wrappers = Array.from(document.querySelectorAll("[data-stream-entry]"));
    const chatWrapper = wrappers.find((w) => w.getAttribute("data-stream-entry") === "chat");
    const activityWrapper = wrappers.find((w) => w.getAttribute("data-stream-entry") === "activity");
    expect(chatWrapper).toBeTruthy();
    expect(activityWrapper).toBeTruthy();

    // A single-renderer implementation that only times sync rows (or only
    // chat rows) fails exactly one side of this.
    expect(chatWrapper!.querySelector("[data-stream-time]")).not.toBeNull();
    expect(activityWrapper!.querySelector("[data-stream-time]")).not.toBeNull();
  });

  // -- T-22: the icon slot, and the kinds that deliberately have none ---------

  it("T-22: chat and activity render no icon, and keep an identical time row", () => {
    const chatEntries = exchangesFrom([
      msg({ id: "u1", role: "user", text: "hi", at: "2026-10-07T08:00:00Z" }),
    ]);
    const activityEntries = activitiesFrom([
      activity("run-1", "2026-10-07T08:05:00Z", [rankStage]),
    ]);

    const ordered = buildStream([...chatEntries, ...activityEntries]);
    render(<Stream entries={ordered} />);

    const wrappers = Array.from(document.querySelectorAll("[data-stream-entry]"));
    const chatWrapper = wrappers.find((w) => w.getAttribute("data-stream-entry") === "chat");
    const activityWrapper = wrappers.find((w) => w.getAttribute("data-stream-entry") === "activity");
    expect(chatWrapper).toBeTruthy();
    expect(activityWrapper).toBeTruthy();

    // **An activity entry briefly carried a glyph here and no longer does.**
    // It was redundant against the entry's own title, which already reads
    // "Sync", and it made the activity entry's time row sit differently from
    // every other kind's. The requirement that replaced it is the assertion
    // below: a time row reports the same way whatever the entry is.
    expect(activityWrapper!.querySelector("[data-stream-icon]")).toBeNull();
    expect(chatWrapper!.querySelector("[data-stream-icon]")).toBeNull();

    // The slot's absence does not cost either kind its time: T-21's contract
    // still holds on both sides.
    expect(chatWrapper!.querySelector("[data-stream-time]")).not.toBeNull();
    expect(activityWrapper!.querySelector("[data-stream-time]")).not.toBeNull();

    // And the two time slots are structurally the same shape -- same tag, same
    // classes, same parent depth -- which is what "it should always report the
    // same" actually asks for. Asserting only "no icon" would pass if one kind
    // later grew a differently-styled row with no glyph in it.
    const chatTime = chatWrapper!.querySelector("[data-stream-time]")!;
    const activityTime = activityWrapper!.querySelector("[data-stream-time]")!;
    expect(activityTime.tagName).toBe(chatTime.tagName);
    expect(activityTime.className).toBe(chatTime.className);
    expect(activityTime.parentElement!.className).toBe(
      chatTime.parentElement!.className,
    );
  });

  it("T-22b: a pending entry renders no icon, and renders one iconless row like every other kind", () => {
    const pendingEntry = pendingFrom([proposal("p1")]);
    if (!pendingEntry) throw new Error("expected a pending entry");

    render(<Stream entries={buildStream([pendingEntry])} />);

    const pendingWrapper = document.querySelector('[data-stream-entry="pending"]');
    expect(pendingWrapper).not.toBeNull();
    expect(pendingWrapper!.querySelector("[data-stream-icon]")).toBeNull();
  });

  it("T-22c: every StreamEntry kind has an icon decision, and the table invents no kinds", () => {
    // The compile-time guarantee is `satisfies Record<StreamEntry["kind"], …>`
    // in `Stream.tsx`: adding a kind to `lib/stream.ts` without an entry here
    // fails `tsc` naming the missing key. This restates the same intent at
    // runtime so a reader of the tests sees it stated, and so a refactor that
    // loosens the `satisfies` into an index signature still fails something.
    //
    // The kinds are enumerated through the adapters rather than typed out, so
    // a kind that exists only in the union and has no producer is not silently
    // counted as covered.
    const producedKinds = new Set(
      buildStream([
        ...exchangesFrom([msg({ id: "u1", role: "user", text: "hi", at: "2026-10-07T08:00:00Z" })]),
        ...activitiesFrom([activity("run-1", "2026-10-07T08:05:00Z", [rankStage])]),
        pendingFrom([proposal("p1")])!,
        ...taskSelectionsFrom([{ id: "s1", at: "2026-10-07T08:10:00Z", task: SNAPSHOT }]),
        taskDetailsFrom(TASK_ROW)!,
        nextEventFrom(EVENT)!,
        {
          kind: "index",
          id: "index:observed",
          at: "2026-11-17T17:00:00Z",
          atMs: Date.parse("2026-11-17T17:00:00Z"),
          progress: { phase: "indexing", done: 1, total: 10, text: "indexed 1 of 10" },
        },
      ]).map((e) => e.kind),
    );

    expect(new Set(Object.keys(ENTRY_ICON))).toEqual(producedKinds);
    // Every value is a decision -- a component to render, or an explicit
    // `null` meaning "this kind is not a notification". Never `undefined`,
    // which is what a forgotten key would read as at runtime.
    for (const [kind, value] of Object.entries(ENTRY_ICON)) {
      expect(value === null || typeof value === "function" || typeof value === "object").toBe(true);
      expect(value, `${kind} has no icon decision`).not.toBeUndefined();
    }
  });

  // -- #113: the favourite notification and the two state blocks -------------

  it("#113: a favourite notification carries the icon and sets the task large; a chat beside it does not", () => {
    const ordered = buildStream([
      ...exchangesFrom([
        msg({ id: "u1", role: "user", text: "hi", at: "2026-10-07T08:00:00Z" }),
      ]),
      ...taskSelectionsFrom([{ id: "s1", at: "2026-10-07T08:05:00Z", task: SNAPSHOT }]),
    ]);
    render(<Stream entries={ordered} />);

    const note = document.querySelector('[data-stream-entry="task-selected"]');
    const chat = document.querySelector('[data-stream-entry="chat"]');
    expect(note).not.toBeNull();
    // The icon is the whole distinction the issue asks for: "a notification,
    // not a chat message". So it must be on one and absent from the other.
    expect(note!.querySelector("[data-stream-icon]")).not.toBeNull();
    expect(chat!.querySelector("[data-stream-icon]")).toBeNull();
    // A notification has a moment, so it keeps the shared time slot.
    expect(note!.querySelector("[data-stream-time]")).not.toBeNull();

    expect(note!.textContent).toMatch(/active task/i);
    const headline = note!.querySelector("[data-task-headline]");
    expect(headline?.textContent).toBe(SNAPSHOT.title);
    // "Big lettering ... matching the rest of the font": size and weight,
    // and no font-family utility of its own.
    expect(headline!.className).toMatch(/\btext-xl\b/);
    expect(headline!.className).toMatch(/\bfont-semibold\b/);
    expect(headline!.className).not.toMatch(/\bfont-(mono|serif|sans)\b/);
  });

  it("the task's details card names the task while its sources load; the next-event card counts down; neither has an icon or time", () => {
    vi.useFakeTimers({ now: new Date("2026-10-07T21:48:00Z"), toFake: ["Date"] });
    try {
      // A client because the details card loads the task's evidence; the
      // query never resolves here, which is all this case needs.
      renderWithClient(
        <Stream entries={buildStream([taskDetailsFrom(TASK_ROW)!, nextEventFrom(EVENT)!])} />,
      );
    } finally {
      vi.useRealTimers();
    }

    const task = screen.getByRole("region", { name: "Active task" });
    expect(task.textContent).toContain(SNAPSHOT.title);
    expect(task.textContent).toContain("Loading context");
    // Source metadata appears in the Sources popover once evidence loads.
    expect(task.textContent).not.toContain("outlook mail");
    // The extractor's one-line explanation shows before the detail query.
    expect(task.textContent).toContain("Dana asked for the deck by Friday.");

    const event = screen.getByRole("region", { name: "Next event" });
    expect(event.textContent).toContain("Standup");
    // 12 minutes away: under URGENT_MINUTES, so the accent ink goes on.
    const countdown = event.querySelector("[data-countdown]")!;
    expect(countdown.textContent).toBe("12m");
    expect(countdown.className).toMatch(/\btext-accent-ink\b/);

    for (const kind of ["task-details", "next-event"]) {
      const wrapper = document.querySelector(`[data-stream-entry="${kind}"]`)!;
      expect(wrapper.querySelector("[data-stream-icon]")).toBeNull();
      expect(wrapper.querySelector("[data-stream-time]")).toBeNull();
    }
  });

  it("the typing dots follow the message being answered, not the state blocks under it", () => {
    const ordered = buildStream([
      ...exchangesFrom([
        msg({ id: "u1", role: "user", text: "what next?", at: "2026-10-07T08:00:00Z" }),
      ]),
      nextEventFrom(EVENT)!,
    ]);
    const { container } = render(<Stream entries={ordered} sending />);

    const items = Array.from(container.querySelectorAll("ol > li"));
    expect(items.map((li) => li.getAttribute("data-stream-entry"))).toEqual([
      "chat",
      null, // the dots
      "next-event",
    ]);
  });
  // -- T-4: a chat exchange is atomic -----------------------------------------

  it("T-4: a sync between a prompt and its reply sorts wholly before or after the exchange, never between", () => {
    const chatEntries = exchangesFrom([
      msg({ id: "u1", role: "user", text: "the straddled question", at: "2026-10-07T14:00:00Z" }),
      msg({ id: "a1", role: "assistant", text: "the straddled answer", at: "2026-10-07T14:10:00Z" }),
    ]);
    const activityEntries = activitiesFrom([
      activity("sync-mid", "2026-10-07T14:05:00Z", [rankStage]),
    ]);

    const ordered = buildStream([...chatEntries, ...activityEntries]);

    // Array-level: a chat entry carries the WHOLE exchange as one unit, so
    // there is no position "between" prompt and reply for the sync to land
    // in -- the sync is adjacent to the single chat entry, full stop.
    expect(ordered.map((e) => e.kind)).toHaveLength(2);
    const chatIndex = ordered.findIndex((e) => e.kind === "chat");
    const activityIndex = ordered.findIndex((e) => e.kind === "activity");
    expect(Math.abs(chatIndex - activityIndex)).toBe(1);

    render(<Stream entries={ordered} />);

    const promptNode = screen.getByText("the straddled question");
    const replyNode = screen.getByText("the straddled answer");
    const syncNode = document.querySelector('[data-stream-entry="activity"]');
    expect(syncNode).not.toBeNull();

    const syncBeforeBoth =
      Boolean(syncNode!.compareDocumentPosition(promptNode) & Node.DOCUMENT_POSITION_FOLLOWING) &&
      Boolean(syncNode!.compareDocumentPosition(replyNode) & Node.DOCUMENT_POSITION_FOLLOWING);
    const syncAfterBoth =
      Boolean(promptNode.compareDocumentPosition(syncNode!) & Node.DOCUMENT_POSITION_FOLLOWING) &&
      Boolean(replyNode.compareDocumentPosition(syncNode!) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(syncBeforeBoth || syncAfterBoth).toBe(true);
  });

  // -- T-6: scroll position is preserved ---------------------------------------

  describe("T-6: scroll position", () => {
    const originalScrollTo = Element.prototype.scrollTo;

    afterEach(() => {
      Element.prototype.scrollTo = originalScrollTo;
    });

    function stubScrollMetrics(el: HTMLElement, scrollTop: number): void {
      Object.defineProperty(el, "scrollHeight", { value: 1000, configurable: true });
      Object.defineProperty(el, "clientHeight", { value: 300, configurable: true });
      Object.defineProperty(el, "scrollTop", { value: scrollTop, writable: true, configurable: true });
    }

    function pane(container: HTMLElement): HTMLElement {
      const el = container.querySelector('[data-pane="stream"]');
      if (!el) throw new Error("expected a [data-pane=\"stream\"] container");
      return el as HTMLElement;
    }

    it("T-6a: scrolled up (gap > 48) -- new entries arrive -> no scroll call", () => {
      const scrollSpy = vi.fn();
      Element.prototype.scrollTo = scrollSpy;

      const entries1 = exchangesFrom([
        msg({ id: "u1", role: "user", text: "one", at: "2026-10-07T08:00:00Z" }),
      ]);
      const { container, rerender } = render(<Stream entries={entries1} />);
      stubScrollMetrics(pane(container), 200); // gap = 1000 - 200 - 300 = 500 > 48
      pane(container).dispatchEvent(new Event("scroll"));
      scrollSpy.mockClear();

      const entries2 = exchangesFrom([
        msg({ id: "u1", role: "user", text: "one", at: "2026-10-07T08:00:00Z" }),
        msg({ id: "u2", role: "user", text: "two", at: "2026-10-07T08:01:00Z" }),
      ]);
      rerender(<Stream entries={entries2} />);

      expect(scrollSpy).not.toHaveBeenCalled();
    });

    it("T-6b: at the bottom (gap = 0) -- new entries arrive -> scrolled to the new end", () => {
      const scrollSpy = vi.fn();
      Element.prototype.scrollTo = scrollSpy;

      const entries1 = exchangesFrom([
        msg({ id: "u1", role: "user", text: "one", at: "2026-10-07T08:00:00Z" }),
      ]);
      const { container, rerender } = render(<Stream entries={entries1} />);
      stubScrollMetrics(pane(container), 700); // gap = 1000 - 700 - 300 = 0
      pane(container).dispatchEvent(new Event("scroll"));
      scrollSpy.mockClear();

      const entries2 = exchangesFrom([
        msg({ id: "u1", role: "user", text: "one", at: "2026-10-07T08:00:00Z" }),
        msg({ id: "u2", role: "user", text: "two", at: "2026-10-07T08:01:00Z" }),
      ]);
      rerender(<Stream entries={entries2} />);

      expect(scrollSpy).toHaveBeenCalledWith({ top: 1000, behavior: "smooth" });
    });

    it("T-6c: a send scrolls to the bottom regardless of scroll position", () => {
      const scrollSpy = vi.fn();
      Element.prototype.scrollTo = scrollSpy;

      const entries = exchangesFrom([
        msg({ id: "u1", role: "user", text: "one", at: "2026-10-07T08:00:00Z" }),
      ]);
      const { container, rerender } = render(<Stream entries={entries} sendTick={0} />);
      stubScrollMetrics(pane(container), 200); // scrolled up
      pane(container).dispatchEvent(new Event("scroll"));
      scrollSpy.mockClear();

      rerender(<Stream entries={entries} sendTick={1} />);

      expect(scrollSpy).toHaveBeenCalledWith({ top: 1000, behavior: "smooth" });
    });
  });

  // -- T-9b: the data-pane shape does not change with the entry count ---------

  it("T-9b: the data-pane child sequence is identical with 0 entries and with 200 entries", () => {
    const { container: emptyContainer } = render(<Stream entries={[]} />);
    const emptyPanes = Array.from(emptyContainer.querySelectorAll("[data-pane]")).map((el) =>
      el.getAttribute("data-pane"),
    );

    const manyEntries = activitiesFrom(
      Array.from({ length: 200 }, (_, i) =>
        activity(`sync-${i}`, `2026-10-07T${String(8 + (i % 14)).padStart(2, "0")}:00:00Z`, [rankStage]),
      ),
      { limit: 200 },
    );
    const { container: fullContainer } = render(<Stream entries={manyEntries} />);
    const fullPanes = Array.from(fullContainer.querySelectorAll("[data-pane]")).map((el) =>
      el.getAttribute("data-pane"),
    );

    // No pixel assertion -- jsdom performs no layout, so every height would
    // read 0 regardless of whether the bug this guards against is present.
    expect(fullPanes).toEqual(emptyPanes);
  });

  // -- T-10: several runs render, in time order --------------------------------

  it("T-10: two finished syncs and two exchanges all render, in time order", () => {
    const chatEntries = exchangesFrom([
      msg({ id: "u1", role: "user", text: "first question", at: "2026-10-07T08:00:00Z" }),
      msg({ id: "u2", role: "user", text: "second question", at: "2026-10-07T10:00:00Z" }),
    ]);
    const activityEntries = activitiesFrom([
      activity("run-early", "2026-10-07T07:00:00Z", [rankStage]),
      activity("run-late", "2026-10-07T09:00:00Z", [rankStage]),
    ]);

    const ordered = buildStream([...chatEntries, ...activityEntries]);
    render(<Stream entries={ordered} />);

    const wrappers = Array.from(document.querySelectorAll("[data-stream-entry]"));
    expect(wrappers).toHaveLength(4);

    const firstQuestion = screen.getByText("first question");
    const secondQuestion = screen.getByText("second question");
    const activityWrappers = wrappers.filter((w) => w.getAttribute("data-stream-entry") === "activity");
    expect(activityWrappers).toHaveLength(2);

    // Document order follows the time order: early sync, first question, late
    // sync, second question.
    const [early, late] = activityWrappers;
    expect(early.compareDocumentPosition(firstQuestion) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(firstQuestion.compareDocumentPosition(late) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(late.compareDocumentPosition(secondQuestion) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
