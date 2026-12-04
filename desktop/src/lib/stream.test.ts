// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { parseIso } from "./time";
import type { CalendarEvent, ChatMessage, ChatProposal, ChatSession, Activity, StageRow, TaskRow } from "./types";
import type { SyncGroup } from "./syncActivity";
import type { TaskSnapshot } from "./upNext";
import {
  buildStream,
  exchangesFrom,
  activitiesFrom,
  liveActivityFrom,
  pendingFrom,
  taskDetailsFrom,
  nextEventFrom,
  taskSelectionsFrom,
  TAIL_KINDS,
} from "./stream";
import type { StreamEntry } from "./stream";

// -- Fixtures --------------------------------------------------------------

// Mirrors syncActivity.test.ts's `stage`/`activity` conventions exactly, so
// Activity fixtures built here behave identically under summarizeSyncs.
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
  return {
    kind,
    id,
    started_at: startedAt,
    duration_ms: 1000,
    stages,
    thread_id: "",
  };
}

// A stage that always produces a non-empty SyncGroup via summarizeSyncs.
const rankStage = stage({
  stage: "rank",
  seq: 6,
  items_in: 3,
  items_out: 3,
  placement: "cloud",
});

// `ChatMessage` as defined in types.ts does not (yet) carry a timestamp --
// that field lands with the real implementation. Fixtures here are typed as
// a superset so TS's excess-property check (which only fires on object
// literals written directly at a narrower-typed call site) never applies:
// these are built through a function and assigned to a variable first.
interface MsgFixture extends ChatMessage {
  at?: string | null;
}

function msg(
  overrides: Partial<MsgFixture> & Pick<ChatMessage, "id" | "role" | "text">,
): MsgFixture {
  return { at: null, ...overrides };
}

function session(
  overrides: Partial<ChatSession> & Pick<ChatSession, "thread_id" | "created_at">,
): ChatSession {
  return {
    title: "",
    title_locked: false,
    task_key: null,
    updated_at: overrides.created_at,
    ...overrides,
  };
}

function proposal(id: string): ChatProposal {
  return {
    action: "create_event",
    preview: {} as ChatProposal["preview"],
    proposal_id: id,
    text: "Proposed thing",
  };
}

// Hand-built StreamEntry fixtures for exercising buildStream as a pure
// sorter, independent of the per-source adapters.
function chatEntry(id: string, at: string | null): StreamEntry {
  return {
    kind: "chat",
    id,
    at,
    atMs: at === null ? null : parseIso(at).getTime(),
    exchange: { prompt: msg({ id, role: "user", text: "x" }), replies: [] },
  };
}

function activityStreamEntry(id: string, at: string): StreamEntry {
  const group: SyncGroup = {
    id,
    startedAt: at,
    durationMs: 0,
    steps: [],
    totals: { items: null, tasks: null },
    log: [],
    logDropped: 0,
  };
  return { kind: "activity", id, at, atMs: parseIso(at).getTime(), group };
}

function pendingEntry(id: string, proposals: ChatProposal[] = []): StreamEntry {
  return { kind: "pending", id, at: null, atMs: null, proposals };
}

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
  context: null,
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

// -- buildStream: ordering rules --------------------------------------------

describe("buildStream ordering", () => {
  it("T-3: merges chat and activity entries chronologically, fed out of order", () => {
    const chat0 = chatEntry("chat-0", "2026-10-07T14:00:00Z");
    const chat1 = chatEntry("chat-1", "2026-10-07T14:10:00Z");
    const sync1 = activityStreamEntry("sync-1", "2026-10-07T14:05:00Z");

    // Deliberately NOT in expected order, so a pass-through implementation fails.
    const result = buildStream([chat1, sync1, chat0]);

    expect(result.map((e) => e.id)).toEqual(["chat-0", "sync-1", "chat-1"]);
  });

  it("T-7: orders sub-second precision correctly and proves string sort would not", () => {
    const whole = activityStreamEntry("whole", "2026-10-07T14:00:03Z");
    const frac = activityStreamEntry("frac", "2026-10-07T14:00:03.512431Z");

    const result = buildStream([frac, whole]);
    expect(result.map((e) => e.id)).toEqual(["whole", "frac"]);

    // Proves this is correct by actual time, not accidentally correct: a plain
    // lexicographic sort of the same two ISO strings gives a DIFFERENT order
    // ('.' 0x2E sorts before 'Z' 0x5A), so naive string comparison is wrong here.
    const correctOrderRaw = [whole.at as string, frac.at as string];
    expect([...correctOrderRaw].sort()).not.toEqual(correctOrderRaw);
  });

  it("T-11: an unknown StreamEntry kind (future #113 seam) sorts purely by atMs", () => {
    const a = chatEntry("a", "2026-10-07T14:00:00Z");
    const b = activityStreamEntry("b", "2026-10-07T14:10:00Z");
    const brief = {
      kind: "brief",
      id: "brief-1",
      at: "2026-10-07T14:05:00Z",
      atMs: parseIso("2026-10-07T14:05:00Z").getTime(),
    } as unknown as StreamEntry;

    const result = buildStream([b, a, brief]);
    expect(result.map((e) => e.id)).toEqual(["a", "brief-1", "b"]);
  });

  it("T-20: equal atMs -- activity sorts before chat", () => {
    const sameAt = "2026-10-07T14:00:00Z";
    const chatSame = chatEntry("chat-x", sameAt);
    const activitySame = activityStreamEntry("activity-x", sameAt);

    const result = buildStream([chatSame, activitySame]);
    expect(result.map((e) => e.id)).toEqual(["activity-x", "chat-x"]);
  });

  it("T-20: an all-unstamped thread lands between the syncs that bracket its session.created_at, with at === null throughout", () => {
    const createdAt = "2026-10-07T14:00:00Z";
    const sess = session({ thread_id: "t1", created_at: createdAt });
    const messages = [
      msg({ id: "u1", role: "user", text: "hi" }),
      msg({ id: "a1", role: "assistant", text: "hello" }),
    ];
    const chatEntries = exchangesFrom(messages, sess);
    expect(chatEntries).toHaveLength(1);

    const before = activityStreamEntry("before", "2026-10-07T13:00:00Z");
    const after = activityStreamEntry("after", "2026-10-07T15:00:00Z");

    const result = buildStream([...chatEntries, before, after]);
    const ids = result.map((e) => e.id);

    expect(ids.indexOf("before")).toBeLessThan(ids.indexOf(chatEntries[0].id));
    expect(ids.indexOf(chatEntries[0].id)).toBeLessThan(ids.indexOf("after"));
    expect(chatEntries[0].at).toBeNull();
  });

  it("keeps a null-atMs chat entry positioned by inheriting the last preceding non-null key, stably, with a leading null run sorting first", () => {
    const n1 = chatEntry("n1", null);
    const c1 = chatEntry("c1", "2026-10-07T14:00:00Z");
    const c2 = chatEntry("c2", "2026-10-07T14:05:00Z");
    const n2 = chatEntry("n2", null); // follows c2 in input -> inherits c2's key
    const n3 = chatEntry("n3", null); // follows c1 in input -> inherits c1's key

    // Input order: n1, c2, n2, c1, n3
    const result = buildStream([n1, c2, n2, c1, n3]);

    expect(result.map((e) => e.id)).toEqual(["n1", "c1", "n3", "c2", "n2"]);
  });

  it("pending always sorts last, regardless of timestamps", () => {
    const pending = pendingEntry("pending-1");
    const late = chatEntry("c", "2026-10-07T20:00:00Z");

    const result = buildStream([pending, late]);
    expect(result.map((e) => e.id)).toEqual(["c", "pending-1"]);
  });

  it("the task's details lead the stream and the state blocks trail it, pending last", () => {
    const details = taskDetailsFrom(TASK_ROW)!;
    const event = nextEventFrom(EVENT)!;
    const pending = pendingEntry("pending-1");
    // A notification stamped later than everything else is still an event:
    // it sorts by its moment, and the state blocks still come after it.
    const starred = taskSelectionsFrom([
      { id: "s1", at: "2026-10-07T21:00:00Z", task: SNAPSHOT },
    ])[0];
    // Unstamped, so it sorts to the front too -- and still the details win:
    // they are what the conversation is about.
    const unstamped = chatEntry("u", null);
    const chat = chatEntry("c", "2026-10-07T20:00:00Z");

    // Fed in reverse, so a pass-through or input-order tie-break fails.
    const result = buildStream([pending, event, starred, chat, unstamped, details]);

    expect(result.map((e) => e.kind)).toEqual([
      "task-details",
      "chat",
      "chat",
      "task-selected",
      "next-event",
      "pending",
    ]);
    expect(TAIL_KINDS).toEqual(["next-event", "pending"]);
  });

  it("#113: a favourite notification sorts by when it happened, between the chats around it", () => {
    const before = chatEntry("before", "2026-10-07T14:00:00Z");
    const after = chatEntry("after", "2026-10-07T14:10:00Z");
    const [starred] = taskSelectionsFrom([
      { id: "s1", at: "2026-10-07T14:05:00Z", task: SNAPSHOT },
    ]);

    const result = buildStream([after, starred, before]);
    expect(result.map((e) => e.id)).toEqual(["before", starred.id, "after"]);
  });

  it("does not mutate its input array", () => {
    const b = chatEntry("b", "2026-10-07T14:10:00Z");
    const a = chatEntry("a", "2026-10-07T14:00:00Z");
    const input = [b, a];
    const idsBefore = input.map((e) => e.id);

    buildStream(input);

    expect(input.map((e) => e.id)).toEqual(idsBefore);
  });
});

// -- exchangesFrom: grouping -------------------------------------------------

describe("exchangesFrom grouping", () => {
  it("[u, a] groups into one exchange with one reply", () => {
    const messages = [
      msg({ id: "u1", role: "user", text: "hi" }),
      msg({ id: "a1", role: "assistant", text: "hello" }),
    ];
    const result = exchangesFrom(messages);
    expect(result).toHaveLength(1);
    expect(result[0].exchange.replies.map((m) => m.id)).toEqual(["a1"]);
  });

  it("[u, a, a] (a narrating reply) groups into one exchange with two replies", () => {
    const messages = [
      msg({ id: "u1", role: "user", text: "hi" }),
      msg({ id: "a1", role: "assistant", text: "thinking" }),
      msg({ id: "a2", role: "assistant", text: "done" }),
    ];
    const result = exchangesFrom(messages);
    expect(result).toHaveLength(1);
    expect(result[0].exchange.replies.map((m) => m.id)).toEqual(["a1", "a2"]);
  });

  it("[u, u, u] produces three exchanges, each with no replies", () => {
    const messages = [
      msg({ id: "u1", role: "user", text: "one" }),
      msg({ id: "u2", role: "user", text: "two" }),
      msg({ id: "u3", role: "user", text: "three" }),
    ];
    const result = exchangesFrom(messages);
    expect(result).toHaveLength(3);
    for (const e of result) expect(e.exchange.replies).toEqual([]);
  });

  it("[u, u, u, a] produces three exchanges; only the last carries the reply", () => {
    const messages = [
      msg({ id: "u1", role: "user", text: "one" }),
      msg({ id: "u2", role: "user", text: "two" }),
      msg({ id: "u3", role: "user", text: "three" }),
      msg({ id: "a1", role: "assistant", text: "answer" }),
    ];
    const result = exchangesFrom(messages);
    expect(result).toHaveLength(3);
    expect(result[0].exchange.replies).toEqual([]);
    expect(result[1].exchange.replies).toEqual([]);
    expect(result[2].exchange.replies.map((m) => m.id)).toEqual(["a1"]);
  });

  it("does not crash on, or silently drop, leading assistant messages with no preceding user message", () => {
    const messages = [
      msg({ id: "a0", role: "assistant", text: "orphan" }),
      msg({ id: "u1", role: "user", text: "hi" }),
      msg({ id: "a1", role: "assistant", text: "hello" }),
    ];

    expect(() => exchangesFrom(messages)).not.toThrow();
    const result = exchangesFrom(messages);

    const allIds = result.flatMap((e) => [
      e.exchange.prompt.id,
      ...e.exchange.replies.map((m) => m.id),
    ]);
    expect(allIds).toContain("a0");
    expect(allIds).toContain("u1");
    expect(allIds).toContain("a1");

    // The orphan must not be swallowed into u1's exchange as one of its replies.
    const u1Exchange = result.find((e) => e.exchange.prompt.id === "u1");
    expect(u1Exchange?.exchange.replies.map((m) => m.id)).toEqual(["a1"]);
  });

  it("an exchange's at/atMs come from the first message in it that carries a timestamp", () => {
    const at = "2026-10-07T14:00:00Z";
    const messages = [
      msg({ id: "u1", role: "user", text: "hi", at: null }),
      msg({ id: "a1", role: "assistant", text: "hello", at }),
    ];
    const [exchange] = exchangesFrom(messages);
    expect(exchange.at).toBe(at);
    expect(exchange.atMs).toBe(parseIso(at).getTime());
  });

  it("with no stamp on any message and no session, atMs stays null", () => {
    const messages = [
      msg({ id: "u1", role: "user", text: "hi" }),
      msg({ id: "a1", role: "assistant", text: "hello" }),
    ];
    const [exchange] = exchangesFrom(messages);
    expect(exchange.at).toBeNull();
    expect(exchange.atMs).toBeNull();
  });

  it("an unstamped exchange inherits atMs from the nearest preceding exchange's effective value", () => {
    const t0 = "2026-10-07T14:00:00Z";
    const messages = [
      msg({ id: "u0", role: "user", text: "first", at: t0 }),
      msg({ id: "a0", role: "assistant", text: "reply0" }),
      msg({ id: "u1", role: "user", text: "second" }),
      msg({ id: "a1", role: "assistant", text: "reply1" }),
    ];
    const exchanges = exchangesFrom(messages);
    expect(exchanges).toHaveLength(2);
    expect(exchanges[0].at).toBe(t0);
    expect(exchanges[0].atMs).toBe(parseIso(t0).getTime());
    expect(exchanges[1].at).toBeNull();
    expect(exchanges[1].atMs).toBe(parseIso(t0).getTime());
  });

  it("an entirely unstamped thread is anchored to session.created_at, with at staying null", () => {
    const createdAt = "2026-10-07T09:00:00Z";
    const sess = session({ thread_id: "t1", created_at: createdAt });
    const messages = [
      msg({ id: "u1", role: "user", text: "hi" }),
      msg({ id: "a1", role: "assistant", text: "hello" }),
    ];
    const [exchange] = exchangesFrom(messages, sess);
    expect(exchange.at).toBeNull();
    expect(exchange.atMs).toBe(parseIso(createdAt).getTime());
  });
});

// -- activitiesFrom: clamp then cap -----------------------------------------

describe("activitiesFrom", () => {
  it("maps a SyncGroup to an activity entry whose at is group.startedAt", () => {
    const startedAt = "2026-10-07T07:00:00Z";
    const [entry] = activitiesFrom([activity("sync-a", startedAt, [rankStage])]);
    expect(entry.kind).toBe("activity");
    expect(entry.at).toBe(startedAt);
    expect(entry.atMs).toBe(parseIso(startedAt).getTime());
    if (entry.kind === "activity") expect(entry.group.id).toBe("sync-a");
  });

  it("T-17: since set to the thread's created_at excludes 20 syncs that all predate it", () => {
    const createdAt = "2026-10-07T08:00:00Z";
    const syncs = Array.from({ length: 20 }, (_, i) =>
      activity(`s${i}`, `2026-10-06T${String(i).padStart(2, "0")}:00:00Z`, [rankStage]),
    );

    const result = activitiesFrom(syncs, { since: createdAt });
    expect(result).toEqual([]);
  });

  it("T-17: with since absent, caps to the 10 MOST RECENT (not the first 10)", () => {
    const syncs = Array.from({ length: 20 }, (_, i) =>
      activity(`s${i}`, `2026-10-06T${String(i).padStart(2, "0")}:00:00Z`, [rankStage]),
    );

    const result = activitiesFrom(syncs);
    expect(result).toHaveLength(10);
    const ids = new Set(result.map((e) => e.id));
    const expectedMostRecent = new Set(
      Array.from({ length: 10 }, (_, i) => `s${i + 10}`),
    );
    expect(ids).toEqual(expectedMostRecent);
  });

  it("passes an explicit limit through, rather than falling back to summarizeSyncs's own default of 5", () => {
    const syncs = Array.from({ length: 8 }, (_, i) =>
      activity(`s${i}`, `2026-10-06T0${i}:00:00Z`, [rankStage]),
    );
    expect(activitiesFrom(syncs)).toHaveLength(8 > 10 ? 10 : 8); // default limit is 10, not 5
    expect(activitiesFrom(syncs, { limit: 2 })).toHaveLength(2);
  });
});

// -- liveActivityFrom --------------------------------------------------------

describe("liveActivityFrom", () => {
  it("returns null for no live activity", () => {
    expect(liveActivityFrom(null)).toBeNull();
  });

  it("returns an entry for a live sync with zero steps so far (summarizeSyncs would drop this)", () => {
    // A single stage that stageEntry turns into nothing (count 0, not failed) --
    // summarizeSyncs would filter this whole activity out via its
    // `if (steps.length === 0) continue` zero-step gate. A live view must not.
    const live = activity("live-1", "2026-10-07T16:00:00Z", [
      stage({ stage: "classify", seq: 3, items_in: 0, outcome: "ok" }),
    ]);

    const entry = liveActivityFrom(live);
    expect(entry).not.toBeNull();
    expect(entry?.kind).toBe("activity");
    expect(entry?.id).toBe("live-1");
    if (entry?.kind === "activity") expect(entry.group.steps).toEqual([]);
  });
});

// -- pendingFrom ---------------------------------------------------------------

describe("taskSelectionsFrom", () => {
  const sel = (id: string, at: string) => ({ id, at, task: SNAPSHOT });

  it("clamps to the thread first, then keeps the newest within the cap", () => {
    const selections = [
      sel("old", "2026-10-06T09:00:00Z"), // before the thread: dropped
      sel("a", "2026-10-07T09:00:00Z"),
      sel("b", "2026-10-07T10:00:00Z"),
      sel("c", "2026-10-07T11:00:00Z"),
    ];

    const result = taskSelectionsFrom(selections, {
      since: "2026-10-07T08:00:00Z",
      limit: 2,
    });

    // Cap-then-clamp would keep only "c" here: "b" proves the order.
    expect(result.map((e) => e.id)).toEqual(["task-selected:b", "task-selected:c"]);
    expect(result[0].at).toBe("2026-10-07T10:00:00Z");
    expect(result[0].task.title).toBe(SNAPSHOT.title);
  });

  it("skips an unparseable stamp rather than sorting it to an end", () => {
    expect(taskSelectionsFrom([sel("bad", "not a time")])).toEqual([]);
  });
});

describe("pendingFrom", () => {
  it("returns null for no pending proposals", () => {
    expect(pendingFrom([])).toBeNull();
  });

  it("wraps pending proposals in a pending entry with no timestamp", () => {
    const proposals = [proposal("p1"), proposal("p2")];
    const entry = pendingFrom(proposals);
    expect(entry).toMatchObject({ kind: "pending", at: null, atMs: null, proposals });
  });
});

describe("a question asked while a sync is running", () => {
  // The bug this pins: a question typed at 11:46 appeared ABOVE a sync that
  // started at 11:46, then jumped BELOW it when the reply came back. Both
  // positions were produced by the same correct sorter -- what moved was the
  // question's key.
  //
  // An entry with no `at` inherits the key of the entry before it
  // (`buildStream`), which for a fresh question is the PREVIOUS exchange --
  // 11:43 here. So an unstamped question sorts by a time three minutes before
  // it was typed. The reply then lands carrying a real stamp, the key jumps
  // forward, and the question changes places on screen.
  //
  // The fix is in `ChatPanel`: stamp the optimistic message with the client's
  // clock when it is typed. These two cases are the before and after, so the
  // reason the stamp exists cannot be lost to a later "the server stamps
  // messages, drop this" cleanup.
  const earlier = "2026-10-07T11:43:00Z";
  const syncStart = "2026-10-07T11:46:00Z";
  const typedAt = "2026-10-07T11:46:30Z";

  function order(questionAt: string | null): string[] {
    return buildStream([
      chatEntry("first", earlier),
      chatEntry("question", questionAt),
      activityStreamEntry("sync", syncStart),
    ]).map((e) => e.id);
  }

  it("without a stamp, sorts above the sync -- the position it used to jump from", () => {
    expect(order(null)).toEqual(["first", "question", "sync"]);
  });

  it("with its typed-at stamp, sits below the sync and has nowhere to jump to", () => {
    expect(order(typedAt)).toEqual(["first", "sync", "question"]);
  });

  it("stays below once the server's own stamp replaces the client's", () => {
    // The reply persists a server time a moment later still. Same side of the
    // sync, so the bubble does not move when a reload replays it.
    expect(order("2026-10-07T11:46:31Z")).toEqual(["first", "sync", "question"]);
  });
});
