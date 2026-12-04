// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useActivityLog } from "../hooks/useApi";
import { windowActivity } from "../lib/activity";
import { formatTime } from "../lib/time";
import { ErrorBanner } from "./ui/ErrorBanner";
import { SkeletonLines } from "./ui/Skeleton";
import type { ActivityEntry } from "../lib/types";

/**
 * What the app actually did, for the sync button's hover card.
 *
 * Read-only by construction: there is no button, link or focusable node
 * anywhere below here, because the card is a disclosure and not a control.
 *
 * **It owns its own query deliberately** -- do not hoist `useActivityLog` into
 * `ResyncButton`. `HoverCard` renders its children only inside
 * `{open && box && createPortal(...)}`, so this component mounts when the card
 * opens and the query never runs while the card is shut. Hoisting it would
 * fetch on every render of the rail instead. `UsageBar` reads differently only
 * because that strip is always mounted.
 */
export function ActivityLogCard() {
  const { data, isLoading, isError, error } = useActivityLog();

  // Order matters. The error branch comes first and renders the banner ALONE:
  // react-query can hold a previous `data` alongside an error, and a stale list
  // beside a failure message is the one thing the card must never show -- it
  // would read as "here is what happened", from a call that did not happen.
  if (isError) return <ErrorBanner error={error} />;
  if (isLoading) return <SkeletonLines count={5} />;

  const entries = windowActivity(data ?? []);

  if (entries.length === 0) {
    return (
      <p className="px-3 py-2.5 text-[11px] text-zinc-500 dark:text-ink-secondary">
        No activity in the last 24 hours.
      </p>
    );
  }

  return (
    <ul className="px-3 py-2 text-[11px] space-y-1.5">
      {entries.map((entry) => (
        <Row key={`${entry.at}-${entry.task}`} entry={entry} />
      ))}
    </ul>
  );
}

/** `<local time>  <detail>`, in two columns.
 *
 * `task` is carried in the data and available here, but is deliberately NOT
 * printed: the line is meant to read as a sentence about what happened, and a
 * `outlook_mail` prefix turns it back into a log.
 *
 * The time does not shrink and the detail wraps, so a long detail wraps inside
 * the card instead of widening it. (The card's own width and height are clamped
 * to the viewport by `HoverCard.place()`; nothing here needs to repeat that.)
 */
function Row({ entry }: { entry: ActivityEntry }) {
  return (
    <li className="flex gap-3">
      {/* A FIXED, right-aligned column, not a shrink-wrapped one: "12:05 AM" is
          wider than "8:48 AM", so a content-sized span starts every detail at a
          different x and the column of text visibly steps in and out.

          `w-14` is 56px, and it has to clear the widest string `formatTime`
          produces ("12:05 AM" / "10:00 AM") in the face `--font-sans` actually
          resolves to. That is now the OS face, not a bundled one: Windows 11
          paints Segoe UI Variable Text and older WebView2 builds fall back to
          Segoe UI. Measured from each font's own metrics at the list's 11px,
          digits pinned to the widest as `tabular-nums` does: both faces give
          46.09px for both strings, so there is 9.9px to spare. `w-12` (48px)
          would clear it too, but only by 1.9px -- not enough margin for a
          machine whose system face is neither Segoe.

          The space after the time is a real text node, not the flex `gap`.
          `gap` is layout and contributes nothing to `textContent`, so without
          it the row copies and reads out as "7:00 AMfound 20 new emails" --
          the one string a user or a screen reader actually takes away. It costs
          nothing visually: a trailing space is dropped at the end of a line box,
          so it does not push the time off its right edge. */}
      <span className="w-14 shrink-0 whitespace-nowrap text-right tabular-nums text-zinc-500 dark:text-ink-secondary">
        {formatTime(entry.at)}{" "}
      </span>
      {/* `detail` is a plain JSX child, and must stay one. Once `/logs` is
          real it carries mail subjects and Jira summaries -- text an outsider
          chooses. React escapes a text node, so a crafted subject renders as
          characters. Rendering it through `ui/Markdown.tsx` would not:
          that component intercepts link clicks and calls `openUrl`
          (`Markdown.tsx:2,42`), so `[click](https://evil)` in a mail subject
          becomes a link that opens an attacker's URL in the system browser. */}
      <span className="min-w-0 break-words">{entry.detail}</span>
    </li>
  );
}
