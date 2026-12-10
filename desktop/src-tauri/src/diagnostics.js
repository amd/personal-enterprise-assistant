// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

(() => {
  const send = (event, line = null, column = null) =>
    window.__TAURI_INTERNALS__.invoke("frontend_diagnostic", { event, line, column })
      .catch(() => { console.warn("Chief of Staff diagnostic bridge unavailable"); });
  window.__COS_DIAGNOSTICS__ = send;
  window.addEventListener("error", e => send(
    e instanceof ErrorEvent ? "javascript_error" : "resource_error",
    e instanceof ErrorEvent ? e.lineno : null,
    e instanceof ErrorEvent ? e.colno : null
  ), true);
  window.addEventListener("unhandledrejection", () => send("unhandled_rejection"));
  window.addEventListener("DOMContentLoaded", () => send("dom_ready"));
  window.addEventListener("load", () => send("window_loaded"));
  send("script_ready");
})();
