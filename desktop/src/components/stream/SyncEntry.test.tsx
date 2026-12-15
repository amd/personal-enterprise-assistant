// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// `SyncEntry` renders one sync run: a header line and, while it runs, a small
// monospace log that follows the newest line. That log replaced "Syncing ·
// 0 steps" sitting still for a minute. Once the run finishes it folds to one
// summary line and opens to the steps its stages recorded -- the log itself is
// live-only and stored nowhere. It owns none of the time-of-day slot; that is
// `ui/Timestamp`'s, held by `Stream`.

import { describe, it, expect } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { SyncEntry } from "./SyncEntry";
import { summarizeSyncs, type SyncActivity, type SyncGroup } from "../../lib/syncActivity";
import { liveActivityFrom } from "../../lib/stream";
import type { Activity, StageRow, SyncLogLine } from "../../lib/types";

const T = Date.parse("2026-10-07T09:30:00Z");
const at = (offsetMs: number) => new Date(T + offsetMs).toISOString();

function stage(overrides: Partial<StageRow>): StageRow {
  return {
    cached_input_tokens: 0,
    calls: 0,
    default_used: false,
    detail: {},
    duration_ms: 100,
    error: "",
    input_tokens: 0,
    items_in: 0,
    items_out: 0,
    model: "",
    outcome: "ok",
    output_tokens: 0,
    placement: "local",
    seq: 1,
    stage: "fetch",
    started_at: at(0),
    tag: "",
    ...overrides,
  };
}

function syncActivity(): Activity {
  return {
    kind: "sync",
    id: "run-1",
    thread_id: "",
    started_at: at(0),
    duration_ms: 6000,
    stages: [
      stage({
        seq: 1,
        stage: "fetch",
        items_in: 2,
        items_out: 6,
        detail: {
          sources: {
            outlook_mail: { items: 6, ms: 100, outcome: "ok" },
            jira: { items: 0, ms: 600, outcome: "failed", error: "not connected" },
          },
        },
      }),
      stage({
        seq: 3,
        stage: "classify",
        duration_ms: 5000,
        items_in: 4,
        items_out: 4,
        placement: "cloud",
      }),
      stage({
        seq: 4,
        stage: "extract",
        started_at: at(100),
        duration_ms: 1000,
        items_in: 4,
        items_out: 2,
        placement: "local",
      }),
    ],
  };
}

function groupFor(activity: Activity): SyncGroup {
  const [group] = summarizeSyncs([activity], 1);
  if (!group) throw new Error("fixture produced no group");
  return group;
}

function line(seq: number, text: string, level = "info"): SyncLogLine {
  return { seq, ms: seq * 1000, level, text };
}

function liveActivity(log: SyncLogLine[] = [], dropped = 0): SyncActivity {
  return {
    kind: "sync",
    id: "run-live",
    thread_id: "",
    started_at: at(60_000),
    duration_ms: 0,
    stages: [],
    log,
    logDropped: dropped,
  };
}

function liveGroup(log: SyncLogLine[] = [], dropped = 0): SyncGroup {
  const live = liveActivityFrom(liveActivity(log, dropped));
  if (!live) throw new Error("expected a live entry");
  return live.group;
}

/** Render a *finished* run and open it through the real toggle. */
function renderOpen(group: SyncGroup) {
  const rendered = render(<SyncEntry group={group} />);
  fireEvent.click(screen.getByRole("button", { name: /Sync/ }));
  return rendered;
}

describe("SyncEntry", () => {
  it("separates indexing in the live log and collapses its result with the finished sync", () => {
    const group = liveGroup([
      line(1, "Wrote the briefing"),
      line(2, "search index: 1/17"),
      line(3, "search index: 17/17"),
    ]);
    group.steps = [[{
      key: "index", count: 17, text: "Indexed 17 items for search",
      placement: "local", outcome: "ok",
    }]];
    const { rerender } = render(<SyncEntry group={group} pending />);
    expect(screen.getAllByRole("log")).toHaveLength(1);
    expect(screen.getByText("search index: 1/17").parentElement?.className).toContain("mt-[1.5em]");
    expect(screen.getByText("search index: 17/17").parentElement?.className).not.toContain("mt-[1.5em]");
    rerender(<SyncEntry group={{ ...group, log: [] }} />);
    const toggle = screen.getByRole("button", { name: /Sync/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("log")).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByText("Indexed 17 items for search")).toBeTruthy();
  });

  it("shows idle backlog in the finished sync summary and its shaded details", () => {
    const group = groupFor(syncActivity());
    group.indexNotice = "17 items awaiting indexing. These will be indexed during the next sync.";
    render(<SyncEntry group={group} />);
    expect(screen.getByRole("button", { name: /Sync.*17 items awaiting indexing/ })).toBeTruthy();
    expect(screen.queryByText("Indexing")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Sync/ }));
    const notice = screen.getAllByText(group.indexNotice).find((node) => node.tagName === "LI");
    expect(notice?.parentElement?.className).toContain("font-mono");
  });
  // -- The live log -----------------------------------------------------------

  it("streams the log as plain lines with elapsed times", () => {
    render(
      <SyncEntry
        group={liveGroup([
          line(0, "sync started · manual · window 24h"),
          line(4, "outlook mail: fetching…"),
          line(8, "outlook mail: 142 emails (3.8s)"),
          line(65, "jira: not connected (0.6s)", "error"),
          line(70, "teams: rate limited by Microsoft, retrying in 4s", "warn"),
        ])}
        pending
      />,
    );

    const log = screen.getByRole("log", { name: "Sync log" });
    expect(log.textContent).toContain("0:00sync started · manual · window 24h");
    expect(log.textContent).toContain("0:08outlook mail: 142 emails (3.8s)");
    expect(log.textContent).toContain("1:05jira: not connected (0.6s)");
    // Level is the only styling: errors and warnings are toned, info is not.
    expect(screen.getByText("jira: not connected (0.6s)").className).toMatch(/rose/);
    expect(screen.getByText(/rate limited/).className).toContain("text-warn");
    expect(screen.getByText("outlook mail: fetching…").className).not.toMatch(/rose|warn/);
  });

  it("says how many earlier lines the backend's cap dropped", () => {
    render(<SyncEntry group={liveGroup([line(600, "late line")], 100)} pending />);
    expect(screen.getByText(/100 earlier lines/)).toBeTruthy();
  });

  it("shows working dots before the first line arrives", () => {
    render(<SyncEntry group={liveGroup()} pending />);
    expect(
      screen.getByRole("status", { name: "Working" }).textContent,
    ).toMatch(/^\.{1,3}$/);
  });

  it("is never announced line by line to a screen reader", () => {
    render(<SyncEntry group={liveGroup([line(0, "a")])} pending />);
    expect(screen.getByRole("log").getAttribute("aria-live")).toBe("off");
  });

  it("says Syncing with an elapsed clock rather than a duration while it runs", () => {
    render(<SyncEntry group={liveGroup([line(0, "a")])} pending />);
    const header = screen.getByRole("button", { name: /Syncing/ });
    // A live run's duration_ms is 0 until it finishes; "0.0s" would read as a
    // result rather than as "not known yet". The elapsed clock replaces it.
    expect(header.textContent).toMatch(/\d+:\d{2}/);
    expect(header.textContent).not.toMatch(/0\.0s/);
  });

  // -- Finished: one line, then the recorded steps --------------------------

  it("folds a finished run to its summary line", () => {
    render(<SyncEntry group={groupFor(syncActivity())} />);

    const toggle = screen.getByRole("button", { name: /Sync/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Sync")).toBeTruthy();
    expect(screen.getByText("6.0s · 6 items · 2 tasks · 1 failed")).toBeTruthy();
  });

  it("opens a finished run to its recorded steps, in the same plain style", () => {
    renderOpen(groupFor(syncActivity()));

    expect(screen.queryByRole("log")).toBeNull(); // the log was live-only
    const mail = screen.getByText(/Processed 6 emails/);
    expect(mail.textContent).toBe("Processed 6 emails");
    expect(screen.getByText(/Triaged 4 threads/).textContent).toContain("cloud");
    expect(screen.getByText(/Extracted 2 tasks/).textContent).toContain("local");
    expect(screen.getByText(/Pulled 0 Jira issues/).textContent).toContain("(failed)");
  });

  it("uses a connector name and safe failure reason for an account-scoped source", () => {
    const source = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/onenote";
    const activity = syncActivity();
    activity.stages[0] = stage({
      seq: 1,
      stage: "fetch",
      items_in: 1,
      items_out: 0,
      detail: {
        sources: {
          [source]: {
            items: 0,
            outcome: "failed",
            error: "unavailable. We'll try again next sync.",
          },
        },
      },
    });

    const { container } = renderOpen(groupFor(activity));
    expect(screen.getByText("OneNote is unavailable. We'll try again next sync.")).toBeTruthy();
    expect(container.textContent).not.toContain(source);
    expect(container.textContent).not.toContain("2f8c0d33dfb514a0f4b93ce8251afcf9");
  });

  it("folds on click and unfolds on a second click", () => {
    render(<SyncEntry group={groupFor(syncActivity())} />);

    const toggle = screen.getByRole("button", { name: /Sync/ });
    expect(screen.queryByText(/Processed 6 emails/)).toBeNull();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText(/Processed 6 emails/)).toBeTruthy();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(/Processed 6 emails/)).toBeNull();
  });

  it("stays open while it runs, and folds itself the moment it finishes", () => {
    const group = groupFor(syncActivity());
    // Same `group.id` across the rerender, which is the point: a live run
    // keeps its id when it completes, so React reuses the component and
    // `useState`'s initial value is never consulted again.
    const { rerender } = render(
      <SyncEntry group={{ ...group, log: [line(0, "fetching")] }} pending />,
    );

    const toggle = screen.getByRole("button", { name: /Syncing/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("log")).toBeTruthy();

    rerender(<SyncEntry group={group} />);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("log")).toBeNull();

    // And the reader can still open it afterwards without being fought with.
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    rerender(<SyncEntry group={group} />);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
  });

  it("writes nothing to localStorage when folded", () => {
    window.localStorage.clear();
    render(<SyncEntry group={groupFor(syncActivity())} />);
    fireEvent.click(screen.getByRole("button", { name: /Sync/ }));
    // Per-entry state would have to be keyed by run id, which is unbounded.
    expect(window.localStorage.length).toBe(0);
  });

  it("keeps a finished run's header free of a time of day -- that stays StreamItem's slot", () => {
    render(<SyncEntry group={groupFor(syncActivity())} />);
    const toggle = screen.getByRole("button", { name: /Sync/ });
    expect(toggle.textContent).not.toMatch(/\d{1,2}:\d{2}/);
  });

  // -- T-18: activity text is plain, never markdown -------------------------

  it("T-18a: renders markdown-looking log text literally, with no anchor produced", () => {
    const { container } = render(
      <SyncEntry group={liveGroup([line(0, "shared files: [x](https://e).pptx")])} pending />,
    );
    expect(screen.getByText(/\[x\]\(https:\/\/e\)/)).toBeTruthy();
    expect(container.querySelector("a[href]")).toBeNull();
  });

  it("T-18a: renders markdown-looking step text literally, with no anchor produced", () => {
    const finished: SyncGroup = {
      id: "g1",
      startedAt: at(0),
      durationMs: 100,
      totals: { items: null, tasks: null },
      log: [],
      logDropped: 0,
      steps: [
        [
          {
            key: "fetch:x",
            count: 1,
            text: "Processed [y](https://e) items",
            placement: null,
            outcome: "ok",
          },
        ],
      ],
    };
    const { container } = renderOpen(finished);
    expect(screen.getByText(/\[y\]\(https:\/\/e\)/)).toBeTruthy();
    expect(container.querySelector("a[href]")).toBeNull();
  });

  it("T-18b: SyncEntry.tsx's import graph never reaches ui/Markdown", () => {
    // `node:fs` would type-check against a dependency this project does not
    // have (`App.test.tsx`'s "useCurrentTask has exactly one caller left"
    // test hit the same constraint: `npm run build` runs `tsc` over `src`, so
    // a bare Node import here breaks the build, not just this test). Vite's
    // `import.meta.glob` reads the same source text at transform time instead,
    // which is the pattern that test already established.
    const sources = import.meta.glob("../../**/*.{ts,tsx}", {
      query: "?raw",
      import: "default",
      eager: true,
    }) as Record<string, string>;

    // Glob keys arrive in mixed relative forms -- `./SyncEntry.tsx` for a
    // sibling, `../../lib/tone.ts` for anything above -- so specs and keys are
    // both canonicalised to one absolute-ish path before being compared.
    // Matching the raw strings instead silently resolves every `../` import to
    // nothing, and an unresolvable spec that is merely skipped makes this
    // whole test vacuous: verified by adding a direct `ui/Markdown` import to
    // `SyncEntry.tsx` and watching the earlier version still pass.
    const BASE = ["src", "components", "stream"];

    function canon(fromDir: string[], spec: string): string {
      const dir = [...fromDir];
      for (const part of spec.split("/")) {
        if (part === "" || part === ".") continue;
        else if (part === "..") dir.pop();
        else dir.push(part);
      }
      return dir.join("/");
    }

    const byPath = new Map<string, string>();
    for (const [key, text] of Object.entries(sources)) {
      byPath.set(canon(BASE, key), text);
    }

    const root = canon(BASE, "./SyncEntry.tsx");
    expect(byPath.get(root)).toBeDefined();

    // Assets are legitimately outside the glob; a *code* import that cannot be
    // resolved is a hole in this walk and fails rather than being skipped.
    const ASSET = /\.(css|svg|png|jpg|jpeg|webp|json)$/;

    const seen = new Set<string>();
    const queue = [root];
    while (queue.length > 0) {
      const path = queue.shift()!;
      if (seen.has(path)) continue;
      seen.add(path);
      const text = byPath.get(path);
      if (text === undefined) continue;
      const dir = path.split("/").slice(0, -1);
      const importRe = /from\s+["']([^"']+)["']/g;
      let m: RegExpExecArray | null;
      while ((m = importRe.exec(text))) {
        const spec = m[1];
        if (!spec.startsWith(".")) continue; // a package, not a local file
        if (ASSET.test(spec)) continue;
        const target = canon(dir, spec);
        const resolved = [
          target,
          `${target}.tsx`,
          `${target}.ts`,
          // `lib/types.ts` imports `./schema`, which is the generated
          // `schema.d.ts`. TypeScript resolves it; so must this.
          `${target}.d.ts`,
          `${target}/index.tsx`,
          `${target}/index.ts`,
        ].find((candidate) => byPath.has(candidate));
        expect(resolved, `unresolved import ${spec} from ${path}`).toBeDefined();
        expect(resolved!.split("/").pop()).not.toBe("Markdown.tsx");
        queue.push(resolved!);
      }
    }
    // The walk reached past SyncEntry.tsx itself -- a resolver that resolved
    // nothing would otherwise report success having inspected one file.
    expect(seen.size).toBeGreaterThan(1);
  });
});
