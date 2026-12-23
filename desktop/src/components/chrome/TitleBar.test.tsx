// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { TitleBar } from "./TitleBar";

/**
 * The close button asks the window to close, and never to destroy itself.
 *
 * A **characterization test, not TDD**: `TitleBar.tsx` already calls
 * `win.close()`, so this passes on the unmodified tree. It is here because the
 * swap is invisible. `destroy()` tears the window down without ever emitting
 * `CloseRequested`, so the Rust handler that ends the application never runs --
 * and the result is issue #34 again, with every test green, no type error, and
 * nothing logged anywhere. The two methods sit next to each other in the Tauri
 * window API and read as synonyms.
 *
 * `destroy` is therefore mocked **present**. Mocking only `close` would leave
 * `expect(destroy).not.toHaveBeenCalled()` asserting against `undefined`
 * forever -- vacuously true, pinning nothing, and indistinguishable from a
 * passing test.
 */

const win = {
  close: vi.fn(),
  destroy: vi.fn(),
  minimize: vi.fn(),
  toggleMaximize: vi.fn(),
  isMaximized: vi.fn().mockResolvedValue(false),
  // `TitleBar` subscribes on mount and awaits the returned unlisten function;
  // an unmocked `onResized` rejects inside the effect.
  onResized: vi.fn().mockResolvedValue(() => {}),
};

vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: vi.fn() }));

// The alert dropdown has its own file and its own tests, and standing up its
// data source here would make this file about something other than the window
// controls.
vi.mock("./AlertCenter", () => ({ AlertCenter: () => null }));

beforeEach(() => {
  vi.clearAllMocks();
  win.isMaximized.mockResolvedValue(false);
  win.onResized.mockResolvedValue(() => {});
  vi.mocked(getCurrentWindow).mockReturnValue(
    win as unknown as ReturnType<typeof getCurrentWindow>,
  );
});

function clickControl(label: string) {
  fireEvent.click(screen.getByRole("button", { name: label }));
}

describe("the close button", () => {
  it("asks the window to close", async () => {
    render(<TitleBar title="Personal Enterprise Assistant" />);
    await waitFor(() => expect(win.onResized).toHaveBeenCalled());

    clickControl("Close");

    expect(win.close).toHaveBeenCalledTimes(1);
  });

  it("never destroys the window instead", async () => {
    render(<TitleBar title="Personal Enterprise Assistant" />);
    await waitFor(() => expect(win.onResized).toHaveBeenCalled());

    clickControl("Close");

    // The whole point of the file. `destroy()` skips `CloseRequested`, so the
    // Rust handler never fires and the process is left running headless.
    expect(win.destroy).not.toHaveBeenCalled();
  });

  it("is reached by its accessible name, which is what the Rust side has none of", async () => {
    render(<TitleBar title="Personal Enterprise Assistant" />);
    await waitFor(() => expect(win.onResized).toHaveBeenCalled());

    // `decorations: false` means this button is ours; there is no OS close
    // button behind it to fall back on if it stops being labelled.
    expect(screen.getByRole("button", { name: "Close" })).toBeTruthy();
  });
});

describe("the other controls still do their own jobs", () => {
  it("minimises and maximises without closing anything", async () => {
    render(<TitleBar title="Personal Enterprise Assistant" />);
    await waitFor(() => expect(win.onResized).toHaveBeenCalled());

    clickControl("Minimise");
    clickControl("Maximise");

    expect(win.minimize).toHaveBeenCalledTimes(1);
    expect(win.toggleMaximize).toHaveBeenCalledTimes(1);
    // Asserted as a difference: wiring the exit to the wrong control is the
    // mistake that turns minimise into quit.
    expect(win.close).not.toHaveBeenCalled();
    expect(win.destroy).not.toHaveBeenCalled();
  });
});
