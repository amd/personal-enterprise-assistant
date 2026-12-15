// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { summarizeSyncs } from "./syncActivity";
import type { Activity, StageRow } from "./types";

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

const rankStage = stage({
  stage: "rank",
  seq: 6,
  items_in: 3,
  items_out: 3,
  placement: "cloud",
});

function fetchStage(
  sources: Record<string, { items: number; ms: number; outcome: string }>,
): StageRow {
  return stage({ stage: "fetch", seq: 1, detail: { sources } });
}

describe("summarizeSyncs", () => {
  it("ignores chat activities", () => {
    const groups = summarizeSyncs([
      activity("c1", "2026-10-07T08:00:00Z", [rankStage], "chat"),
      activity("s1", "2026-10-07T07:00:00Z", [rankStage]),
    ]);
    expect(groups.map((g) => g.id)).toEqual(["s1"]);
  });

  it("orders newest first across fractional and whole-second stamps", () => {
    const groups = summarizeSyncs([
      activity("a", "2026-10-07T07:00:00.900000Z", [rankStage]),
      activity("b", "2026-10-07T07:00:01Z", [rankStage]),
      activity("c", "2026-10-07T07:00:00.100Z", [rankStage]),
    ]);
    expect(groups.map((g) => g.id)).toEqual(["b", "a", "c"]);
    expect(groups[0]).toMatchObject({
      startedAt: "2026-10-07T07:00:01Z",
      durationMs: 1000,
    });
  });

  it("reports tasks filed into projects, and nothing when none were sent", () => {
    const filed = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({ stage: "associate", seq: 5, items_in: 4, items_out: 4, placement: "cloud" }),
      ]),
    ])[0];
    expect(filed.steps.flat().map((e) => e.text)).toContain("Filed 4 tasks into projects");

    const idle = summarizeSyncs([
      activity("t", "2026-10-07T07:00:00Z", [
        rankStage,
        stage({ stage: "associate", seq: 5, items_in: 0, items_out: 0 }),
      ]),
    ])[0];
    const texts = idle.steps.flat().map((e) => e.text);
    expect(texts.some((t) => t.includes("into projects"))).toBe(false);
  });

  it("caps to the limit, defaulting to 5", () => {
    const many = Array.from({ length: 8 }, (_, i) =>
      activity(`s${i}`, `2026-10-07T0${i}:00:00Z`, [rankStage]),
    );
    expect(summarizeSyncs(many)).toHaveLength(5);
    expect(summarizeSyncs(many, 2).map((g) => g.id)).toEqual(["s7", "s6"]);
  });

  it("emits one step per fetch source with source wording", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        fetchStage({
          outlook_mail: { items: 6, ms: 10, outcome: "ok" },
          outlook_calendar: { items: 1, ms: 10, outcome: "ok" },
          teams: { items: 0, ms: 10, outcome: "failed" },
          jira: { items: 1, ms: 10, outcome: "ok" },
          github: { items: 2, ms: 10, outcome: "partial" },
          hackernews: { items: 1, ms: 10, outcome: "ok" },
          slack: { items: 3, ms: 10, outcome: "ok" },
          other: { items: 9, ms: 10, outcome: "skipped" },
        }),
      ]),
    ]);
    expect(group.steps.every((s) => s.length === 1)).toBe(true);
    expect(group.steps.map((s) => s[0].text)).toEqual([
      "Processed 6 emails",
      "Checked 1 calendar event",
      "Read 0 Teams messages",
      "Pulled 1 Jira issue",
      "Checked 2 GitHub items",
      "Found 1 new item on Hacker News",
      "Fetched 3 items from slack",
    ]);
    expect(group.steps[0][0]).toEqual({
      key: "fetch:outlook_mail",
      count: 6,
      text: "Processed 6 emails",
      placement: null,
      outcome: "ok",
    });
    expect(group.steps[2][0].outcome).toBe("failed");
  });

  it("names an account-scoped connector once", () => {
    const source = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/teams";
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        fetchStage({ [source]: { items: 3, ms: 10, outcome: "ok" } }),
      ]),
    ]);

    expect(group.steps[0][0].text).toBe("Read 3 Teams messages");
    expect(group.steps[0][0].text).not.toContain(source);
  });

  it("keeps a no-source sync visible with setup guidance", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({
          stage: "fetch",
          seq: 1,
          outcome: "failed",
          error: "No connected sync sources. Open Settings > Onboarding to configure or reconnect a source, then sync again.",
          detail: { reason: "no_connected_sources" },
        }),
      ]),
    ]);

    expect(group.steps).toEqual([[{
      key: "fetch:no_connected_sources",
      count: 0,
      text: "No connected sync sources. Open Settings > Onboarding to configure or reconnect a source, then sync again.",
      placement: null,
      outcome: "failed",
    }]]);
  });

  it("words the pipeline stages", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({
          stage: "identity",
          seq: 0,
          items_out: 40,
          started_at: "2026-10-07T07:00:00Z",
        }),
        stage({
          stage: "cluster",
          seq: 2,
          items_in: 12,
          items_out: 1,
          started_at: "2026-10-07T07:00:01Z",
        }),
        stage({
          stage: "review",
          seq: 5,
          items_out: 1,
          started_at: "2026-10-07T07:00:02Z",
        }),
        stage({
          stage: "rank",
          seq: 6,
          items_out: 4,
          started_at: "2026-10-07T07:00:03Z",
        }),
        stage({
          stage: "narrate",
          seq: 7,
          items_in: 4,
          items_out: 1,
          started_at: "2026-10-07T07:00:04Z",
        }),
      ]),
    ]);
    expect(group.steps.map((s) => s.map((e) => e.text))).toEqual([
      ["Grouped 12 items into 1 thread"],
      ["Kicked off 1 code review"],
      ["Ranked 4 tasks"],
      ["Wrote the briefing"],
    ]);
    expect(group.steps[0][0]).toMatchObject({ key: "cluster", count: 12 });
    expect(group.steps[3][0].count).toBe(1);
  });

  it("words indexing progress and completion", () => {
    const at = (n: number) => `2026-10-07T07:00:0${n}Z`;
    const [mid] = summarizeSyncs([
      activity("s", at(0), [
        stage({
          stage: "index",
          seq: 8,
          items_in: 663,
          items_out: 120,
          placement: "local",
          started_at: at(1),
        }),
      ]),
    ]);
    expect(mid.steps[0][0]).toMatchObject({
      text: "Indexed 120 of 663 items for search",
      placement: "local",
    });
    const [done] = summarizeSyncs([
      activity("s", at(0), [
        stage({
          stage: "index",
          seq: 8,
          items_in: 1,
          items_out: 1,
          started_at: at(1),
        }),
      ]),
    ]);
    expect(done.steps[0][0].text).toBe("Indexed 1 item for search");
    const [failing] = summarizeSyncs([
      activity("s", at(0), [
        stage({
          stage: "index",
          seq: 8,
          items_in: 500,
          items_out: 0,
          outcome: "degraded",
          detail: { failed: 64 },
          started_at: at(1),
        }),
      ]),
    ]);
    expect(failing.steps[0][0].text).toBe(
      "Indexed 0 of 500 items for search, 64 failed",
    );
  });

  // Measured on a real run (2026-10-07) where both model tags 404'd: `rank`
  // and `narrate` each reported items_out 0 with outcome "degraded", and the
  // count gate dropped both -- so a run that produced no ranking and no
  // briefing rendered as a short, entirely healthy-looking list.
  it("shows a model stage that failed with nothing to show for it", () => {
    const at = (n: number) => `2026-10-07T07:00:0${n}Z`;
    const [group] = summarizeSyncs([
      activity("s", at(0), [
        stage({
          stage: "rank",
          seq: 6,
          items_in: 51,
          items_out: 0,
          outcome: "degraded",
          placement: "cloud",
          started_at: at(1),
        }),
        stage({
          stage: "narrate",
          seq: 7,
          items_in: 51,
          items_out: 0,
          outcome: "degraded",
          placement: "cloud",
          started_at: at(2),
        }),
      ]),
    ]);
    expect(group.steps.flat().map((e) => [e.text, e.outcome])).toEqual([
      ["Ranked 0 tasks", "degraded"],
      ["Couldn't write the briefing", "degraded"],
    ]);
  });

  // The zero-count gate still holds for stages that *succeeded* with nothing
  // to do -- those are noise. Only a failure overrides it, which is why the
  // degraded `narrate` that used to be pinned here as omitted now has its own
  // test above: a run with no briefing must say so.
  it("omits skipped stages and zero-count model stages that succeeded", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({
          stage: "classify",
          seq: 3,
          items_in: 0,
          started_at: "2026-10-07T07:00:00Z",
        }),
        stage({
          stage: "extract",
          seq: 4,
          items_out: 0,
          started_at: "2026-10-07T07:00:01Z",
        }),
        stage({
          stage: "rank",
          seq: 6,
          items_in: 5,
          items_out: 5,
          outcome: "skipped",
          started_at: "2026-10-07T07:00:02Z",
        }),
        stage({
          stage: "narrate",
          seq: 7,
          items_out: 0,
          started_at: "2026-10-07T07:00:03Z",
        }),
        stage({
          stage: "review",
          seq: 5,
          items_out: 2,
          started_at: "2026-10-07T07:00:04Z",
        }),
      ]),
    ]);
    expect(group.steps).toEqual([
      [
        {
          key: "review",
          count: 2,
          text: "Kicked off 2 code reviews",
          placement: null,
          outcome: "ok",
        },
      ],
    ]);
  });

  it("passes placement through and claims none when no model call landed", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({
          stage: "rank",
          seq: 6,
          items_out: 1,
          placement: "cloud",
          started_at: "2026-10-07T07:00:00Z",
        }),
        stage({
          stage: "narrate",
          seq: 7,
          items_out: 1,
          placement: "",
          started_at: "2026-10-07T07:00:01Z",
        }),
        stage({
          stage: "extract",
          seq: 4,
          items_out: 1,
          placement: "local",
          started_at: "2026-10-06T07:00:00Z",
        }),
      ]),
    ]);
    expect(group.steps.map((s) => [s[0].key, s[0].placement])).toEqual([
      ["extract", "local"],
      ["rank", "cloud"],
      ["narrate", null],
    ]);
  });

  it("merges interleaved classify and extract into one concurrent step", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({
          stage: "classify",
          seq: 3,
          items_in: 5,
          items_out: 3,
          started_at: "2026-10-07T07:00:00Z",
          duration_ms: 5000,
        }),
        stage({
          stage: "extract",
          seq: 4,
          items_in: 3,
          items_out: 4,
          started_at: "2026-10-07T07:00:01.500Z",
          duration_ms: 4000,
        }),
        stage({
          stage: "rank",
          seq: 6,
          items_out: 4,
          started_at: "2026-10-07T07:00:09Z",
          duration_ms: 100,
        }),
      ]),
    ]);
    expect(group.steps.map((s) => s.map((e) => e.text))).toEqual([
      ["Triaged 5 threads", "Extracted 4 tasks"],
      ["Ranked 4 tasks"],
    ]);
  });

  it("keeps non-overlapping stages as separate steps", () => {
    const [group] = summarizeSyncs([
      activity("s", "2026-10-07T07:00:00Z", [
        stage({
          stage: "classify",
          seq: 3,
          items_in: 1,
          started_at: "2026-10-07T07:00:00Z",
          duration_ms: 1000,
        }),
        stage({
          stage: "extract",
          seq: 4,
          items_out: 1,
          started_at: "2026-10-07T07:00:01Z",
          duration_ms: 1000,
        }),
      ]),
    ]);
    expect(group.steps.map((s) => s.length)).toEqual([1, 1]);
    expect(group.steps[0][0].text).toBe("Triaged 1 thread");
    expect(group.steps[1][0].text).toBe("Extracted 1 task");
  });

  it("drops a sync that produces no entries", () => {
    const groups = summarizeSyncs([
      activity("empty", "2026-10-07T08:00:00Z", [
        stage({ stage: "identity", seq: 0, items_out: 3 }),
        stage({ stage: "cluster", seq: 2, items_in: 0 }),
        fetchStage({ outlook_mail: { items: 4, ms: 1, outcome: "skipped" } }),
      ]),
      activity("full", "2026-10-07T07:00:00Z", [rankStage]),
    ]);
    expect(groups.map((g) => g.id)).toEqual(["full"]);
  });
});
