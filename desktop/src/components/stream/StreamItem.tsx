// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, type ReactNode } from "react";
import type { Icon } from "@phosphor-icons/react";
import { Timestamp } from "../ui/Timestamp";

/**
 * The wrapper every stream entry renders inside: the time slot, the icon slot
 * and the spacing rhythm, and nothing about what kind of entry it holds.
 *
 * **This is the piece #113 extends.** The issue asks for "basic elements to
 * display time... then specialized based on the data"; this is the basic
 * element. A new block kind is a new adapter in `lib/stream.ts` plus a new
 * child here -- the time slot, the rhythm and the ordering are all already
 * written, which is the whole point of splitting it out rather than letting
 * each entry draw its own header.
 *
 * **The icon slot is what makes an entry read as a notification rather than a
 * chat message.** #113's favorite-task entry asks for exactly that -- "so the
 * user can tell the system did something for them" -- and the distinction only
 * works while some kinds deliberately carry *no* icon. Which kind gets which
 * glyph is not decided here: this renders what it is given, and `Stream.tsx`
 * owns the one exhaustive table. An entry with no icon keeps the same vertical
 * rhythm as one with it, because the slot's `min-h-4` row is sized by the row,
 * not by its contents.
 *
 * `data-stream-entry`, `data-stream-time` and `data-stream-icon` are a declared
 * contract this component owns, so tests assert on them rather than on Tailwind
 * utilities -- a class query breaks the moment anything nests, and says nothing
 * about intent when it does. The glyph is `aria-hidden`: it is a redundant cue
 * beside text that already says what happened, the same rule `PlacementMarker`
 * follows.
 *
 * `memo` is load-bearing rather than hygiene: `useSyncState().live` is rebuilt
 * per progress event, and a 663-item index build emits per item. Without this
 * every tick of a sync re-renders every exchange in the thread, each with its
 * own `Markdown` subtree.
 */
export const StreamItem = memo(function StreamItem({
  kind,
  at,
  icon: Glyph,
  timeRow = true,
  children,
}: {
  kind: string;
  at: string | null;
  /** Omitted means this kind is not a notification. See `ENTRY_ICON`. */
  icon?: Icon | null;
  /** `false` only for a kind that can never have a time or an icon and opens
   * with its own label -- the #113 state cards. For those the reserved row is
   * pure blank space that reads as a gap between the cards. */
  timeRow?: boolean;
  children: ReactNode;
}) {
  return (
    <li data-stream-entry={kind} className="px-6 py-2">
      {/* The slot is rendered whether or not it has a time or an icon, so the
          rhythm of the column does not change when an unstamped or iconless
          entry appears. */}
      {timeRow && (
        <div className="mb-1 min-h-4 flex items-center gap-1.5">
          {Glyph && (
            <span
              data-stream-icon
              className="shrink-0 flex items-center text-zinc-500 dark:text-ink-secondary"
            >
              {/* Filled, to match the star the rest of the app draws for the
                  current task (`NextUpCard`, `CurrentTaskCard`). */}
              <Glyph size={13} weight="fill" aria-hidden="true" />
            </span>
          )}
          <Timestamp at={at} />
        </div>
      )}
      {children}
    </li>
  );
});
