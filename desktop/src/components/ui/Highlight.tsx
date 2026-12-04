// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useContext } from "react";
import { matchRanges } from "../../lib/fuzzy";

/** The task search's text, for highlighting where it matched. `App` owns it
 * and provides it around the nav and the chat, so a search lights up the
 * words in the list and in the open task's details alike. Empty means no
 * search, and nothing is marked. */
export const SearchQueryContext = createContext("");

/**
 * `text`, with whatever the current task search matched in it marked.
 *
 * The ranges come from `lib/fuzzy.matchRanges`: where a search term appears
 * as written. Black on
 * a translucent gold fill: the accent fill may carry dark ink, never white
 * (`tests/test_design_tokens.py`).
 */
export function Highlight({ text }: { text: string | null | undefined }) {
  const query = useContext(SearchQueryContext);
  if (!text) return null;
  const ranges = query.trim() ? matchRanges(query, text) : [];
  if (ranges.length === 0) return <>{text}</>;

  const parts: React.ReactNode[] = [];
  let at = 0;
  ranges.forEach(([start, end], i) => {
    if (start > at) parts.push(text.slice(at, start));
    parts.push(
      <mark key={i} className="rounded-sm bg-accent/40 text-inherit dark:bg-accent dark:text-zinc-950">
        {text.slice(start, end)}
      </mark>,
    );
    at = end;
  });
  if (at < text.length) parts.push(text.slice(at));
  return <>{parts}</>;
}
