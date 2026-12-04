// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { X } from "@phosphor-icons/react";
import { AgendaPanel } from "./AgendaPanel";
import { ModelPanel } from "./ModelPanel";
import { UsageBar } from "./UsageBar";
import { DemoTaskList } from "./DemoTaskList";
import { ApprovalsView } from "./views/ApprovalsView";
import { useDemoMode } from "../hooks/useDemoMode";
import type { CalendarEvent } from "../lib/types";

/** What has temporarily taken the pane over. `null` is the resting state: the
 * day's agenda, which is what this pane is for.
 *
 * A tagged union at one member on purpose: borrowing the pane is the pane's
 * extension point, and a boolean would have to be unwound again the next time
 * something else borrows it. */
export type SidePanel = { kind: "approvals" } | null;

interface Props {
  panel: SidePanel;
  onClose: () => void;
  onProposalMade: () => void;
  onMoveEvent: (event: CalendarEvent) => void;
}

/**
 * The side pane: the day's calendar, and the approvals that borrow it -- plus,
 * with the demo switch on, the day's tasks above the calendar.
 *
 * The task list is the left navigation (`TaskNav`). The demo list here
 * (`DemoTaskList`) shows the day at a glance the way the pane did before the
 * list moved -- two thirds of a 480px pane -- and is a display only.
 *
 * Demo off, the pane is the calendar at 320px, with Jobs and the token usage
 * strip beneath it.
 */
export function RightDock({
  panel,
  onClose,
  onProposalMade,
  onMoveEvent,
}: Props) {
  const demo = useDemoMode();

  return (
    // Two complete literals: an interpolated `w-[${n}px]` emits no CSS under
    // Tailwind v4. `tests/test_design_tokens.py` pins both, and App's grid
    // track for this pane changes with them.
    <aside
      className={`border-l border-zinc-200 dark:border-separator flex flex-col bg-zinc-50/50 dark:bg-surface-recessed shrink-0 min-h-0 ${
        demo.enabled ? "w-[480px]" : "w-[320px] max-[1152px]:w-[224px]"
      }`}
    >
      {panel && (
        <div className="flex items-center justify-between px-3 py-2 border-b border-zinc-200 dark:border-separator shrink-0">
          <span className="text-xs font-medium">Approvals</span>
          <button
            onClick={onClose}
            aria-label="Close"
            className="text-zinc-400 dark:text-ink-secondary hover:text-zinc-700 dark:hover:text-ink-primary"
          >
            <X size={14} />
          </button>
        </div>
      )}

      {/* A borrow yields the WHOLE pane, and that is a security property
          rather than a layout preference: `POST /approvals/{id}/approve` is
          the human confirmation the calendar gate is built around, so the
          preview is the consent surface and must not share the pane -- not
          with the agenda, and not with the demo list.

          The agenda is hidden rather than unmounted, because its scroll
          position is expensive to lose: it is a 1344px timeline anchored on
          the current minute, and remounting it replays the glide. The demo
          list is unmounted instead; it opens at the top, so there is no
          position worth keeping. */}
      {demo.enabled && !panel && (
        <section aria-label="Task list" className="flex-1 min-h-0 flex flex-col">
          <h2 className="px-3 py-2 text-xs font-medium border-b border-zinc-200 dark:border-separator shrink-0">
            Task List
          </h2>
          <div className="flex-1 min-h-0 overflow-y-auto px-3">
            <DemoTaskList />
          </div>
        </section>
      )}

      {/* With the demo list above, the agenda is a third of the pane;
          otherwise all of it. Its non-timeline states scroll inside the
          strip, so a short window does not need a fixed height here. */}
      <div
        className={
          panel
            ? "hidden"
            : demo.enabled
              ? "basis-1/3 shrink-0 flex flex-col min-h-0 border-t border-zinc-200 dark:border-separator"
              : "flex flex-col flex-1 min-h-0"
        }
      >
        <AgendaPanel onMove={onMoveEvent} onProposed={onProposalMade} />
      </div>

      {/* Jobs (which model runs what) and the token usage strip, under the
          calendar. Unmounted, not hidden, whenever they are not shown: both
          poll every 60s. Not in demo mode, where the hero panel shows the
          same two answers, and not while approvals has the pane. */}
      {!demo.enabled && !panel && (
        <div className="shrink-0 border-t border-zinc-200 dark:border-separator">
          <div className="px-3 py-2">
            <ModelPanel />
          </div>
          <div className="min-h-[var(--shell-footer-height)] flex flex-col justify-center border-t border-zinc-200 dark:border-separator px-3 py-1">
            <UsageBar />
          </div>
        </div>
      )}

      {panel?.kind === "approvals" && (
        <div className="flex-1 min-h-0 overflow-y-auto">
          <ApprovalsView compact />
        </div>
      )}
    </aside>
  );
}
