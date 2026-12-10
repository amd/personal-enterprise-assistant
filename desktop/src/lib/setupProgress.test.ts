// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { awaitingIndex, setupProgress } from "./setupProgress";
import type { Activity, ServiceStatus, SourceState, StageRow } from "./types";

/**
 * The cases worth protecting are the quiet ones.
 *
 * A progress line is easy to show and hard to stop showing, and a gauge that
 * never reaches its end reports a fault that is not there -- which is worse
 * than no gauge, because the user cannot tell it from a real stall. So most
 * of what is asserted here is that nothing is rendered.
 */

function status(over: Partial<ServiceStatus> = {}): ServiceStatus {
  return {
    version: "0.1.25",
    timezone: "America/Los_Angeles",
    briefing_hour: 7,
    scheduler_running: true,
    sync_running: false,
    next_briefing: "",
    briefing_due: false,
    first_sync_started: true,
    counts: { items: 1085, tasks: 0, runs: 1, briefings: 0, calendar_proposals: 0 },
    index: { embedded: 320, total: 1085, model: "toy" },
    ...over,
  } as ServiceStatus;
}

function source(over: Partial<SourceState> = {}): SourceState {
  return {
    source: "shared",
    enabled: 1,
    last_attempt_at: null,
    last_error: null,
    last_successful_run_at: null,
    last_successful_run_id: null,
    consecutive_failures: 0,
    ...over,
  } as SourceState;
}

describe("idle indexing backlog", () => {
  function backlog(pending: number, limit = 500, onSync = true) {
    return status({
      index: { embedded: 2367, total: 2367 + pending, model: "toy",
        batch_limit: limit, on_sync: onSync },
    });
  }

  it("uses the agreed copy for a backlog within the next sync's limit", () => {
    expect(awaitingIndex(backlog(17))?.text).toBe(
      "17 items awaiting indexing. These will be indexed during the next sync.",
    );
  });

  it("caps the promise using the configured limit, including non-default limits", () => {
    expect(awaitingIndex(backlog(1000))?.text).toBe(
      "1,000 items awaiting indexing. Up to 500 will be indexed during the next sync.",
    );
    expect(awaitingIndex(backlog(1000, 123))?.text).toContain("Up to 123");
    expect(awaitingIndex(backlog(1000, 0))?.text).toContain("These will be indexed");
  });

  it("does not claim indexing will run when disabled, active, empty or unknown", () => {
    expect(awaitingIndex(backlog(17, 500, false))?.text).toBe(
      "17 items awaiting indexing. Indexing during sync is disabled.",
    );
    expect(awaitingIndex({ ...backlog(17), sync_running: true })).toBeNull();
    expect(awaitingIndex(backlog(0))).toBeNull();
    expect(awaitingIndex(undefined)).toBeNull();
    expect(awaitingIndex(backlog(1))?.text).toMatch(/^1 item awaiting indexing\./);
  });
});

function run(stages: Partial<StageRow>[]): Activity {
  return {
    kind: "sync",
    id: "r1",
    started_at: "2026-10-22T09:00:00Z",
    duration_ms: 0,
    thread_id: "",
    stages: stages.map((s) => ({
      stage: "",
      seq: 0,
      started_at: "2026-10-22T09:00:00Z",
      duration_ms: 0,
      items_in: 0,
      items_out: 0,
      tag: "",
      model: "",
      placement: "",
      calls: 0,
      input_tokens: 0,
      cached_input_tokens: 0,
      output_tokens: 0,
      default_used: false,
      outcome: "ok",
      error: "",
      detail: {},
      ...s,
    })),
  } as Activity;
}

const fetching = (detail: unknown) =>
  run([{ stage: "fetch", detail: detail as never }]);

describe("when there is nothing to say", () => {
  it("says nothing before any status has arrived", () => {
    expect(setupProgress(null, undefined, [])).toBeNull();
  });

  it("says nothing about an empty store", () => {
    /** A fresh install before its first sync. Nothing is partial yet because
     * nothing is there -- "indexed 0 of 0" would be a gauge over no work. */
    const s = status({ index: { embedded: 0, total: 0, model: "toy", on_sync: true } });
    expect(setupProgress(null, s, [source()])).toBeNull();
  });

  it("says nothing once the index has caught up", () => {
    /** The failure that matters most. */
    const s = status({ index: { embedded: 1085, total: 1085, model: "toy", on_sync: true } });
    expect(setupProgress(null, s, [source()])).toBeNull();
  });

  it("says nothing when no source is configured", () => {
    /** Otherwise an account with nothing connected shows "catching up"
     * forever, about sources that will never run. */
    expect(setupProgress(null, status(), [])).toBeNull();
  });

  it("ignores a source that has finished fetching", () => {
    /** `source_done` replaces the running row with its totals, so a finished
     * source carries `items`/`ms` and no `outcome: "running"`. Reading one as
     * in-flight would leave the download line up for the whole sync. */
    const live = fetching({ sources: { shared: { items: 176, ms: 9000, outcome: "ok" } } });
    expect(setupProgress(live, status(), [source()])?.phase).toBe("indexing");
  });
});

describe("while documents are coming down", () => {
  it("counts them against a total known before the first one", () => {
    const live = fetching({
      sources: { shared: { done: 48, total: 176, outcome: "running" } },
    });
    const out = setupProgress(live, status(), [source()]);
    expect(out?.phase).toBe("downloading");
    expect(out?.text).toBe("Setting up — downloading 48 of 176 shared documents");
  });

  it("names what the source is fetching", () => {
    const live = fetching({
      sources: { files: { done: 3, total: 581, outcome: "running" } },
    });
    expect(setupProgress(live, status(), [source()])?.text).toContain("581 documents");
  });

  it("shows zero of a known total, which is the point of reporting early", () => {
    /** The first `ctx.progress(0, expected)` lands before any byte moves.
     * Without it a first run is minutes of silence, and silence and a hang
     * look the same from outside. */
    const live = fetching({
      sources: { shared: { done: 0, total: 176, outcome: "running" } },
    });
    expect(setupProgress(live, status(), [source()])?.text).toContain("0 of 176");
  });

  it("falls through to indexing when a running source has no total", () => {
    const live = fetching({ sources: { teams: { done: 0, total: 0, outcome: "running" } } });
    expect(setupProgress(live, status(), [source()])?.phase).toBe("indexing");
  });
});

describe("while the index catches up", () => {
  it("says answers are partial, which is the thing worth saying", () => {
    const out = setupProgress(null, status(), [source()]);
    expect(out?.text).toBe(
      "Setting up — indexed 320 of 1,085. Answers will be partial until this finishes.",
    );
  });

  it("ignores the live stage, which counts only one batch", () => {
    /** The live `index` stage would give a line that moves every second
     * instead of every minute, and it is still the wrong number: it reports
     * `len(pending)`, capped at `index_batch_limit` (500). On a 1,085-item
     * install it would fill to 100%, reset, and fill again — three times —
     * while answers stayed partial throughout. A gauge that says "finished"
     * when the job is a third done is worse than a slow one.
     */
    const live = run([{ stage: "index", items_in: 500, items_out: 500 }]);
    const out = setupProgress(live, status(), [source()]);
    expect(out?.total).toBe(1085);
    expect(out?.done).toBe(320);
  });

  it("works between syncs, where most of the waiting happens", () => {
    /** `index_batch_limit` is 500, so ~1,100 items take about three passes
     * and the gaps between them are not runs at all. */
    expect(setupProgress(null, status(), [source()])?.done).toBe(320);
  });
});

describe("the two words in front", () => {
  it('says "Setting up" through the whole of the first run', () => {
    /** Not "no source has succeeded yet": that stops being true when the
     * first fetch finishes, which is inside the first run and long before its
     * indexing is -- so the label would flip halfway through the setup it
     * describes. */
    const succeeded = [source({ last_successful_run_at: "2026-10-22T09:05:00Z" })];
    const out = setupProgress(null, status(), succeeded);
    expect(out?.text.startsWith("Setting up")).toBe(true);
  });

  it('says "Catching up" once the first run is behind it', () => {
    /** A folder added weeks later, or a model change forcing a re-embed.
     * Same consequence for the reader, different story. */
    const s = status({
      counts: { items: 3400, tasks: 0, runs: 42, briefings: 12, calendar_proposals: 0 },
      index: { embedded: 1200, total: 3400, model: "toy", on_sync: true },
    });
    expect(setupProgress(null, s, [source()])?.text).toBe(
      "Catching up — indexed 1,200 of 3,400. Answers will be partial until this finishes.",
    );
  });
});
