// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { fuzzyFilter, fuzzyScore, matchRanges } from "./fuzzy";

describe("fuzzyScore", () => {
  it("matches every term, in any order", () => {
    const title = "Reply to Dana about the Q4 budget";
    expect(fuzzyScore("budget dana", title)).not.toBeNull();
    // One unmatched term sinks the whole query.
    expect(fuzzyScore("dana zebra", title)).toBeNull();
  });

  it("ranks a word-start substring above a mid-word one", () => {
    const start = fuzzyScore("ship", "ship the release") as number;
    const middle = fuzzyScore("ship", "relationship notes") as number;
    expect(start).toBeGreaterThan(middle);
  });

  it("needs each term as written: scattered letters are not a match", () => {
    // The reported bug: "devlab" matched tasks whose snippets merely contain
    // d..e..v..l..a..b in order.
    expect(fuzzyScore("devlab", "Review DevLab Update")).not.toBeNull();
    expect(fuzzyScore("devlab", "Decide on the CSP rule; every lab task")).toBeNull();
    expect(fuzzyScore("swspl", "SWSPLAT-24194")).not.toBeNull();
  });
  it("ignores case and accents", () => {
    expect(fuzzyScore("rene", "Réné's RFC")).not.toBeNull();
    expect(fuzzyScore("RÉNÉ", "rene's rfc")).not.toBeNull();
  });
});

describe("fuzzyFilter", () => {
  const text = (s: string) => s;

  it("returns the input unchanged for an empty query", () => {
    const items = ["b", "a", "c"];
    expect(fuzzyFilter(items, "   ", text)).toEqual(items);
  });

  it("drops non-matches and puts the best match first", () => {
    expect(fuzzyFilter(["Look memory regression", "Unrelated", "LMR in title", "File LMR expense"], "lmr", text)).toEqual([
      "LMR in title",
      "File LMR expense",
    ]);
  });

  it("keeps input order among ties", () => {
    // The nav passes tasks sorted by priority; equal scores must not reshuffle them.
    expect(fuzzyFilter(["budget two", "budget one", "budget three"], "budget", text)).toEqual([
      "budget two",
      "budget one",
      "budget three",
    ]);
  });
});

describe("matchRanges: what a search highlight paints", () => {
  it("marks every substring occurrence of every term, merged and in order", () => {
    expect(matchRanges("dana budget", "Dana's budget, Dana")).toEqual([
      [0, 4],
      [7, 13],
      [15, 19],
    ]);
  });

  it("maps positions back through case and accents", () => {
    const text = "Café menu";
    const [[start, end]] = matchRanges("cafe", text);
    expect(text.slice(start, end)).toBe("Café");
  });

  it("marks nothing for an empty query or a term that does not match", () => {
    expect(matchRanges("", "anything")).toEqual([]);
    expect(matchRanges("zzz", "anything")).toEqual([]);
  });
});