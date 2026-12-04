// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";

/** The harness's own contract.
 *
 * Every assertion about a rendered clock time in this suite depends on the
 * zone and locale the test process resolved, and `src/lib/time.ts` builds its
 * formatters at module import -- so if the pin in `vitest.config.ts` ever stops
 * taking effect, time assertions elsewhere fail in ways that read like
 * windowing or ordering bugs. This fails first, and says why.
 */
describe("test environment", () => {
  it("resolves to the pinned zone and an English locale", () => {
    const resolved = new Intl.DateTimeFormat().resolvedOptions();
    expect(resolved.timeZone).toBe("America/Los_Angeles");
    expect(resolved.locale.startsWith("en")).toBe(true);
  });

  it("renders a known UTC instant as Pacific local time", () => {
    // 2026-10-02 is PDT (UTC-7): 14:00:41Z is 07:00:41 local.
    const formatted = new Intl.DateTimeFormat(undefined, {
      hour: "numeric",
      minute: "2-digit",
    }).format(new Date("2026-10-02T14:00:41Z"));
    // ICU 72-75 put U+202F before AM/PM, ICU 76+ put U+0020. Normalise, so this
    // pins the format rather than the ICU build the host happens to ship.
    expect(formatted.replace(/ /g, " ")).toBe("7:00 AM");
  });
});
