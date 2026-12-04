// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The semantic palette, in one file.
 *
 * Before this, four hues -- emerald, amber, rose and one red -- were spread
 * across ~35 inline literals in 20 files, with three partial chokepoints
 * (`ui/StatusDot`, `ModelPanel`, `lib/priority`) that most sites bypassed.
 * The AMD brand rules land on exactly these colours and have not been ruled on
 * yet, so the next ruling has to be a one-file change rather than another
 * 35-site sweep. That, rather than tidiness, is why this exists.
 *
 * Each tone carries its own reasoning, because the brand rule and the
 * usability rule disagree in two places and a future reader needs to know
 * which way each was called:
 *
 * - **ok** is deliberately *not* a colour. Green is not in the AMD palette at
 *   all, and completion is not a product context, so nothing sanctioned could
 *   replace emerald here. The glyph already says "done"; the ink is ordinary
 *   high-contrast text ink, which is what distinguishes it from `neutral`
 *   (muted grey). `StatusDot` is the only consumer that could collide, and it
 *   is only ever called with `ok` and `warn`.
 *
 * - **warn** is violet, and it is the one place this app deliberately leaves
 *   the AMD palette. It was the corporate gold, which resolved to a tint of
 *   black in light mode -- compliant, but a warning rendered in body-text ink
 *   has lost the thing that makes it a warning. In light mode *no* AMD colour
 *   can legally mark warning text (gold 2.30:1, orange 3.15:1, teal 2.15:1,
 *   all under 4.5:1) and red is Radeon's, so the palette has no answer here.
 *   Amber is the obvious substitute and is rejected twice over: hue 26 degrees
 *   against AMD orange's 19 reads as a tinted brand colour, and orange already
 *   means "runs locally" below. Violet is ~90 degrees from both the error rose
 *   and AMD orange, and no silicon competitor owns purple. See
 *   `--color-warn` in `global.css` for the measurements.
 *
 * - **error** keeps rose, and this is a **known, flagged conflict**. Red is
 *   Radeon's colour per the brand sheet, but an error state that does not read
 *   as an error is a usability regression and arguably a safety one. Recolouring
 *   it to gold would collide with `warn`; recolouring it to `--amd-red #ED1C24`
 *   would be the literal Radeon red used outside Radeon context, which is a
 *   worse violation than leaving it. So it is left alone and raised for a
 *   ruling rather than decided here.
 *
 * - **local** is AMD orange, and this is the one unambiguous brand *win*: local
 *   inference runs on Ryzen AI silicon, and orange owns Ryzen, so this is a
 *   product colour inside its own product context. It also measures better than
 *   what it replaces -- see `cloud` below.
 *
 * - **cloud** stays neutral grey. Not a product, so not a product colour.
 */

/** Semantic ink. */
export const TONE_TEXT = {
  ok: "text-zinc-900 dark:text-ink-heading",
  warn: "text-warn",
  error: "text-rose-600 dark:text-rose-400",
  neutral: "text-zinc-400 dark:text-ink-secondary",
} as const;

/** Semantic fills -- dots, bars, badges.
 *
 * `warn` is `warn`, not `accent`, and the distinction is the WCAG one rather
 * than a stylistic preference: a small mark is a *graphical object* and needs
 * 3:1 against its background (1.4.11). Brand gold on a white field is 2.30:1,
 * so a gold dot or a gold progress bar in light mode is non-compliant -- the
 * same arithmetic that bars gold as text. `--color-warn` resolves per
 * appearance (violet-700 light, violet-400 dark) and clears the text bar in
 * both, so it clears the graphic bar comfortably too.
 *
 * A gold *fill large enough to carry black text inside it* is a different
 * case and keeps `bg-accent` -- see `ui/Button`, the chat bubble, the unread
 * badge. There the 9.14:1 pairing is what makes it legible.
 */
export const TONE_FILL = {
  ok: "bg-zinc-900 dark:bg-ink-primary",
  warn: "bg-warn",
  error: "bg-rose-500",
  // Charcoal surfaces need a brighter mark than the light theme's zinc-400.
  neutral: "bg-zinc-400 dark:bg-mark",
} as const;

export type Tone = keyof typeof TONE_TEXT;

/**
 * Where a model runs, as a colour.
 *
 * `local` was `emerald-500`, and `UsageBar`'s own doc comment records why that
 * was a problem independent of the brand: against the neutral `cloud` series
 * colour the two are near-indistinguishable to a deuteranope, which is why the
 * figures in that strip are plain text ink and the dot beside each is only a
 * cross-reference.
 *
 * AMD orange is a large improvement on that axis, not merely a lateral brand
 * swap. Simulating deuteranopia (Vienot 1999) and measuring CIELab deltaE
 * against the new `zinc-400` #6B6B6B:
 *
 *     emerald-500 #10B981   dE = 24.4
 *     AMD orange  #F26522   dE = 70.9
 *
 * **Text and fill deliberately disagree, and that is the point.** Measured:
 * #F26522 is 3.15:1 on white and 6.66:1 on black.
 *
 * - 3.15:1 clears the 3:1 bar for a *graphical object* (WCAG 1.4.11), so the
 *   orange is used for the bar segments and the dots -- `PLACEMENT_FILL`.
 * - 3.15:1 does **not** clear the 4.5:1 bar for *text*, so the placement label
 *   and the Cloud/Desktop glyphs stay on the neutral ink ramp --
 *   `PLACEMENT_TEXT`. Orange text on a white panel would be non-compliant, and
 *   it is the obvious thing to reach for once the fill is orange.
 *
 * Nothing is lost by that split, because colour was never carrying the meaning
 * here: the row says "Local" or "Cloud" in words, the glyph differs in shape,
 * and `UsageBar` already renders every figure in plain ink with the dot as a
 * cross-reference only. Keeping the text neutral *is* the never-by-colour-
 * alone rule rather than a concession to it.
 *
 * For the record on the colour this replaces: emerald-500 was 2.54:1 on white
 * and cleared neither bar, so orange-as-a-fill is a strict improvement rather
 * than a new exception.
 */
export const PLACEMENT_TEXT = {
  cloud: "text-zinc-400 dark:text-ink-secondary",
  local: "text-zinc-900 dark:text-ink-heading",
} as const;
export const PLACEMENT_FILL = { cloud: "bg-zinc-400 dark:bg-mark", local: "bg-amd-orange" } as const;
