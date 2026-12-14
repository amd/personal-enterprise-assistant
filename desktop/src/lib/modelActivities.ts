// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  BackendUnreachableError,
  RequestTimeoutError,
  request,
} from "./api";
import type { components } from "./schema";

export type ModelActivity = components["schemas"]["ModelActivity"];
export type ModelActivityStatus = ModelActivity["status"];
export type ModelPurpose = components["schemas"]["ModelPrepareRequest"]["purpose"];
export type ModelActivitiesSnapshot = components["schemas"]["ModelActivitySnapshot"];
export type ModelPreparation = components["schemas"]["ModelPrepareResponse"];

export const modelActivitiesKey = ["model-activities"] as const;
const updates = new Set<(activities: ModelActivity[]) => void>();
const REQUEST_TIMEOUT_MS = 10_000;

export function queryModelActivities(signal?: AbortSignal): Promise<ModelActivitiesSnapshot> {
  return request("/model-activities", { signal }, REQUEST_TIMEOUT_MS);
}

function publish(result: ModelPreparation): ModelPreparation {
  updates.forEach((update) => update(result.activities));
  return result;
}

export async function prepareModelActivities(purpose: ModelPurpose, signal?: AbortSignal): Promise<ModelPreparation> {
  return publish(await request<ModelPreparation>("/model-activities/prepare", {
    method: "POST", body: JSON.stringify({ purpose }), signal,
  }, REQUEST_TIMEOUT_MS));
}

export async function retryModelActivity(id: string): Promise<ModelPreparation> {
  return publish(await request<ModelPreparation>(`/model-activities/${encodeURIComponent(id)}/retry`, { method: "POST" }, REQUEST_TIMEOUT_MS));
}

/** Snapshot polling also recovers jobs started before this webview mounted. */
export function useModelActivities() {
  const client = useQueryClient();
  useEffect(() => {
    const update = (incoming: ModelActivity[]) => {
      client.setQueryData<ModelActivitiesSnapshot>(modelActivitiesKey, (previous) => ({
        activities: [...(previous?.activities ?? []).filter((activity) => !incoming.some((next) => next.id === activity.id)), ...incoming],
      }));
      void client.invalidateQueries({ queryKey: modelActivitiesKey });
    };
    updates.add(update);
    return () => { updates.delete(update); };
  }, [client]);
  return useQuery({
    queryKey: modelActivitiesKey,
    queryFn: ({ signal }) => queryModelActivities(signal),
    refetchInterval: 1_000,
    refetchIntervalInBackground: true,
    retry: false,
  });
}

function abortError(): DOMException {
  return new DOMException("Model preparation cancelled", "AbortError");
}

function readinessFailure(cause: unknown): never {
  // The backend owns retries and its eight-second status budget. Keeping this
  // conversion here means Chat and dictation share plain recovery guidance,
  // without layering a second retry loop over its one request.
  if (
    cause instanceof RequestTimeoutError || cause instanceof BackendUnreachableError
    || (cause instanceof ApiError && cause.status === 503)
  ) {
    throw new Error(
      "Model status is temporarily unavailable. Check that Lemonade is running, then try again.",
    );
  }
  throw cause;
}

// request() owns its fetch controller. Race locally so cancellation is immediate
// even while a preparation request is still in flight; never cancel a shared job.
function detachOnAbort<T>(pending: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(abortError()); return; }
    const aborted = () => reject(abortError());
    signal.addEventListener("abort", aborted, { once: true });
    pending.then(resolve, reject).finally(() => signal.removeEventListener("abort", aborted));
  });
}

function pause(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(abortError()); return; }
    const aborted = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", aborted);
      resolve();
    }, 1_000);
    signal.addEventListener("abort", aborted, { once: true });
  });
}

/** Aborting detaches only this consumer; server-owned preparation keeps running. */
export async function waitForVoiceModels(
  onWaiting: (message: string) => void,
  signal: AbortSignal,
): Promise<void> {
  return waitForModels("voice", onWaiting, signal);
}

export async function waitForModels(
  purpose: ModelPurpose,
  onWaiting: (message: string) => void,
  signal: AbortSignal,
): Promise<void> {
  if (signal.aborted) throw abortError();
  const prepared = await detachOnAbort(prepareModelActivities(purpose, signal), signal)
    .catch(readinessFailure);
  if (signal.aborted) throw abortError();
  if (prepared.ready) return;
  const required = prepared.activities.map(({ id }) => id);
  if (required.length === 0) throw new Error("Model readiness is Unknown. Please retry preparation.");
  let activities = prepared.activities;
  while (true) {
    if (signal.aborted) throw abortError();
    const unavailable = activities.find((activity) => activity.status === "failed" || activity.status === "unknown");
    if (unavailable) throw new Error(unavailable.detail || `${unavailable.model} — ${unavailable.status === "failed" ? "Failed" : "Unknown"}. Please retry preparation.`);
    const waiting = activities.filter((activity) => activity.status !== "ready");
    if (waiting.length === 0) return;
    onWaiting(`Waiting for ${waiting.map((activity) => activity.model).join(", ")}`);
    await pause(signal);
    const snapshot = await detachOnAbort(queryModelActivities(signal), signal).catch(readinessFailure);
    activities = required.map((id) => {
      const current = snapshot.activities.find((activity) => activity.id === id);
      if (!current) throw new Error("Model readiness is Unknown after reconnect. Please retry preparation.");
      return current;
    });
  }
}
