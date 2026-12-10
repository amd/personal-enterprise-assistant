// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from "react";
import { useAlerts } from "../../hooks/useAlerts";
import { AlertRow } from "./AlertRow";

/** How long a toast stays before it is only in the alert centre. */
const LINGER_MS = 6_000;

/**
 * Transient copies of new alerts, bottom-right, inside the main window.
 *
 * The alert centre is where things *are*; this is where they *arrive*. Both
 * render `AlertRow`, so a toast and its row are the same object seen twice
 * rather than two descriptions that can disagree.
 *
 * A toast appears once per alert id, so a download that polls once a second
 * does not announce itself sixty times -- but its row in the toast keeps
 * updating while it is on screen, which is what makes the bar move there.
 *
 * It is an in-app overlay, not an OS notification and not a window. Windows
 * toast notifications would need a tray registration and would survive the
 * app being closed, which is wrong for "a model is downloading right now".
 */
export function Toasts() {
  const { alerts, unannounced, markAnnounced, dismiss } = useAlerts();
  const [showing, setShowing] = useState<string[]>([]);
  const timers = useRef(new Set<ReturnType<typeof setTimeout>>());

  useEffect(() => {
    const fresh = unannounced.filter((alert) => !showing.includes(alert.id));
    if (fresh.length === 0) return;
    fresh.forEach((alert) => markAnnounced(alert.id));
    setShowing((current) => [...current, ...fresh.map((alert) => alert.id)]);
    const timer = setTimeout(() => {
      timers.current.delete(timer);
      setShowing((current) =>
        current.filter((id) => !fresh.some((alert) => alert.id === id)),
      );
    }, LINGER_MS);
    timers.current.add(timer);
  }, [unannounced, showing, markAnnounced]);

  useEffect(() => {
    const activeTimers = timers.current;
    return () => {
      activeTimers.forEach(clearTimeout);
      activeTimers.clear();
    };
  }, []);

  // Read back out of the store rather than held: the toast shows the row's
  // *current* state, so a download that advances while it is up advances on
  // screen, and one that is dismissed from the centre disappears from here.
  const live = showing
    .map((id) => alerts.find((alert) => alert.id === id))
    .filter((alert) => alert !== undefined);

  if (live.length === 0) return null;

  return (
    <div className="fixed bottom-4 right-4 z-40 flex flex-col gap-2 w-96 pointer-events-none">
      {live.map((alert) => (
        <div
          key={alert.id}
          className="pointer-events-auto rounded-md border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-lg"
          onClick={() => dismiss(alert.id)}
        >
          <AlertRow alert={alert} />
        </div>
      ))}
    </div>
  );
}
