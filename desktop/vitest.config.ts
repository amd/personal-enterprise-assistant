// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// @ts-expect-error type error without @types/node package
import process from "node:process";

// Pin the timezone in-process, before the tests' module graph is loaded.
//
// It cannot be a `TZ=...` prefix on the command: on this host that is silently
// dropped -- MSYS mangles the slashed zone name, and npm runs scripts through
// `cmd.exe`, where `TZ=x cmd` is not assignment syntax at all. Measured, the
// prefix leaves `process.env.TZ` undefined and the resolved zone as the host's.
//
// It also cannot wait for a `beforeEach`, or even for `setup.ts`:
// `src/lib/time.ts` builds its `Intl.DateTimeFormat` at module import, so by the
// time any test body runs the formatter has already resolved a zone. This file
// is evaluated before the worker pool is spawned, so the assignment is in the
// environment the workers inherit; `test.env` below pins it a second time inside
// each test environment.
//
// The *locale* is not pinnable this way at all (Node on Windows takes it from
// the OS). `src/test/setup.ts` asserts both and throws, rather than letting a
// `de-DE` box render "10:00" and fail an assertion that looks unrelated.
process.env.TZ = "America/Los_Angeles";

import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    env: { TZ: "America/Los_Angeles" },
    // Deliberately NOT `globals: true`. `npm run build` runs `tsc` with
    // `include: ["src"]`, so these colocated test files are type-checked by the
    // production build; with globals on, `describe`/`it`/`expect` resolve to
    // nothing and the build fails. Adding `"types": ["vitest/globals"]` to
    // tsconfig.json would fix that but disables automatic `@types` inclusion
    // project-wide. An explicit `import { ... } from "vitest"` per file is one
    // line and costs nothing.
    globals: false,
    setupFiles: ["./src/test/setup.ts"],
  },
});
