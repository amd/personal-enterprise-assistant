// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { api } from "../lib/api";
import { useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export function OpenServiceLog({ reveal = false }: { reveal?: boolean }) {
  const label = reveal ? "Show in File Explorer" : "Open log file";
  const [error, setError] = useState("");
  const [opening, setOpening] = useState(false);
  async function show() {
    setOpening(true);
    setError("");
    const started = performance.now();
    const id = crypto.randomUUID().replaceAll("-", "");
    function report(outcome: Parameters<typeof api.desktopAction>[2]) {
      // Never block a local file operation on the availability of the service.
      void api.desktopAction(reveal ? "reveal_log" : "open_log", id, outcome,
        Math.round(performance.now() - started)).catch(() => {});
    }
    report("started");
    let timeout: number | undefined;
    try {
      const found = await Promise.race([
        invoke<boolean>(reveal ? "reveal_service_log" : "open_service_log"),
        new Promise<"timeout">((resolve) => {
          timeout = window.setTimeout(() => resolve("timeout"), 5000);
        }),
      ]);
      report(found === "timeout" ? "timeout" : found ? "launched" : "missing");
      if (found === "timeout") {
        setError(reveal ? "File Explorer did not respond. Try Open log file."
          : "The log took too long to open. Retry or copy the log path above.");
      } else if (!found) {
        setError("The live service log is unavailable.");
      }
    } catch {
      report("failed");
      setError(reveal ? "Could not open File Explorer. Try Open log file."
        : "Could not open the live service log. Copy the path above to attach it.");
    } finally {
      window.clearTimeout(timeout);
      setOpening(false);
    }
  }

  return (
    <>
      <button
        type="button"
        disabled={opening}
        onClick={() => void show()}
        title={reveal ? "Select cos.log in File Explorer" : "Open cos.log in your text editor"}
        className="rounded-md border border-zinc-500 px-2 py-1.5 text-xs font-medium hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 dark:border-control"
      >
        {opening ? "Opening…" : label}
      </button>
      {error && <p role="alert" className="mt-2 text-rose-700 dark:text-rose-400">{error}</p>}
    </>
  );
}
