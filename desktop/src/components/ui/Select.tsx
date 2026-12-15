// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { CaretDown, Check } from "@phosphor-icons/react";
import { useHoverCardHold } from "./HoverCard";

export interface SelectOption {
  value: string;
  /** Shown in the button and the list. Defaults to `value`. */
  label?: string;
  /** Drawn to the left of the label in both places -- the point of this
   * component over a native `<select>`, which cannot render one. */
  icon?: ReactNode;
  /** Secondary text on the right of the row, e.g. a qualifier. */
  hint?: string;
  /** Full accessible name when the visual label is deliberately compact. */
  ariaLabel?: string;
  /** Full identifier exposed on hover when the visual label is compact. */
  title?: string;
  /** Draw a rule above this row, separating it from the group before it. */
  dividedAbove?: boolean;
}

interface Props {
  value: string;
  options: SelectOption[];
  /** Omit for a read-only picker: the menu still opens and can be browsed,
   * but choosing a row only closes it. */
  onChange?: (value: string) => void;
  /** Refuse input while a choice is being applied. Distinct from omitting
   * `onChange`: that one is browsable and this one is busy, so the menu does
   * not open at all rather than opening and doing nothing. */
  disabled?: boolean;
  ariaLabel: string;
  className?: string;
  /** Drawn in the button instead of the selected option's label -- for a
   * menu whose button is an action ("Move") rather than a current value, or
   * a current value that is deliberately not one of the choices. */
  display?: ReactNode;
  /** A visible outline at rest, not only on hover, for a control that has to
   * read as a control in a block of prose. */
  bordered?: boolean;
  /** Additional screen-reader context without changing the control's name. */
  ariaDescription?: string;
  /** Shown on hover when a compact visible display omits identifying detail. */
  title?: string;
}

const EDGE = 8;
const MAX_MENU_HEIGHT = 280;

/**
 * A dropdown that can show an icon per option.
 *
 * A native `<select>` renders options as plain text, so "is this model local
 * or in the cloud" -- the one thing worth knowing while picking one -- could
 * only be read off the closed button, never off the choices. This draws the
 * same rows the app draws everywhere else.
 *
 * The menu is portalled because this is used inside a HoverCard, whose body
 * scrolls and therefore clips; `useHoverCardHold` keeps that card open while
 * the menu is up, since the pointer moving into a portalled menu otherwise
 * reads as leaving the card.
 */
export function Select({
  value,
  options,
  onChange,
  disabled = false,
  ariaLabel,
  className = "",
  display,
  bordered = false,
  ariaDescription,
  title,
}: Props) {
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const descriptionId = useId();
  const [open, setOpen] = useState(false);
  const [box, setBox] = useState<{ left: number; top: number; width: number } | null>(null);
  const hold = useHoverCardHold();

  const selected = options.find((option) => option.value === value);

  useEffect(() => {
    hold(open);
    return () => hold(false);
  }, [open, hold]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target;
      if (!(target instanceof Node)) return;
      if (menuRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPointerDown, true);
    };
  }, [open]);

  function toggle(): void {
    const rect = buttonRef.current?.getBoundingClientRect();
    if (!rect) return;
    // Open upward when there is not room below, so a row near the bottom of
    // a list does not drop its menu off the window.
    const below = window.innerHeight - rect.bottom - EDGE;
    const height = Math.min(MAX_MENU_HEIGHT, options.length * 32 + 8);
    setBox({
      left: Math.min(rect.left, window.innerWidth - rect.width - EDGE),
      top: below >= height ? rect.bottom + 4 : Math.max(EDGE, rect.top - height - 4),
      // Wide enough that a model name and its placement sit on one line --
      // the names here are long, and a wrapped option reads as two.
      width: Math.max(rect.width, 240),
    });
    setOpen((v) => !v);
  }

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        disabled={disabled}
        aria-label={ariaLabel}
        aria-describedby={ariaDescription ? descriptionId : undefined}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={title}
        className={`flex items-center gap-1.5 rounded px-1 py-0.5 border ${
          bordered ? "border-zinc-300 dark:border-control px-2" : "border-transparent"
        } hover:border-zinc-300 dark:hover:border-control hover:bg-zinc-50 dark:hover:bg-surface-hover transition-colors disabled:opacity-50 disabled:pointer-events-none ${className}`}
      >
        {display ?? (
          <>
            {selected?.icon}
            <span className="truncate">{selected?.label ?? value}</span>
          </>
        )}
        <CaretDown
          size={10}
          className={`text-zinc-400 dark:text-ink-secondary shrink-0 transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>
      {ariaDescription && <span id={descriptionId} className="sr-only">{ariaDescription}</span>}

      {open &&
        box &&
        createPortal(
          <div
            ref={menuRef}
            role="listbox"
            aria-label={ariaLabel}
            style={{ left: box.left, top: box.top, width: box.width, maxHeight: MAX_MENU_HEIGHT }}
            // The menu is portalled to <body>, so it inherits none of the
            // typography of the table it belongs to -- it has to set its own
            // or it renders at the app's base size, several steps too large.
            className="fixed z-[60] overflow-y-auto rounded-lg border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-lg py-1 text-xs"
          >
            {options.map((option) => (
              <button
                key={option.value}
                type="button"
                role="option"
                aria-selected={option.value === value}
                aria-label={option.ariaLabel}
                title={option.title}
                onClick={() => {
                  onChange?.(option.value);
                  setOpen(false);
                }}
                className={`w-full flex items-center gap-2 px-2.5 py-1.5 text-left hover:bg-zinc-100 dark:hover:bg-surface-hover transition-colors ${
                  option.dividedAbove
                    ? "border-t border-zinc-200 dark:border-separator mt-1 pt-2"
                    : ""
                }`}
              >
                {option.icon}
                <span className="flex-1 truncate">{option.label ?? option.value}</span>
                {option.hint && (
                  <span className="text-zinc-400 dark:text-ink-secondary shrink-0">{option.hint}</span>
                )}
                {option.value === value && (
                  <Check size={11} className="text-accent-ink shrink-0" />
                )}
              </button>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}
