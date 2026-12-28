// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { TitleBar } from "../components/chrome/TitleBar";
import { OpenServiceLog } from "../components/OpenServiceLog";
import { UpdateControls, UpdateProvider } from "../components/updates/Updates";
import { TEXT_SCALE_KEY, useTextScaleShortcuts } from "../hooks/useTextScale";

vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({
    isMaximized: () => Promise.resolve(false),
    onResized: () => Promise.resolve(() => {}),
  }),
}));
vi.mock("../components/chrome/AlertCenter", () => ({ AlertCenter: () => null }));

const MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)";

function Shortcuts() {
  useTextScaleShortcuts();
  return null;
}

describe("on macOS", () => {
  beforeEach(() => { vi.spyOn(navigator, "userAgent", "get").mockReturnValue(MAC); });
  afterEach(() => { vi.restoreAllMocks(); localStorage.clear(); });

  it("leaves the window buttons to the system and keeps the title clear of them", () => {
    render(<TitleBar title="Assistant" />);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText("Assistant").parentElement?.className).toContain("pl-20");
  });

  it("names Finder", () => {
    render(<OpenServiceLog reveal />);
    expect(screen.getByRole("button", { name: "Show in Finder" })).toBeTruthy();
  });

  it("zooms with Command and leaves Control alone", () => {
    render(<Shortcuts />);
    fireEvent.keyDown(window, { key: "=", ctrlKey: true });
    expect(localStorage.getItem(TEXT_SCALE_KEY)).toBeNull();
    fireEvent.keyDown(window, { key: "=", metaKey: true });
    expect(localStorage.getItem(TEXT_SCALE_KEY)).toBe("110");
  });

  it("offers no update check, because the shell loads no updater", () => {
    render(<UpdateProvider enabled={false}><UpdateControls /></UpdateProvider>);
    expect(screen.queryByRole("button", { name: "Check for updates" })).toBeNull();
    expect(screen.getByText(/does not update itself/)).toBeTruthy();
  });
});
