// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { diagnostic } from "./diagnostics";
import bootScript from "../../src-tauri/src/diagnostics.js?raw";

afterEach(() => { delete window.__COS_DIAGNOSTICS__; });

describe("opt-in diagnostic bridge", () => {
  it("does nothing when native diagnostics are disabled", () => {
    expect(() => diagnostic("react_uncaught")).not.toThrow();
  });

  it("forwards only a predefined event, not the React error or user content", () => {
    const send = vi.fn();
    window.__COS_DIAGNOSTICS__ = send;
    diagnostic("react_uncaught");
    expect(send).toHaveBeenCalledExactlyOnceWith("react_uncaught");
  });

  it("captures pre-React errors without sending error messages, filenames or rejected values", () => {
    const invoke = vi.fn().mockResolvedValue(undefined);
    const listeners = new Map<string, EventListener>();
    const host = {
      __TAURI_INTERNALS__: { invoke },
      addEventListener: (name: string, handler: EventListener) => listeners.set(name, handler),
    };
    // Execute the exact script embedded in the native plugin before React loads.
    new Function("window", "ErrorEvent", bootScript)(host, ErrorEvent);
    listeners.get("error")?.(new ErrorEvent("error", {
      message: "private token", filename: "file:///private/path", lineno: 42, colno: 7,
    }));
    listeners.get("unhandledrejection")?.({ reason: "secret" } as PromiseRejectionEvent);
    expect(invoke.mock.calls).toEqual([
      ["frontend_diagnostic", { event: "script_ready", line: null, column: null }],
      ["frontend_diagnostic", { event: "javascript_error", line: 42, column: 7 }],
      ["frontend_diagnostic", { event: "unhandled_rejection", line: null, column: null }],
    ]);
  });

  it("extracts a React error location without sending its message or stack", () => {
    const send = vi.fn();
    window.__COS_DIAGNOSTICS__ = send;
    const error = new Error("private message");
    error.stack = "Error: private message\n    at render (http://private-host/assets/index.js:8:142)\n";
    diagnostic("react_uncaught", error);
    expect(send).toHaveBeenCalledExactlyOnceWith("react_uncaught", 8, 142);
  });
});
