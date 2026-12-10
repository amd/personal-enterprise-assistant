// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

type DiagnosticEvent = "react_caught" | "react_uncaught" | "react_recoverable" | "react_mounted";

declare global {
  interface Window {
    __COS_DIAGNOSTICS__?: (event: DiagnosticEvent, line?: number, column?: number) => void;
  }
}

export function diagnostic(event: DiagnosticEvent, error?: unknown): void {
  // Keep the first Chromium stack-frame location, never its message or URL.
  const frame = error instanceof Error
    ? /\n\s+at [^\n]*?:(\d+):(\d+)\)?(?:\n|$)/.exec(error.stack ?? "")
    : null;
  if (frame) window.__COS_DIAGNOSTICS__?.(event, Number(frame[1]), Number(frame[2]));
  else window.__COS_DIAGNOSTICS__?.(event);
}
