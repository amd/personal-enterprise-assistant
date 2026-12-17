// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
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
  /** Filters the menu by its visible and full option names. */
  searchable?: boolean;
}

const EDGE = 8;
const MAX_MENU_HEIGHT = 280;

function matchingOptions(options: readonly SelectOption[], query: string, searchable: boolean): SelectOption[] {
  const term = query.trim().toLocaleLowerCase();
  if (!searchable || !term) return [...options];
  return options.filter((option) => [option.value, option.label, option.ariaLabel]
    .filter((text): text is string => typeof text === "string")
    .some((text) => text.toLocaleLowerCase().includes(term)));
}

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
  searchable = false,
}: Props) {
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const activeOptionRef = useRef<HTMLButtonElement>(null);
  const descriptionId = useId();
  const listboxId = useId();
  const [open, setOpen] = useState(false);
  const [box, setBox] = useState<{ left: number; top: number; width: number } | null>(null);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const hold = useHoverCardHold();

  const selected = options.find((option) => option.value === value);
  const visibleOptions = useMemo(
    () => matchingOptions(options, query, searchable),
    [options, query, searchable],
  );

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
    const onFocusIn = (e: FocusEvent) => {
      const target = e.target;
      if (!(target instanceof Node)) return;
      if (menuRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPointerDown, true);
    if (searchable) window.addEventListener("focusin", onFocusIn);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPointerDown, true);
      if (searchable) window.removeEventListener("focusin", onFocusIn);
    };
  }, [open, searchable]);

  useEffect(() => {
    if (open && searchable) searchRef.current?.focus();
  }, [open, searchable]);

  useEffect(() => {
    if (open && searchable) activeOptionRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [activeIndex, open, searchable, visibleOptions]);

  function close(): void {
    setOpen(false);
    if (searchable) buttonRef.current?.focus();
  }

  function choose(option: SelectOption): void {
    onChange?.(option.value);
    close();
  }

  function setInitialActive(nextOptions: readonly SelectOption[]): void {
    const selectedIndex = nextOptions.findIndex((option) => option.value === value);
    setActiveIndex(selectedIndex >= 0 ? selectedIndex : 0);
  }

  function toggle(): void {
    if (open) {
      setOpen(false);
      return;
    }
    const rect = buttonRef.current?.getBoundingClientRect();
    if (!rect) return;
    // Open upward when there is not room below, so a row near the bottom of
    // a list does not drop its menu off the window.
    const below = window.innerHeight - rect.bottom - EDGE;
    const height = Math.min(MAX_MENU_HEIGHT, options.length * 32 + 8 + (searchable ? 40 : 0));
    setQuery("");
    setInitialActive(options);
    setBox({
      left: Math.min(rect.left, window.innerWidth - rect.width - EDGE),
      top: below >= height ? rect.bottom + 4 : Math.max(EDGE, rect.top - height - 4),
      // Wide enough that a model name and its placement sit on one line --
      // the names here are long, and a wrapped option reads as two.
      width: Math.max(rect.width, 240),
    });
    setOpen(true);
  }

  function moveActive(direction: 1 | -1): void {
    if (visibleOptions.length === 0) return;
    setActiveIndex((current) => (current + direction + visibleOptions.length) % visibleOptions.length);
  }

  function onSearchKeyDown(event: React.KeyboardEvent<HTMLInputElement>): void {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      moveActive(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      moveActive(-1);
    } else if (event.key === "Enter") {
      const option = visibleOptions[activeIndex];
      if (!option) return;
      event.preventDefault();
      choose(option);
    } else if (event.key === "Escape") {
      event.preventDefault();
      close();
    }
  }

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        onKeyDown={(event) => {
          if (searchable && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
            event.preventDefault();
            if (!open) toggle();
          }
        }}
        disabled={disabled}
        aria-label={ariaLabel}
        aria-describedby={ariaDescription ? descriptionId : undefined}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={title}
        className={`flex items-center gap-1.5 ${searchable ? "rounded-md" : "rounded"} px-1 py-0.5 border ${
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
            style={{ left: box.left, top: box.top, width: box.width }}
            // The menu is portalled to <body>, so it inherits none of the
            // typography of the table it belongs to -- it has to set its own
            // or it renders at the app's base size, several steps too large.
            className="fixed z-[60] rounded-lg border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-lg py-1 text-xs"
          >
            {searchable && (
              <div className="px-2 pb-1">
                <input
                  ref={searchRef}
                  type="search"
                  value={query}
                  onChange={(event) => {
                    setQuery(event.target.value);
                    setActiveIndex(0);
                  }}
                  onKeyDown={onSearchKeyDown}
                  role="combobox"
                  aria-label={`Search ${ariaLabel}`}
                  aria-controls={listboxId}
                  aria-expanded="true"
                  aria-autocomplete="list"
                  aria-activedescendant={visibleOptions[activeIndex] ? `${listboxId}-${activeIndex}` : undefined}
                  placeholder="Search models"
                  className="w-full rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-sm text-zinc-800 outline-none placeholder:text-zinc-500 focus:border-zinc-500 dark:border-control dark:bg-surface-raised dark:text-ink-primary dark:placeholder:text-ink-secondary dark:focus:border-ink-primary"
                />
              </div>
            )}
            <div
              id={listboxId}
              role="listbox"
              aria-label={ariaLabel}
              style={{ maxHeight: searchable ? MAX_MENU_HEIGHT - 40 : MAX_MENU_HEIGHT }}
              className="overflow-y-auto"
            >
              {visibleOptions.map((option, index) => (
                <button
                  key={option.value}
                  ref={index === activeIndex ? activeOptionRef : undefined}
                  type="button"
                  tabIndex={searchable ? -1 : undefined}
                  id={`${listboxId}-${index}`}
                  role="option"
                  aria-selected={option.value === value}
                  aria-label={option.ariaLabel}
                  title={option.title}
                  onClick={() => choose(option)}
                  className={`w-full flex items-center gap-2 px-2.5 py-1.5 text-left hover:bg-zinc-100 dark:hover:bg-surface-hover transition-colors ${
                    option.dividedAbove
                      ? "border-t border-zinc-200 dark:border-separator mt-1 pt-2"
                      : ""
                  } ${index === activeIndex && searchable ? "bg-zinc-100 ring-1 ring-inset ring-zinc-500 dark:bg-surface-hover dark:ring-control" : ""}`}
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
            </div>
            {visibleOptions.length === 0 && (
              <p role="status" className="px-2.5 py-2 text-zinc-600 dark:text-ink-secondary">
                No models match “{query}”.
              </p>
            )}
          </div>,
          document.body,
        )}
    </>
  );
}
