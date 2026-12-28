// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { api } from "../lib/api";
import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { fileManager } from "../lib/platform";

export function OpenServiceLog({ reveal = false }: { reveal?: boolean }) {
  const label = reveal ? `Show in ${fileManager()}` : "Open log file";
  const [error, setError] = useState("");
  const [cooldown, setCooldown] = useState(false);
  const latest = useRef("");
  useEffect(() => {
    if (!cooldown) return;
    const timer = window.setTimeout(() => setCooldown(false), 1000);
    return () => window.clearTimeout(timer);
  }, [cooldown]);

  async function show() {
    setCooldown(true);
    setError("");
    const started = performance.now();
    const id = crypto.randomUUID().replaceAll("-", "");
    latest.current = id;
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
      if (latest.current !== id) return;
      if (found === "timeout") {
        setError(reveal ? `${fileManager()} did not respond. Try Open log file.`
          : "The log took too long to open. Retry or copy the log path above.");
      } else if (!found) {
        setError("The live service log is unavailable.");
      }
    } catch {
      report("failed");
      if (latest.current !== id) return;
      setError(reveal ? `Could not open ${fileManager()}. Try Open log file.`
        : "Could not open the live service log. Copy the path above to attach it.");
    } finally {
      window.clearTimeout(timeout);
    }
  }

  return (
    <>
      <button
        type="button"
        disabled={cooldown}
        onClick={() => void show()}
        title={reveal ? `Select cos.log in ${fileManager()}` : "Open cos.log in your text editor"}
        className="rounded-md border border-zinc-500 px-2 py-1.5 text-xs font-medium enabled:hover:underline disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 dark:border-control"
      >
        {label}
      </button>
      {error && <p role="alert" className="mt-2 text-rose-700 dark:text-rose-400">{error}</p>}
    </>
  );
}
