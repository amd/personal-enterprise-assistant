// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Client-side fuzzy search over the open task list. Pure, so the ranking is
// tested once here rather than through the rendered nav.
//
// Deliberately small: the list is a few hundred rows already in memory, so a
// scan per keystroke is cheaper than any index, and nothing here touches the
// database (`search/` is the agent's retrieval, a different job).

/**
 * How well `query` matches `text`, or null for no match. Higher is better.
 *
 * Every whitespace-separated term of the query must appear in the text, in
 * any order -- "dana budget" finds "Reply to Dana about the Q4 budget". A term
 * at a word start ranks higher. Case and accents are ignored.
 *
 * Substrings only. It used to fall back to an in-order subsequence, so a typo
 * would still land -- but over a task's thread snippet and detail, the letters
 * of almost any word turn up in order somewhere: "devlab" matched 52 tasks,
 * nearly all of them about something else.
 */
export function fuzzyScore(query: string, text: string): number | null {
  const terms = normalize(query).split(/\s+/).filter(Boolean);
  if (terms.length === 0) return 0;
  const haystack = normalize(text);
  let total = 0;
  for (const term of terms) {
    const score = termScore(term, haystack);
    if (score === null) return null;
    total += score;
  }
  return total;
}

function termScore(term: string, haystack: string): number | null {
  const at = haystack.indexOf(term);
  if (at === -1) return null;
  const wordStart = at === 0 || /[^a-z0-9]/.test(haystack[at - 1]);
  return 100 + term.length * 2 + (wordStart ? 50 : 0);
}
function normalize(value: string): string {
  return value
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

/**
 * The items matching `query`, best first; ties keep their input order, so a
 * list already sorted by priority stays in priority order among equals. An
 * empty query returns the input unchanged.
 */
export function fuzzyFilter<T>(
  items: readonly T[],
  query: string,
  textOf: (item: T) => string,
): T[] {
  if (!query.trim()) return [...items];
  return items
    .map((item, index) => ({ item, index, score: fuzzyScore(query, textOf(item)) }))
    .filter((r): r is { item: T; index: number; score: number } => r.score !== null)
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .map((r) => r.item);
}

/**
 * Where `query` matches `text`, as sorted, merged `[start, end)` ranges into
 * the *original* string -- what a search highlight paints: every occurrence\n * of every term. Case and
 * accents are ignored, and positions map back through the normalisation, so
 * "cafe" highlights all four letters of "Café".
 */
export function matchRanges(query: string, text: string): [number, number][] {
  const terms = normalize(query).split(/\s+/).filter(Boolean);
  if (terms.length === 0 || !text) return [];
  // One normalised character per entry, with the original index it came from.
  let haystack = "";
  const origin: number[] = [];
  for (let i = 0; i < text.length; i++) {
    for (const ch of normalize(text[i])) {
      haystack += ch;
      origin.push(i);
    }
  }
  const hits: [number, number][] = [];
  const span = (from: number, to: number) => hits.push([origin[from], origin[to - 1] + 1]);
  for (const term of terms) {
    let at = haystack.indexOf(term);
    while (at !== -1) {
      span(at, at + term.length);
      at = haystack.indexOf(term, at + term.length);
    }
  }
  hits.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const [s, e] of hits) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else merged.push([s, e]);
  }
  return merged;
}