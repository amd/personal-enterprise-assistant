// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AlertProvider, useAlerts } from "../../hooks/useAlerts";
import { AlertCenter } from "./AlertCenter";
import { Toasts } from "./Toasts";

function Producer() {
  const { raise } = useAlerts();
  return (
    <>
      <input aria-label="Draft" />
      <button onClick={() => raise({
        id: "model:whisper", message: "Whisper-Base — Downloading",
        tone: "working", activity: { working: true, percent: null },
        reveal: true, toast: false, persistent: true,
      })}>Prepare</button>
      <button onClick={() => raise({
        id: "model:whisper", message: "Whisper-Base — Downloading",
        tone: "working", activity: { working: true, percent: 40 },
        reveal: true, toast: false, persistent: true,
      })}>Progress</button>
      <button onClick={() => raise({
        id: "failure", message: "Cleanup — Failed", tone: "error",
        detail: "Not enough memory to load Cleanup.", retry: retry,
      })}>Fail</button>
    </>
  );
}

const retry = vi.fn(async () => {});

function setup() {
  render(<AlertProvider><Producer /><AlertCenter /><Toasts /></AlertProvider>);
}

describe("shared activity flyout", () => {
  it("reveals once without stealing focus, suppresses duplicate toast, and keeps active rows", () => {
    setup();
    const draft = screen.getByRole("textbox", { name: "Draft" });
    draft.focus();
    fireEvent.click(screen.getByText("Prepare"));
    expect(document.activeElement).toBe(draft);
    const flyout = screen.getByRole("region", { name: "Activity and notifications" });
    expect(within(flyout).getAllByText("Whisper-Base — Downloading")).toHaveLength(1);
    expect(document.querySelector(".fixed.bottom-4")).toBeNull();
    expect(within(flyout).getByRole("progressbar").getAttribute("aria-valuenow")).toBeNull();
    expect(within(flyout).queryByRole("button", { name: /Dismiss/ })).toBeNull();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("region")).toBeNull();
    fireEvent.click(screen.getByText("Progress"));
    expect(screen.queryByRole("region")).toBeNull();
    expect(screen.getByRole("button", { name: /Alerts/ }).getAttribute("aria-label")).toContain("1 active");
    fireEvent.click(screen.getByRole("button", { name: /Alerts/ }));
    fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
    expect(within(screen.getByRole("region")).getByText("Whisper-Base — Downloading")).toBeTruthy();
    fireEvent.mouseDown(draft);
    expect(screen.queryByRole("region")).toBeNull();
  });

  it("supports keyboard details inline, retry, and Escape focus restoration", async () => {
    setup();
    fireEvent.click(screen.getByText("Fail"));
    const trigger = screen.getByRole("button", { name: /Alerts/ });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    const flyout = screen.getByRole("region", { name: "Activity and notifications" });
    await waitFor(() => expect(document.activeElement).toBe(within(flyout).getByRole("button", { name: "Clear all" })));
    const row = within(flyout).getByRole("button", { name: /^Cleanup — Failed/ });
    row.focus();
    fireEvent.keyDown(row, { key: "Enter" });
    expect(row.getAttribute("aria-expanded")).toBe("true");
    expect(within(flyout).getByText("Not enough memory to load Cleanup.")).toBeTruthy();
    fireEvent.click(within(flyout).getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledOnce();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(document.activeElement).toBe(trigger);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
