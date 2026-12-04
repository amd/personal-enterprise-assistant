// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from "react";
import { useAlerts, type AlertTone } from "../hooks/useAlerts";
import { retryModelActivity, useModelActivities, type ModelActivity, type ModelActivityStatus } from "../lib/modelActivities";

const TONES: Record<ModelActivityStatus, AlertTone> = {
  downloading: "working", loading: "working", ready: "done", failed: "error", unknown: "warning",
};
const LABELS: Record<ModelActivityStatus, string> = {
  downloading: "Downloading", loading: "Loading", ready: "Ready", failed: "Failed", unknown: "Unknown",
};

/** Bridges authoritative shared jobs into the existing general alert store. */
export function ModelActivityListener() {
  const { data, isError } = useModelActivities();
  const { raise } = useAlerts();
  const seen = useRef(new Map<string, string>());
  const previous = useRef<ModelActivity[]>([]);

  useEffect(() => {
    const snapshot = [...(data?.activities ?? [])];
    for (const activity of previous.current) {
      if (!snapshot.some((next) => next.id === activity.id) && ["downloading", "loading", "unknown"].includes(activity.status)) {
        snapshot.push({ ...activity, status: "unknown", percent: null, detail: "Activity missing after reconnect. Readiness is Unknown; retry preparation." });
      }
    }
    const activities = isError
      ? previous.current.map((activity): ModelActivity => activity.status === "downloading" || activity.status === "loading" || activity.status === "unknown"
        ? { ...activity, status: "unknown", percent: null, detail: "Connection lost. Readiness is Unknown; reconnect or retry preparation." }
        : activity)
      : snapshot;
    previous.current = activities;
    for (const activity of activities) {
      const signature = JSON.stringify(activity);
      if (seen.current.get(activity.id) === signature) continue;
      seen.current.set(activity.id, signature);
      const working = activity.status === "downloading" || activity.status === "loading";
      const multipleFiles = activity.total_files != null && activity.total_files > 1;
      const hasFileIndex = activity.file_index != null && activity.file_index > 0;
      raise({
        id: `model:${activity.id}`,
        message: `${activity.model} — ${LABELS[activity.status]}`,
        tone: TONES[activity.status],
        detail: activity.detail ?? (activity.status === "failed" || activity.status === "unknown"
          ? `${activity.model} is ${LABELS[activity.status]}. Retry preparation to check readiness.` : undefined),
        toast: false,
        reveal: working,
        persistent: working || activity.status === "unknown",
        activity: working ? {
          working: true,
          percent: multipleFiles && !hasFileIndex ? null : activity.percent,
          note: multipleFiles
            ? hasFileIndex
              ? `file ${activity.file_index} of ${activity.total_files}`
              : `${activity.total_files} files`
            : activity.bytes_downloaded != null
            ? `${activity.bytes_downloaded.toLocaleString()}${activity.bytes_total != null ? ` of ${activity.bytes_total.toLocaleString()}` : ""} bytes`
            : activity.percent != null ? `${activity.percent}%` : undefined,
        } : undefined,
        retry: activity.status === "failed" || activity.status === "unknown"
          ? () => retryModelActivity(activity.id) : undefined,
      });
    }
  }, [data, isError, raise]);
  return null;
}
