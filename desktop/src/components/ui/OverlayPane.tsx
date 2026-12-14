// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "@phosphor-icons/react";

interface Props {
  /** The line that says what this is about. Required: an overlay with no
   * heading is a box that appeared for no stated reason. */
  title: string;
  header?: ReactNode;
  /** A second, quieter line. Optional. A node rather than a string so a
   * consumer can emphasise part of it -- the wizard's `title` is the same
   * word on every screen, so which connector it is has to be legible here. */
  detail?: ReactNode;
  /** Rendered to the left of the title -- a status dot, a warning glyph. */
  icon?: ReactNode;
  /** Pinned to the bottom, right-aligned. Buttons go here. */
  actions?: ReactNode;
  /**
   * How this closes, or `undefined` for an overlay that cannot be dismissed.
   *
   * Absent is a real state, not an omission: a download in progress has no
   * sensible "close", and giving one anyway means a backdrop click silently
   * abandons something the user asked for. When it is absent the backdrop,
   * the `X` and `Esc` all do nothing, consistently -- rather than two of the
   * three working.
   */
  onClose?: () => void;
  width?: number;
  children?: ReactNode;
}

/**
 * A centred pane over a dimmed backdrop, holding whatever it is given.
 *
 * **This knows nothing about what it shows.** It is the surface the app's
 * notifications, prompts and onboarding steps are built on, and the moment it
 * learns about any one of them it stops being reusable for the next. The
 * thing that *does* know -- which model is missing, what to offer -- is a
 * component passed in as `children`.
 *
 * Deliberately not `Modal`, and deliberately not a change to it. `Modal`
 * hosts a *view* the user navigated to: it scrolls, it is wide, its header is
 * a page title, and it is always dismissible because the user opened it. This
 * hosts something that arrived unbidden and may be mid-flight -- so it is
 * narrow, it does not scroll by default, and dismissal is optional. Merging
 * the two would mean one component with a flag for each of those differences.
 *
 * The treatment is the app's floating-panel one, the same as `Modal` and
 * every menu in the main window: `rounded-xl`, a 1px zinc border, white on
 * `zinc-900`, `shadow-xl`.
 */
export function OverlayPane({
  title,
  header,
  detail,
  icon,
  actions,
  onClose,
  width = 420,
  children,
}: Props) {
  useEffect(() => {
    if (!onClose) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return createPortal(
    <div
      onClick={onClose}
      // Above `Modal`'s z-40: a notification that arrives while Settings is
      // open is about something the user just did, and rendering it behind
      // the dialog would leave it invisible with the app apparently frozen.
      // Roughly double the previous 40/60 dim. At that strength the window
      // behind stayed legible enough to read, so the pane did not clearly own
      // the screen -- and both consumers arrive unbidden and want attention.
      className="fixed inset-0 z-50 bg-zinc-900/70 dark:bg-black/80 flex items-center justify-center p-10"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
        style={{ width }}
        className="max-w-full flex flex-col rounded-xl border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-xl"
      >
        <div className="flex items-start gap-3 px-5 pt-5">
          {icon && <div className="shrink-0 mt-0.5">{icon}</div>}
          <div className="min-w-0 flex-1">
            {header ?? <h2 className="text-base font-semibold tracking-tight">{title}</h2>}
            {detail && (
              <p className="text-sm text-zinc-500 dark:text-ink-secondary mt-1">{detail}</p>
            )}
          </div>
          {onClose && (
            <button
              onClick={onClose}
              aria-label="Close"
              className={`shrink-0 text-zinc-400 dark:text-ink-secondary hover:text-zinc-700 dark:hover:text-ink-primary ${header ? "mt-2" : ""}`}
            >
              <X size={16} />
            </button>
          )}
        </div>

        {children && <div className={header ? "px-5" : "px-5 pt-5"}>{children}</div>}

        {actions && (
          <div className="flex justify-end gap-2 px-5 py-5 mt-1">{actions}</div>
        )}
      </div>
    </div>,
    document.body,
  );
}
