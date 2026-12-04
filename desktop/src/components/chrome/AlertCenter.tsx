// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useRef, useState } from "react";
import { Bell, CircleNotch, X } from "@phosphor-icons/react";
import { useAlerts, type Alert } from "../../hooks/useAlerts";
import { AlertRow } from "./AlertRow";

/** One anchored, non-modal surface for notifications and shared preparation. */
export function AlertCenter() {
  const { alerts, dismiss, clear } = useAlerts();
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const anchor = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const flyout = useRef<HTMLDivElement>(null);
  const revealed = useRef(new Set<string>());
  const id = useId();

  useEffect(() => {
    let reveal = false;
    for (const alert of alerts) {
      if (alert.reveal && !revealed.current.has(alert.id)) {
        revealed.current.add(alert.id);
        reveal = true;
      }
    }
    if (reveal) setOpen(true);
  }, [alerts]);

  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => {
      if (!anchor.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (flyout.current?.contains(document.activeElement)) trigger.current?.focus();
      setOpen(false);
    };
    document.addEventListener("mousedown", away);
    window.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", away);
      window.removeEventListener("keydown", escape);
    };
  }, [open]);

  const busy = alerts.filter((alert) => alert.activity?.working).length;
  const bad = alerts.filter((alert) => alert.tone === "error" || alert.tone === "warning").length;
  const announcement = alerts.map((alert) => alert.message).join(". ");

  function openFromKeyboard() {
    setOpen(true);
    requestAnimationFrame(() => flyout.current?.querySelector<HTMLElement>("button, [tabindex='0']")?.focus());
  }

  return (
    <div ref={anchor} className="relative">
      <button
        ref={trigger}
        onClick={() => setOpen((shown) => !shown)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            openFromKeyboard();
          }
        }}
        aria-label={`Alerts${alerts.length ? ` (${alerts.length})` : ""}${busy ? `, ${busy} active` : ""}`}
        aria-expanded={open}
        aria-controls={id}
        title="Activity and notifications"
        className="relative h-8 w-11 grid place-items-center text-zinc-600 dark:text-ink-secondary hover:bg-zinc-200/70 dark:hover:bg-surface-hover transition-colors"
      >
        {busy ? <CircleNotch size={16} className="animate-spin" /> : <Bell size={15} weight={bad ? "fill" : "regular"} />}
        {bad > 0 && <span className="absolute top-1.5 right-2.5 h-1.5 w-1.5 rounded-full bg-rose-500" />}
      </button>
      <span className="sr-only" role="status" aria-live="polite">{announcement}</span>
      {open && (
        <div
          ref={flyout} id={id} role="region" aria-label="Activity and notifications"
          className="absolute right-0 top-full mt-1 w-[26rem] max-w-[calc(100vw-1rem)] max-h-96 overflow-y-auto rounded-md border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-lg z-50"
        >
          <div className="flex items-center justify-between px-3 py-2 border-b border-zinc-100 dark:border-separator">
            <span className="text-xs font-medium text-zinc-600 dark:text-ink-secondary">Activity and notifications</span>
            {alerts.length > 0 && <button onClick={clear} className="text-xs text-zinc-600 dark:text-ink-secondary">Clear all</button>}
          </div>
          {alerts.length === 0 ? (
            <p className="px-3 py-6 text-center text-xs text-zinc-600 dark:text-ink-secondary">Nothing to report.</p>
          ) : alerts.map((alert) => (
            <div key={alert.id} className="relative border-b border-zinc-100 dark:border-separator last:border-0 pr-6">
              <AlertRow
                alert={alert}
                expanded={expanded === alert.id}
                detailsId={`${id}-${alert.id}`}
                onClick={() => setExpanded((current) => current === alert.id ? null : alert.id)}
              />
              {expanded === alert.id && alert.detail && <AlertDetails id={`${id}-${alert.id}`} alert={alert} />}
              {!alert.persistent && !alert.activity?.working && (
                <button
                  onClick={() => dismiss(alert.id)} aria-label={`Dismiss ${alert.message}`}
                  className="absolute top-2 right-1 p-1 text-zinc-600 dark:text-ink-secondary"
                ><X size={14} /></button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function AlertDetails({ alert, id }: { alert: Alert; id: string }) {
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState("");
  return (
    <div id={id} className="px-3 pb-3 text-xs text-zinc-700 dark:text-ink-primary">
      <p className="whitespace-pre-wrap break-words">{alert.detail}</p>
      {error && <p role="alert" className="mt-2">{error}</p>}
      {alert.retry && <button
        disabled={retrying}
        className="mt-2 rounded border border-zinc-400 dark:border-control px-3 py-1 disabled:opacity-60"
        onClick={async () => {
          setRetrying(true);
          setError("");
          try { await alert.retry?.(); }
          catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
          finally { setRetrying(false); }
        }}
      >{retrying ? "Retrying…" : "Retry"}</button>}
    </div>
  );
}
