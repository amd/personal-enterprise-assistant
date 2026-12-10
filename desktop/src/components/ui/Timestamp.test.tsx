// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// CP3 (#112): the shared time slot every stream entry (chat, sync, ...) owns.
// There is no `DayDivider` component here and there must never be one -- the
// stream is one flat list, and each entry times itself.

import { describe, it, expect } from "vitest";
import { render } from "@testing-library/react";
import { Timestamp } from "./Timestamp";
import { formatTime, formatFull } from "../../lib/time";

describe("Timestamp", () => {
  it("T-5: renders nothing when at is null", () => {
    const { container } = render(<Timestamp at={null} />);
    expect(container.querySelector("[data-stream-time]")).toBeNull();
    expect(container.textContent).toBe("");
  });

  it("T-5: renders formatTime for a moment on today's local calendar day", () => {
    // Built from `new Date()` at runtime -- a fixed ISO string would stop
    // being "today" the day after this test was written.
    const at = new Date().toISOString();
    const { container } = render(<Timestamp at={at} />);
    const el = container.querySelector("[data-stream-time]");
    expect(el).not.toBeNull();
    expect(el?.textContent).toBe(formatTime(at));
  });

  it("T-5: renders formatFull for any other day", () => {
    const at = "2026-01-01T12:00:00Z"; // long past "today" (2026-10-10)
    const { container } = render(<Timestamp at={at} />);
    const el = container.querySelector("[data-stream-time]");
    expect(el).not.toBeNull();
    expect(el?.textContent).toBe(formatFull(at));
  });
});
