// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";

interface Props {
  /** What the card points at. Clicking or focusing it opens the card at once;
   * hovering opens it after `OPEN_DELAY`. Under `hoverOnly` the hover route is
   * the only one. */
  trigger: ReactNode | ((props: {
    "aria-haspopup": "dialog";
    "aria-expanded": boolean;
    "aria-controls": string | undefined;
  }) => ReactNode);
  title: string;
  headerAction?: ReactNode;
  children: ReactNode;
  /** Card width in px. Clamped to the viewport on small windows; the caret
   * stays on the trigger regardless. */
  width?: number;
  className?: string;
  /** Whether a card opened by *clicking* the trigger stays put when the
   * pointer leaves it.
   *
   * Opt-in, because it is a real behaviour change and most cards want the
   * transient one: a card you hovered into should go away when you hover out.
   * But a click is a deliberate "show me this", and a surface that evaporates
   * 120ms after the pointer moves cannot be read. Only the pointer-leave close
   * is suppressed -- Escape, a click outside, resize and scroll all still
   * dismiss it, so there is no way to get stuck with a card you cannot close. */
  stickyOnClick?: boolean;
  /** Opens on hover only: neither a click nor a keyboard focus opens the card,
   * and a pointer-down on the trigger closes it.
   *
   * The anchor's `onClick`/`onFocus` normally open the card immediately, which
   * is right for a trigger whose only job is to disclose it. It is wrong for a
   * trigger that already owns its own click -- `ResyncButton` opens a lookback
   * menu -- because one click would then do two things at once. `onFocus` is
   * suppressed alongside `onClick` rather than kept: a browser focuses a button
   * on mousedown, so leaving it wired reintroduces exactly the conflict.
   *
   * That makes the card pointer-only, and therefore keyboard-unreachable where
   * its content exists nowhere else. That is a known accessibility gap, not a
   * free trade; it is tracked separately.
   *
   * Note this makes `stickyOnClick` meaningless -- sticky exists only for a
   * click-opened card. Do not pass both. */
  hoverOnly?: boolean;
  /** The share of the room beside the trigger the card may grow into, 0-1.
   * Below 1 for a card that should stay compact rather than fill the window;
   * it scrolls internally past that. */
  heightRatio?: number;
}

interface Box {
  left: number;
  /** Rendered width, already clamped to the viewport. */
  width: number;
  /** True when the card sits above the trigger instead of below it. */
  above: boolean;
  /** Caret offset from the card's left edge. */
  caret: number;
  /** Space actually available on the chosen side, so the card scrolls
   * internally instead of running off the window. */
  maxHeight: number;
  /** Distance from the trigger to the card's near edge: `top` when below,
   * `bottom` when above -- anchoring by the near edge means the card never
   * needs its own height to be measured before it can be placed. */
  offset: number;
}

const GAP = 8; // px between the trigger and the card, where the caret sits
/** ms the pointer must rest on the trigger before a *hover* opens the card.
 * The conventional tooltip threshold: long enough that crossing the trigger on
 * the way somewhere else opens nothing, short enough not to read as broken.
 * Click and keyboard focus are deliberate and skip it entirely. */
const OPEN_DELAY = 500;
const CLOSE_DELAY = 120; // ms of grace so the pointer can travel into the card
const EDGE = 8; // px minimum from the window edge

const NOOP = () => {};
const HoverCardCloseContext = createContext<(() => void) | null>(null);
const HoverCardHoldContext = createContext<((held: boolean) => void) | null>(null);

/**
 * Pins the card open while a child owns something outside it -- a dropdown
 * menu rendered in its own portal, say. Without this the pointer moving into
 * that menu counts as leaving the card, and the card closes underneath the
 * very control the user just opened.
 *
 * A no-op outside a card, so a component that renders in both places needs
 * no branch.
 */
export function useHoverCardHold(): (held: boolean) => void {
  return useContext(HoverCardHoldContext) ?? NOOP;
}

/**
 * Lets a child close the card that contains it -- e.g. a row that "picks"
 * an item and dismisses the card in one click. Outside a card this is a
 * no-op rather than a throw, since a component may render both inside and
 * outside one depending on where it's used.
 */
export function useCloseHoverCard(): () => void {
  return useContext(HoverCardCloseContext) ?? NOOP;
}

/**
 * A panel anchored to what you hovered, with a caret pointing back at it --
 * the app's one disclosure primitive for "more detail about this control".
 *
 * It renders in a portal because every place it is used sits inside a pane
 * with `overflow-y-auto`, which would otherwise clip it. Position is computed
 * from the trigger's viewport rect, so the card is `fixed` and needs no
 * scroll-tracking: it closes on scroll instead (except scrolls inside the
 * card itself, which is the whole point of making it scrollable).
 */
export function HoverCard({
  trigger,
  title,
  headerAction,
  children,
  width = 520,
  className = "",
  stickyOnClick = false,
  hoverOnly = false,
  heightRatio = 1,
}: Props) {
  const dialogId = useId();
  const disclosure = typeof trigger === "function";
  const anchorRef = useRef<HTMLSpanElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [box, setBox] = useState<Box | null>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const openTimer = useRef<number | undefined>(undefined);
  const heldRef = useRef(false);
  const hideRef = useRef<(() => void) | null>(null);
  // Set by a click when `stickyOnClick`, cleared whenever the card closes --
  // see the effect below, which catches every close route rather than asking
  // each one to remember.
  const stickyRef = useRef(false);

  const close = useCallback(() => {
    if (heldRef.current) return;
    window.clearTimeout(openTimer.current);
    window.clearTimeout(closeTimer.current);
    setOpen(false);
  }, []);

  const hold = useCallback((held: boolean) => {
    heldRef.current = held;
    // Releasing a hold has to re-ask the question the hold suppressed. The
    // pointer left the card while a child's menu was open -- which fires
    // mouseleave once, at a moment we deliberately ignored -- so by the time
    // the menu closes there is no further event coming and the card would sit
    // there open forever. `hideRef` rather than `hide` so this callback stays
    // stable and children are not re-rendered on every open.
    if (!held) hideRef.current?.();
  }, []);

  function place(): void {
    const rect = anchorRef.current?.getBoundingClientRect();
    if (!rect) return;
    const cardWidth = Math.min(width, window.innerWidth - 2 * EDGE);
    const left = Math.min(
      Math.max(EDGE, rect.left + rect.width / 2 - cardWidth / 2),
      window.innerWidth - cardWidth - EDGE,
    );
    // Room on each side, so the card can be capped to whichever it gets --
    // never measured after the fact, which is what let it drift offscreen.
    const spaceBelow = window.innerHeight - rect.bottom - GAP - EDGE;
    const spaceAbove = rect.top - GAP - EDGE;
    const above = spaceAbove > spaceBelow;
    setBox({
      left,
      width: cardWidth,
      above,
      // Where the trigger's centre falls inside the card, so the caret points
      // at it even once the card has been pushed away from the window edge.
      caret: rect.left + rect.width / 2 - left,
      maxHeight: Math.max((above ? spaceAbove : spaceBelow) * heightRatio, 80),
      offset: above ? window.innerHeight - rect.top + GAP : rect.bottom + GAP,
    });
  }

  function show(): void {
    window.clearTimeout(openTimer.current);
    window.clearTimeout(closeTimer.current);
    place();
    setOpen(true);
  }

  /** Hovering asks for the card; it does not get it for half a second.
   *
   * The pointer crosses this trigger on its way to everything near it, and a
   * card that opens on contact spends most of its life appearing over
   * something the user was reaching for. So the open is scheduled, and
   * `onMouseLeave` cancels it -- without that cancel the card arrives after
   * the pointer has gone, which is worse than opening instantly.
   *
   * Two things are deliberately *not* delayed. A pending close is cleared at
   * once, because the pointer coming back is the whole point of the close
   * grace window and making the return wait would close a card the pointer is
   * standing on. And an already-open card re-entered has nothing to schedule. */
  function showOnHover(): void {
    window.clearTimeout(closeTimer.current);
    if (open) return;
    window.clearTimeout(openTimer.current);
    openTimer.current = window.setTimeout(show, OPEN_DELAY);
  }

  /** A click opens the card immediately -- it is a deliberate request, not a
   * pointer passing through -- and additionally pins it when the consumer
   * asked for that. Nothing here tells the children *how* the card was
   * opened: a consumer that cares already knows, because it owns the trigger
   * and its own handler runs first. */
  function showOnClick(): void {
    if (stickyOnClick) stickyRef.current = true;
    show();
  }

  /** Schedule a close, but only honour it if the pointer has actually left.
   *
   * Clicking a button inside the card, such as the star,
   * blurs the trigger, and a blur that closed the card would cancel the very
   * action the user came here to take. The pointer is the authority on
   * whether the card is still in use, so the timer re-checks `:hover` at the
   * moment it fires rather than trusting the event that scheduled it.
   *
   * This is the *only* path a sticky card suppresses, and it is suppressed
   * before the timer is even scheduled -- so a pointer-leave on a pinned card
   * costs nothing and leaves no pending close to fire later. */
  function hide(): void {
    // Before the sticky check, not after: a pointer that leaves during the
    // open delay must take the pending open with it whatever else is true.
    window.clearTimeout(openTimer.current);
    if (stickyRef.current) return;
    closeTimer.current = window.setTimeout(() => {
      const stillInUse =
        heldRef.current ||
        (disclosure && (cardRef.current?.contains(document.activeElement) || anchorRef.current?.contains(document.activeElement))) ||
        cardRef.current?.matches(":hover") ||
        anchorRef.current?.matches(":hover");
      if (!stillInUse) setOpen(false);
    }, CLOSE_DELAY);
  }
  hideRef.current = hide;

  /** `hoverOnly`'s close, on pointer-down on the trigger.
   *
   * It does NOT route through `close()`, deliberately: `close()` early-returns
   * on `heldRef.current`, so a child holding the card open would make this a
   * no-op and strand a z-50 card on top of the menu the same press is opening.
   * No child of today's `ActivityLogCard` takes a hold -- which is exactly why
   * that would be missed now and regress later.
   *
   * Nothing further is needed to stop a re-open behind the menu:
   * `ResyncButton`'s click-away overlay (`fixed inset-0 z-10`) covers the
   * button, which sits at z-auto, so while the menu is up the anchor receives
   * no `mouseenter` at all and `showOnHover`'s timer never starts. */
  function closeForPointerDown(): void {
    window.clearTimeout(openTimer.current);
    window.clearTimeout(closeTimer.current);
    setOpen(false);
  }

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (disclosure && cardRef.current?.contains(document.activeElement)) {
        anchorRef.current?.querySelector("button")?.focus();
      }
      close();
    };
    // Capture, so a scroll inside any pane counts -- scroll does not bubble.
    // A scroll that originates inside the card itself is exempt: that's the
    // pane the user is trying to scroll, not a reason to dismiss it.
    const onScroll = (e: Event) => {
      if (e.target instanceof Node && cardRef.current?.contains(e.target)) return;
      close();
    };
    // Clicking away dismisses the card, the way clicking away dismisses any
    // other transient surface. Without it, a pointer that left while a
    // child's menu held the card open never produced a close, so the card
    // outlived the interaction and could only be cleared by hovering it again
    // just to leave it. A click *inside* is still exempt -- that is the whole
    // point of the card being reachable.
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target;
      if (!(target instanceof Node)) return;
      if (cardRef.current?.contains(target) || anchorRef.current?.contains(target)) return;
      // A held card owns a menu portalled outside it; that menu's own outside
      // click closes it first, and releasing the hold closes this.
      if (heldRef.current) return;
      close();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
    window.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("pointerdown", onPointerDown, true);
    };
  }, [open, close, disclosure]);

  // Stickiness lasts for one opening, not for the component's life. Hung off
  // `open` rather than written into each of the four close paths, so a close
  // route added later cannot forget to clear it and strand the card pinned.
  useEffect(() => {
    if (!open) stickyRef.current = false;
  }, [open]);

  useEffect(
    () => () => {
      window.clearTimeout(closeTimer.current);
      window.clearTimeout(openTimer.current);
    },
    [],
  );

  return (
    <>
      <span
        ref={anchorRef}
        onMouseEnter={showOnHover}
        onMouseLeave={hide}
        // Focus is immediate, like a click: arriving here by keyboard is a
        // deliberate act, and nothing about it is accidental the way a
        // pointer crossing the trigger is.
        onFocus={hoverOnly ? undefined : show}
        onBlur={hoverOnly ? undefined : hide}
        // Click opens rather than toggles: the pointer is by definition still
        // over the trigger, so a toggle would close a card the user is about
        // to reach into and then refuse to reopen.
        //
        // Under `hoverOnly` the handler is simply not wired -- never a
        // `stopPropagation`. The consumer's own `onClick` lives on the element
        // INSIDE this span and reaches its handler by bubbling through it, so
        // stopping propagation here would break the trigger's own job.
        onClick={hoverOnly ? undefined : showOnClick}
        onKeyDown={(event) => {
          if (!disclosure || !open || event.key !== "Tab" || event.shiftKey) return;
          const first = cardRef.current?.querySelector<HTMLButtonElement>("button");
          if (first) {
            event.preventDefault();
            first.focus();
          }
        }}
        onPointerDown={hoverOnly ? closeForPointerDown : undefined}
        className={className}
      >
        {typeof trigger === "function"
          ? trigger({ "aria-haspopup": "dialog", "aria-expanded": open, "aria-controls": open ? dialogId : undefined })
          : trigger}
      </span>

      {open &&
        box &&
        createPortal(
          <div
            ref={cardRef}
            id={dialogId}
            onKeyDown={(event) => {
              if (!disclosure || event.key !== "Tab") return;
              const buttons = event.currentTarget.querySelectorAll("button");
              if (event.shiftKey && event.target === buttons[0]) {
                event.preventDefault();
                anchorRef.current?.querySelector("button")?.focus();
              } else if (!event.shiftKey && event.target === buttons[buttons.length - 1]) {
                // Let the browser advance from the trigger in document order.
                anchorRef.current?.querySelector("button")?.focus();
                close();
              }
            }}
            onBlur={disclosure ? (event) => {
              if (!event.currentTarget.contains(event.relatedTarget) && !anchorRef.current?.contains(event.relatedTarget)) close();
            } : undefined}
            role="dialog"
            aria-label={title}
            onMouseEnter={() => window.clearTimeout(closeTimer.current)}
            onMouseLeave={hide}
            style={{
              left: box.left,
              width: box.width,
              maxHeight: box.maxHeight,
              ...(box.above ? { bottom: box.offset } : { top: box.offset }),
            }}
            className="fixed z-50 flex flex-col rounded-lg border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-lg"
          >
            <span
              style={{ left: box.caret - 5 }}
              className={`absolute w-2.5 h-2.5 rotate-45 bg-white dark:bg-surface-raised border-zinc-200 dark:border-separator ${
                box.above
                  ? "-bottom-[5px] border-r border-b"
                  : "-top-[5px] border-l border-t"
              }`}
            />
            <header className="flex shrink-0 items-center justify-between gap-2 px-3 py-2 text-xs font-medium border-b border-zinc-100 dark:border-separator">
              {title}
              {headerAction}
            </header>
            <div className="flex-1 min-h-0 overflow-y-auto">
              <HoverCardCloseContext.Provider value={close}>
                <HoverCardHoldContext.Provider value={hold}>
                  {children}
                </HoverCardHoldContext.Provider>
              </HoverCardCloseContext.Provider>
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
