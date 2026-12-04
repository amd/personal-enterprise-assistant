// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";

/** How a row reads at a glance, before any of its words are. */
export type AlertTone = "info" | "working" | "done" | "warning" | "error";

/**
 * The right-hand column, present only when the task has something going on.
 *
 * `percent === null` with `working: true` is a real and common state --
 * something is happening and nobody can say how far along. It renders as an
 * indeterminate sweep rather than as 0%, which looks like a stall.
 */
export interface AlertActivity {
  working: boolean;
  percent?: number | null;
  /** "file 1 of 2", "1.2 GB of 2.5 GB". Shown under the bar. */
  note?: string;
}

export interface Alert {
  /** Stable across updates. A task that reports progress is *one* row being
   * rewritten, not a new row every poll. */
  id: string;
  tone: AlertTone;
  message: string;
  /** Long-form -- a stack trace, a server's own error. Shown on click, not
   * in the row: a row that wraps to six lines stops being a list. */
  detail?: string;
  /** Shared jobs are retained until authoritative completion, even if dismissed. */
  persistent?: boolean;
  /** Reveal the anchored flyout once per id, without moving focus. */
  reveal?: boolean;
  /** Model activities use the flyout only, never a duplicate toast. */
  toast?: boolean;
  retry?: () => Promise<unknown>;
  activity?: AlertActivity;
  at: number;
  /** Whether this has been shown as a toast already. */
  announced?: boolean;
}

type Upsert = Omit<Alert, "at" | "announced">;

interface Api {
  alerts: Alert[];
  /** Add a row, or rewrite the one with this `id` in place. */
  raise: (alert: Upsert) => void;
  dismiss: (id: string) => void;
  clear: () => void;
  /** The rows not yet shown as a toast, and a way to say they have been. */
  unannounced: Alert[];
  markAnnounced: (id: string) => void;
}

const AlertContext = createContext<Api | null>(null);

/**
 * Everything the app has to say that is not about the view you are looking at.
 *
 * Deliberately not about any one feature. A model download is the first
 * producer and will not be the last -- a failed sync, a stale token and a
 * long-running index all have the same shape: an icon, a sentence, and
 * sometimes a bar. The store knows that shape and nothing else, which is why
 * `Alert` has no fields named after dictation.
 *
 * **Keyed upsert, not append.** A download that polls once a second is one
 * row being rewritten; appending would turn a two-minute download into 120
 * rows. It also means the producer does not have to remember whether it has
 * reported this task before -- it just states the current truth.
 */
export function AlertProvider({ children }: { children: ReactNode }) {
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [announced, setAnnounced] = useState<Set<string>>(() => new Set());

  const raise = useCallback((next: Upsert) => {
    setAlerts((current) => {
      const existing = current.find((alert) => alert.id === next.id);
      // `at` is preserved on an update so an in-progress task does not jump
      // to the top of the list every time its percentage moves.
      const merged: Alert = { ...next, at: existing?.at ?? Date.now() };
      return existing
        ? current.map((alert) => (alert.id === next.id ? merged : alert))
        : [merged, ...current];
    });
  }, []);

  const dismiss = useCallback((id: string) => {
    setAlerts((current) => current.filter((alert) => alert.id !== id || alert.persistent || alert.activity?.working));
  }, []);

  const clear = useCallback(() => {
    setAlerts((current) => current.filter((alert) => alert.persistent || alert.activity?.working));
  }, []);

  const markAnnounced = useCallback((id: string) => {
    setAnnounced((current) => current.has(id) ? current : new Set([...current, id]));
  }, []);

  const value = useMemo<Api>(
    () => ({
      alerts,
      raise,
      dismiss,
      clear,
      unannounced: alerts.filter((alert) => alert.toast !== false && !announced.has(alert.id)),
      markAnnounced,
    }),
    [alerts, raise, dismiss, clear, markAnnounced, announced],
  );

  return <AlertContext.Provider value={value}>{children}</AlertContext.Provider>;
}

export function useAlerts(): Api {
  const api = useContext(AlertContext);
  if (!api) throw new Error("useAlerts outside an AlertProvider");
  return api;
}
