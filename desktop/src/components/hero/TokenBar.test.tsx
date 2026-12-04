// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act, within } from "@testing-library/react";
import { TokenBar } from "./TokenBar";
import { tierOf, type Tier } from "./tiers";
import type { ModelAssignment, UsageByTag } from "../../lib/types";

// `HoverCard`'s open is a plain 500ms `setTimeout` with no promise near it, so
// fake timers are the only way to reach the card without a real wait. Braced
// bodies on purpose: vitest treats a function RETURNED from a hook as that
// hook's teardown.
beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

const OPEN_DELAY = 500;

function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

/**
 * One job on each of the three machines, which is the whole point of the
 * fixture: a two-way `local`/`cloud` breakdown cannot represent it, because
 * the on-prem row reports `placement: "cloud"` exactly like the cloud one and
 * is told apart only by its `amdonprem.` registry prefix.
 */
const ASSIGNMENTS = [
  { tag: "classify", target: "Qwen3-8B-GGUF", model: "Qwen3-8B-GGUF", placement: "local", last_used: null },
  { tag: "summarize", target: "amdonprem.GLM-5.3-Flash", model: "glm-5.2", placement: "cloud", last_used: null },
  { tag: "chat", target: "amdoai.gpt-6-sol", model: "gpt-6-sol", placement: "cloud", last_used: null },
  // Assigned to the laptop and never run in the window -- the row that makes
  // "no spend" distinguishable from "nothing assigned".
  { tag: "extract", target: "Qwen3-8B-GGUF", model: "Qwen3-8B-GGUF", placement: "local", last_used: null },
] as unknown as ModelAssignment[];

function row(tag: string, placement: string, input: number, output: number) {
  return {
    tag,
    placement,
    input_tokens: input,
    output_tokens: output,
    cached_input_tokens: 0,
    calls: 1,
    units: 1,
    fell_through: 0,
  } as unknown as UsageByTag;
}

const BY_TAG = [
  row("classify", "local", 1000, 0),
  row("summarize", "cloud", 2000, 0),
  row("chat", "cloud", 7000, 0),
];

/** The real caller (`WorkerEndpoints.tsx`) builds this from `displayTier`,
 * which is profile-aware. These tests exercise the bar as a dumb renderer, so
 * a plain `tierOf` lookup against `ASSIGNMENTS` is the whole resolver needed
 * -- no active profile is in play here. */
function tierForAssignments(assignments: readonly ModelAssignment[], cloudProvider?: string) {
  return (tag: string): Tier | undefined => {
    const row = assignments.find((r) => r.tag === tag);
    return row ? tierOf(row.target, cloudProvider) : undefined;
  };
}

function renderBar(byTag: readonly UsageByTag[] | undefined = BY_TAG) {
  return render(
    <TokenBar
      byTag={byTag}
      assignments={ASSIGNMENTS}
      tierFor={tierForAssignments(ASSIGNMENTS, "amdoai")}
      days={7}
    />,
  );
}

/** The anchor span `HoverCard` wraps the trigger in -- the element carrying
 * the handlers, and the one a pointer actually enters. */
function anchor() {
  return screen.getByRole("img", { name: /compute share|no model spend/i }).parentElement!;
}

function openCard(): HTMLElement {
  fireEvent.mouseEnter(anchor());
  advance(OPEN_DELAY);
  return screen.getByRole("dialog");
}

/** One tier's block inside the card, found by its heading.
 *
 * Addressed by the tier NAME rather than by position, so a reordering of
 * `TIER_ORDER` fails loudly here instead of silently swapping which figure
 * each assertion is reading. The figures are split across sibling spans in
 * the DOM, so `textContent` on the block is what reads them as the line a
 * person sees. */
function tierBlock(card: HTMLElement, name: string): HTMLElement {
  const heading = within(card).getByText(name);
  return heading.closest("section")!;
}

describe("TokenBar hover", () => {
  it("opens on hover after the delay, titled like the rail's own bar", () => {
    renderBar();

    fireEvent.mouseEnter(anchor());
    // Nothing on contact: the pointer crosses this bar on its way elsewhere.
    expect(screen.queryByRole("dialog")).toBeNull();

    advance(OPEN_DELAY);
    // The same `Token usage -- N days` shape `UsageBar.tsx` uses, so the two
    // bars read as one idea disclosed the same way in two places.
    expect(screen.getByRole("dialog", { name: "Token usage -- 7 days" })).toBeTruthy();
  });

  it("breaks the window down three ways, not two", () => {
    renderBar();
    const card = openCard();

    // The assertion that would fail if `UsageBar`'s two-way `UsageDetail` were
    // reused here: the on-prem block exists at all, and the spend reported
    // under it is NOT folded into Cloud.
    //
    // 10,000 total: 1k laptop, 2k on-prem, 7k cloud. `placement` alone would
    // report 9k cloud and show no on-prem box at all.
    expect(tierBlock(card, "This laptop").textContent).toContain("1K · 10%");
    expect(tierBlock(card, "On-prem server").textContent).toContain("2K · 20%");
    expect(tierBlock(card, "Cloud").textContent).toContain("7K · 70%");
  });

  it("draws exactly four segments, never one per job", () => {
    renderBar();
    // The track is the `role="img"` element itself. Four children, one per
    // tier, even though the fixture has four assigned jobs and three of them
    // spent tokens. The bar used to subdivide each tier into a sliver per job,
    // which at ~250px per column reads as texture rather than as a split; the
    // per-job figures live in the hover card below instead.
    const track = screen.getByRole("img", { name: /compute share/i });
    expect(track.children).toHaveLength(4);
    for (const segment of track.children) expect(segment.children).toHaveLength(0);
  });

  it("sums a tag's spend across both placements", () => {
    // `ModelPanel.tsx:51-53` keys `by_tag` by tag alone, so the second row
    // replaces the first and half the spend disappears -- which happens
    // exactly when a tag is moved between machines inside the window, i.e. on
    // the day someone opens this panel. `tokensByTag` adds them instead.
    render(
      <TokenBar
        byTag={[row("chat", "local", 1000, 0), row("chat", "cloud", 4000, 0)]}
        assignments={ASSIGNMENTS}
        tierFor={tierForAssignments(ASSIGNMENTS, "amdoai")}
        days={7}
      />,
    );
    const card = openCard();
    // 5K, not the 4K a tag-keyed map would report -- and all of it under
    // Cloud, because `chat` is assigned to `amdoai.gpt-6-sol` now (the
    // attribution caveat the card itself states).
    const chat = within(card).getByRole("rowheader", { name: "Chat" });
    expect(chat.parentElement!.textContent).toContain("5K");
    expect(tierBlock(card, "Cloud").textContent).toContain("5K · 100%");
  });

  it("names each job's spend as a share of the whole, not of its own tier", () => {
    renderBar();
    const card = within(openCard());

    // `summarize` is 100% of the on-prem column and 20% of the window. The
    // card says 20%, so a row in a small tier cannot read as the largest line.
    const summarize = card.getByRole("rowheader", { name: "Summarizing" });
    expect(summarize.parentElement!.textContent).toContain("20%");
  });

  it("tells a tier with no spend apart from one with no jobs", () => {
    // `summarize` keeps its on-prem assignment; nothing ran there.
    render(
      <TokenBar
        byTag={[row("chat", "cloud", 7000, 0)]}
        assignments={ASSIGNMENTS}
        tierFor={tierForAssignments(ASSIGNMENTS, "amdoai")}
        days={7}
      />,
    );
    const card = openCard();
    const onprem = tierBlock(card, "On-prem server");
    expect(onprem.textContent).toContain("No spend recorded in this window.");
    // Scoped to the on-prem block specifically: Agent Hub legitimately has no
    // jobs assigned in this fixture (nothing here routes through a profile,
    // so `tierFor` can never resolve to "agenthub"), and its own "No jobs
    // assigned" line must not be mistaken for on-prem's.
    expect(within(onprem).queryByText("No jobs assigned to this machine.")).toBeNull();
  });

  it("says a machine is unassigned rather than merely quiet", () => {
    render(
      <TokenBar
        byTag={[row("chat", "cloud", 7000, 0)]}
        assignments={ASSIGNMENTS.filter((r) => !r.target.startsWith("amdonprem"))}
        tierFor={tierForAssignments(
          ASSIGNMENTS.filter((r) => !r.target.startsWith("amdonprem")),
          "amdoai",
        )}
        days={7}
      />,
    );
    const card = openCard();
    expect(tierBlock(card, "On-prem server").textContent).toContain(
      "No jobs assigned to this machine.",
    );
  });

  it("attributes a tag to Agent Hub when the caller's resolver says so", () => {
    // `tierOf(row.target)` can never answer "agenthub" (`tiers.ts`) -- this is
    // the whole reason `tierFor` is a caller-supplied function rather than a
    // `cloudProvider` string this component would resolve itself. Here the
    // resolver plays the part `displayTier` plays for real, routing `extract`
    // to Agent Hub even though its target is the bare local model name.
    render(
      <TokenBar
        byTag={[row("extract", "local", 1400, 0), row("chat", "cloud", 8600, 0)]}
        assignments={ASSIGNMENTS}
        tierFor={(tag) => (tag === "extract" ? "agenthub" : tierForAssignments(ASSIGNMENTS, "amdoai")(tag))}
        days={7}
      />,
    );
    const card = openCard();
    expect(tierBlock(card, "Agent Hub").textContent).toContain("1.4K · 14%");
    expect(within(card).getByRole("rowheader", { name: "Searching" }).closest("section")).toBe(
      tierBlock(card, "Agent Hub"),
    );
  });

  it("repeats the attribution caveat inside the card", () => {
    renderBar();
    // The card is where someone goes to scrutinise a figure, so it is the
    // worst place to leave out what the figure is not. The bar's own caption
    // is not enough: the card is portalled to `document.body` and can be read
    // with the panel scrolled away.
    expect(within(openCard()).getByText(/shown against the machine it runs on now/i)).toBeTruthy();
  });

  it("keeps the attribution caveat in the card, and off the strip", () => {
    renderBar();
    // It used to be a permanent second line under the bar. That was dropped
    // deliberately -- a standing two-line disclaimer under a six-figure bar
    // reads as noise rather than as a warning -- but it must not be dropped
    // ALTOGETHER, because the card is where someone goes to scrutinise a
    // number and that is exactly when the caveat matters. So: absent from the
    // resting strip, present once the card is open.
    expect(screen.queryByText(/spend from before a job moved/i)).toBeNull();
    expect(screen.getByText(/^Last \d+ days$/)).toBeTruthy();
  });

  it("states the window without needing a hover", () => {
    renderBar();
    // The label sits in the legend, which is part of the hover TRIGGER rather
    // than the card -- so it is inside the anchor element but always
    // rendered. What matters is that no pointer gesture is needed to read the
    // period a figure covers, not where it sits in the DOM.
    expect(screen.getByText(/^Last \d+ days$/)).toBeTruthy();
    expect(screen.queryByText(/spend from before a job moved/i)).toBeNull();
  });
});
