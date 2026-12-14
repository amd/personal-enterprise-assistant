// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { firstSeenLabel } from "./time";

describe("firstSeenLabel", () => {
  afterEach(() => vi.useRealTimers());

  it("uses whole elapsed days from the earliest source timestamp", () => {
    vi.useFakeTimers({ now: new Date("2026-12-14T12:00:00Z"), toFake: ["Date"] });

    expect(firstSeenLabel("2026-12-08T12:00:00Z")).toBe("First seen 6 days ago");
    expect(firstSeenLabel("2026-12-13T12:00:00Z")).toBe("First seen 1 day ago");
    expect(firstSeenLabel("2026-12-14T11:55:00Z")).toBe("First seen 5m ago");
  });

  it("names an unknown age instead of inventing a sync time", () => {
    expect(firstSeenLabel(null)).toBe("Age unknown");
    expect(firstSeenLabel("not-a-timestamp")).toBe("Age unknown");
  });
});
