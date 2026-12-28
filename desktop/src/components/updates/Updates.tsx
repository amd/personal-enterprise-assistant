// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { isMac } from "../../lib/platform";
import { check as checkUpdate } from "@tauri-apps/plugin-updater";
import type { Update } from "@tauri-apps/plugin-updater";
import { relaunch } from "@tauri-apps/plugin-process";
import { openUrl } from "@tauri-apps/plugin-opener";

type Phase = "idle" | "checking" | "current" | "available" | "installing" | "error" | "install-error";
type State = { phase: Phase; message: string; percent?: number };
type Updates = State & { enabled: boolean; deferred: boolean; defer: () => void; check: () => Promise<void>; install: () => Promise<void> };
const Context = createContext<Updates | null>(null);
const CHECK_INTERVAL = 6 * 60 * 60 * 1000;
const RELEASES = import.meta.env.VITE_MSI_RELEASES_URL || "https://github.com/amd/chief-of-staff/releases";

function ReleasesLink() {
  const [url, setUrl] = useState<string | null | undefined>(() => isTauri() ? undefined : RELEASES);
  useEffect(() => {
    if (!isTauri()) return;
    let active = true;
    invoke<string | null>("update_releases_page")
      .then((page) => { if (active) setUrl(page); })
      .catch(() => { if (active) setUrl(null); });
    return () => { active = false; };
  }, []);
  if (url === undefined) return null;
  if (!url) return <span className="text-xs">Ask your administrator for the signed MSI.</span>;
  return <a className="text-xs underline" href={url} onClick={(event) => {
    event.preventDefault();
    void openUrl(url);
  }}>Download the MSI from Releases</a>;
}

export function UpdateProvider({ children, enabled = isTauri() && !import.meta.env.DEV && !isMac(),
  startupDelayMs = 5000 }: { children: ReactNode; enabled?: boolean; startupDelayMs?: number }) {
  const [state, setState] = useState<State>({ phase: "idle", message: "" });
  const [deferred, setDeferred] = useState(false);
  const pending = useRef<Update | null>(null);
  const busy = useRef(false);
  const alive = useRef(true);
  const publish = useCallback((next: State) => { if (alive.current) setState(next); }, []);

  const check = useCallback(async () => {
    if (!enabled || busy.current) return;
    busy.current = true;
    publish({ phase: "checking", message: "Checking for updates…" });
    try {
      await pending.current?.close();
      pending.current = null;
      const update = await checkUpdate({ timeout: 20000 });
      if (!alive.current) { await update?.close(); return; }
      pending.current = update;
      setDeferred(false);
      publish(update
        ? { phase: "available", message: `Version ${update.version} is available.` }
        : { phase: "current", message: "You're up to date." });
    } catch {
      publish({ phase: "error", message: "Could not check for updates. Check your network connection and try again." });
    } finally { busy.current = false; }
  }, [enabled, publish]);

  const install = useCallback(async () => {
    const update = pending.current;
    if (!update || busy.current) return;
    busy.current = true;
    setDeferred(false);
    publish({ phase: "installing", message: "Downloading update…" });
    let total: number | undefined;
    let downloaded = 0;
    try {
      await update.downloadAndInstall((event) => {
        if (event.event === "Started") total = event.data.contentLength;
        if (event.event === "Progress") downloaded += event.data.chunkLength;
        publish({ phase: "installing", message: event.event === "Finished"
          ? "Installing update…" : "Downloading update…",
          percent: total ? Math.min(100, Math.round(downloaded / total * 100)) : undefined });
      }, { timeout: 30 * 60 * 1000 });
      await relaunch();
    } catch (error) {
      const reason = /signature/i.test(String(error))
        ? "The download failed signature verification."
        : "The update could not be installed.";
      publish({ phase: "install-error", message: reason + " Check for updates to retry or install manually." });
    } finally { busy.current = false; }
  }, [publish]);

  useEffect(() => {
    alive.current = true;
    if (!enabled) return;
    const startup = window.setTimeout(() => { void check(); }, startupDelayMs);
    const interval = window.setInterval(() => { void check(); }, CHECK_INTERVAL);
    return () => {
      alive.current = false;
      window.clearTimeout(startup);
      window.clearInterval(interval);
      void pending.current?.close();
    };
  }, [enabled, check, startupDelayMs]);

  return <Context.Provider value={{ ...state, enabled, deferred, defer: () => setDeferred(true), check, install }}>{children}</Context.Provider>;
}

const button = "rounded-md border border-zinc-300 dark:border-control px-3 py-1.5 text-xs disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2";

export function UpdateControls() {
  const updates = useContext(Context);
  if (!updates) return null;
  // There is no signed macOS update feed yet, so the shell loads no updater.
  if (isMac()) return <p className="mt-4 text-xs">This Mac app does not update itself. Install a newer version over it when one is available.</p>;
  if (!updates.enabled) return <p className="mt-4 text-xs">Updates are available in the installed app.</p>;
  const busy = updates.phase === "checking" || updates.phase === "installing";
  return <div className="mt-4 space-y-3">
    <p className="text-xs text-zinc-600 dark:text-ink-secondary" role="status">
      {updates.message || "Updates are checked automatically."}
      {updates.percent !== undefined ? ` ${updates.percent}%` : ""}
    </p>
    <div className="flex gap-2">
      <button type="button" className={button} disabled={busy} onClick={() => { void updates.check(); }}>Check for updates</button>
      {(updates.phase === "error" || updates.phase === "install-error") && <ReleasesLink />}
      {updates.phase === "available" && <button type="button" className={`${button} bg-accent text-black`} onClick={() => { void updates.install(); }}>Install and restart</button>}
    </div>
  </div>;
}

/** Routine background checks stay in About. Surface failures after a user starts an install. */
export function UpdateNotice() {
  const updates = useContext(Context);
  if (!updates || !["available", "installing", "install-error"].includes(updates.phase)
    || (updates.phase !== "installing" && updates.deferred)) return null;
  return <aside aria-label="Application update" className="fixed bottom-5 left-1/2 -translate-x-1/2 z-50 rounded-lg border border-zinc-300 dark:border-separator bg-white dark:bg-surface-raised dark:text-ink-primary px-5 py-3 shadow-lg flex items-center gap-4">
    <span className="text-xs" role="status">{updates.message}{updates.percent !== undefined ? ` ${updates.percent}%` : ""}</span>
    {updates.phase === "install-error" && <>
      <button type="button" className={button} onClick={() => { void updates.check(); }}>Retry</button>
      <ReleasesLink />
      <button type="button" className={button} onClick={updates.defer}>Dismiss</button>
    </>}
    {updates.phase === "available" && <button type="button" className={`${button} bg-accent text-black whitespace-nowrap`} onClick={() => { void updates.install(); }}>Install and restart</button>}
    {updates.phase === "available" && <button type="button" className={`${button} whitespace-nowrap`} onClick={updates.defer}>Not now</button>}
  </aside>;
}
