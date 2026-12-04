// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

// Fail loudly if the environment is not pinned.
//
// `formatTime` (`src/lib/time.ts`) passes `undefined` for BOTH the locale and
// the zone, so a row's text depends on the machine. `vitest.config.ts` pins the
// zone; nothing can pin the locale, because Node on Windows takes it from the
// OS and no environment variable overrides it. "7:00 AM" is an `en-*` output --
// `de-DE` renders "10:00" and `en-GB` renders "07:00". Without this check a
// German-locale machine fails a time assertion that reads like a windowing bug.
const resolved = new Intl.DateTimeFormat().resolvedOptions();
if (
  resolved.timeZone !== "America/Los_Angeles" ||
  !resolved.locale.startsWith("en")
) {
  throw new Error(
    `test env not pinned: ${resolved.locale} / ${resolved.timeZone}`,
  );
}

// jsdom ships no `matchMedia`, and components read it unguarded to resolve
// `prefers-reduced-motion` (`AgendaPanel.tsx`'s `DayTimeline`). Without this a
// test that merely *renders* such a component dies with `window.matchMedia is
// not a function` -- a throw, not a useful assertion failure, and one that
// every new test file would have to rediscover and stub for itself.
//
// `??=` so a file that wants to control the answer (a reduced-motion test) can
// still install its own stub first; this only fills the hole.
window.matchMedia ??= ((query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener: () => {},
  removeListener: () => {},
  addEventListener: () => {},
  removeEventListener: () => {},
  dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

// `@testing-library/react` registers its own auto-cleanup only when the test
// globals are installed, and `globals: false` means they are not.
afterEach(cleanup);

// The activity-log stub reads its branch from `localStorage` at call time, so a
// test that selects the error branch would otherwise leave every later test in
// the same file throwing. Cleared here rather than by importing
// `resetActivityLogStub`, because a test file that does `vi.mock("../lib/api")`
// would replace that import too -- and a setup file whose cleanup silently
// becomes a mock is a leak that looks like a flake.
afterEach(() => {
  window.localStorage.clear();
});
