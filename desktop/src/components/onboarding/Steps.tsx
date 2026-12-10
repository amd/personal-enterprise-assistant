// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Check } from "@phosphor-icons/react";
import type { ReactNode } from "react";

/**
 * The numbered-step scaffolding every connect screen is laid out on.
 *
 * **The label is the instruction.** Each step says what that step does in a
 * handful of words, and the body below it is the control that does it -- a
 * code to copy, a field to paste into, a button to press. Prose under a step
 * repeating its own label is what made the first version of this screen read
 * as a wall of text.
 *
 * It lives here rather than inside one screen because Microsoft, GitHub and
 * Jira must be numbered identically; a second implementation drifts.
 *
 * **Every colour is a semantic token -- `accent` and the `zinc` scale, never
 * a literal.** AMD branding arrives by *redefining* those variables in
 * `styles/global.css`, so a hardcoded hex would be off-palette today and
 * fighting the real token tomorrow. Being palette-agnostic is how this screen
 * is on-brand.
 *
 * **The numeral never takes its colour from `accent`** -- not as white on an
 * accent fill, and not as accent text either. Both fail the same way and for
 * the same reason: white on today's blue passes contrast and white on a gold
 * passes nothing, and accent *text* on the pane's white background inverts
 * that trap rather than escaping it -- a gold numeral on white is about 2:1.
 * There is no `accent-ink` token to lean on. So the circle is a neutral fill
 * from the `zinc` scale, which is legible whatever `--color-accent` becomes,
 * and `accent` appears only as the current step's ring: a 2px shape, where a
 * low-contrast hue is an emphasis rather than something to read.
 *
 * **State is never colour alone** (Apple HIG): the current step also darkens
 * its numeral, and a done step swaps the numeral for a check glyph, so both
 * read in monochrome. The circles are decorative -- nothing here is
 * clickable, so nothing depends on their size as a hit target.
 */

type State = "todo" | "current" | "done";

/** Neutral fills; `accent` only ever as a ring -- see the module docstring. */
const CIRCLE: Record<State, string> = {
  todo: "bg-zinc-100 dark:bg-surface-hover text-zinc-500 dark:text-ink-secondary",
  current:
    "bg-zinc-200 dark:bg-surface-hover text-zinc-900 dark:text-ink-primary ring-2 ring-accent ring-offset-2 ring-offset-white dark:ring-offset-zinc-900",
  done: "bg-zinc-100 dark:bg-surface-hover text-zinc-700 dark:text-ink-primary",
};

export function Steps({ children }: { children: ReactNode }) {
  // Larger than the gap inside a step, which is what says these are discrete
  // actions rather than one flowing paragraph. 28 rather than 32: the three
  // gaps are 96px of a ~426px viewport, and the difference between the two
  // is not visible where the difference between fitting step three's button
  // and cutting it in half very much is.
  return <ol className="space-y-7">{children}</ol>;
}

export function Step({
  n,
  label,
  state = "todo",
  children,
}: {
  n: number;
  label: string;
  state?: State;
  children?: ReactNode;
}) {
  return (
    <li className="flex gap-4">
      <span
        aria-hidden
        className={`shrink-0 grid place-items-center w-10 h-10 rounded-full text-base font-semibold tabular-nums ${CIRCLE[state]}`}
      >
        {state === "done" ? <Check size={18} weight="bold" /> : n}
      </span>
      {/* The label box is at least the circle's own 2.5rem and centres its
          content, so a one-line label sits on the numeral's optical centre --
          rather than `items-start`, which leaves a 40px circle floating well
          above a 15px cap height. `min-h` and not `leading-10`: a label that
          ever wraps would otherwise get an 80px line box. Everything below
          shares the label's left edge, so there is one rail for the circles
          and one for their content. */}
      <div className="min-w-0 flex-1">
        <p className="flex items-center min-h-10 text-[15px] font-semibold leading-6 tracking-tight">
          {label}
        </p>
        {children && <div className="mt-2">{children}</div>}
      </div>
    </li>
  );
}
