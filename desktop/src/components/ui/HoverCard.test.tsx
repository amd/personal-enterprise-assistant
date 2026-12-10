// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { HoverCard } from "./HoverCard";

// Fake timers are right here and nowhere else in this suite: `HoverCard`'s open
// and close are plain `setTimeout`s with no promise anywhere near them.
// Braced on purpose: vitest treats a function RETURNED from a hook as that
// hook's teardown, so a concise arrow body here is a trap waiting for whatever
// the call happens to return.
beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

const OPEN_DELAY = 500;

function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

/** A trigger that owns its own `onClick`, which is the only case either mode of
 * this prop is interesting for: `hoverOnly` decides whether opening the card
 * swallows that click or lets it through. The shape was taken from the Next Up
 * card's trigger, the app's one real `hoverOnly` caller; #109 deleted that card,
 * so this harness is now the only place the combination is exercised. */
function Harness({
  hoverOnly,
  onTriggerClick,
}: {
  hoverOnly?: boolean;
  onTriggerClick?: () => void;
}) {
  return (
    <HoverCard
      hoverOnly={hoverOnly}
      title="Recent activity"
      trigger={
        <button type="button" onClick={onTriggerClick}>
          Resync
        </button>
      }
    >
      <p>card body</p>
    </HoverCard>
  );
}

/** The anchor span `HoverCard` wraps the trigger in -- the element that carries
 * every handler under test. */
function anchor() {
  return screen.getByRole("button", { name: "Resync" }).parentElement!;
}

describe("HoverCard, hoverOnly", () => {
  it("still opens on hover, after the open delay", () => {
    render(<Harness hoverOnly />);

    fireEvent.mouseEnter(anchor());
    expect(screen.queryByRole("dialog")).toBeNull();

    advance(OPEN_DELAY);
    expect(screen.getByRole("dialog", { name: "Recent activity" })).toBeTruthy();
  });

  it("does not open on click, and leaves the trigger's own onClick alone", () => {
    const onTriggerClick = vi.fn();
    render(<Harness hoverOnly onTriggerClick={onTriggerClick} />);

    fireEvent.click(screen.getByRole("button", { name: "Resync" }));

    // The consumer's handler must still fire: `ResyncButton` reaches its
    // lookback menu by bubbling through this span, so suppressing the card
    // must never be done with `stopPropagation`.
    expect(onTriggerClick).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not open on focus", () => {
    render(<Harness hoverOnly />);

    // A browser focuses a <button> on mousedown, so leaving `onFocus` wired
    // would reintroduce exactly the click conflict `hoverOnly` exists to fix.
    fireEvent.focus(anchor());
    advance(OPEN_DELAY);

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes an open card on pointer-down on the trigger", () => {
    render(<Harness hoverOnly />);
    fireEvent.mouseEnter(anchor());
    advance(OPEN_DELAY);
    expect(screen.getByRole("dialog")).toBeTruthy();

    // Pointer-down is the same event that opens `ResyncButton`'s lookback
    // menu, so the card is gone before the menu paints.
    fireEvent.pointerDown(anchor());

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("cancels a pending hover-open on pointer-down", () => {
    render(<Harness hoverOnly />);

    fireEvent.mouseEnter(anchor());
    advance(OPEN_DELAY - 100);
    fireEvent.pointerDown(anchor());
    advance(OPEN_DELAY);

    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("HoverCard, default behaviour", () => {
  it("still opens on click when hoverOnly is not set", () => {
    const onTriggerClick = vi.fn();
    render(<Harness onTriggerClick={onTriggerClick} />);

    fireEvent.click(screen.getByRole("button", { name: "Resync" }));

    expect(screen.getByRole("dialog", { name: "Recent activity" })).toBeTruthy();
    expect(onTriggerClick).toHaveBeenCalledTimes(1);
  });

  it("still opens on focus when hoverOnly is not set", () => {
    render(<Harness />);

    fireEvent.focus(anchor());

    expect(screen.getByRole("dialog")).toBeTruthy();
  });
});

describe("HoverCard, heightRatio", () => {
  function maxHeightWith(heightRatio?: number): number {
    const view = render(
      <HoverCard
        title="Tasks"
        heightRatio={heightRatio}
        trigger={<button type="button">Open</button>}
      >
        <p>card body</p>
      </HoverCard>,
    );
    // jsdom lays nothing out, so the trigger sits at the top of a 768px window
    // and the room below it is 768 - 0 - 8 (gap) - 8 (edge) = 752px.
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    const card = document.querySelector<HTMLElement>("[style*='max-height']");
    const value = parseFloat(card?.style.maxHeight ?? "NaN");
    view.unmount();
    return value;
  }

  it("fills the room below the trigger by default", () => {
    expect(maxHeightWith()).toBe(752);
  });

  it("caps the card to a share of that room", () => {
    expect(maxHeightWith(0.7)).toBeCloseTo(752 * 0.7);
  });
});
