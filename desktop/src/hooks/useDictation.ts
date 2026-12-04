// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Recorder } from "../lib/dictation";
import { waitForVoiceModels } from "../lib/modelActivities";

type Status = "idle" | "waiting" | "ready" | "starting" | "recording" | "transcribing" | "error";
interface Session {
  composer: string | null;
  recorder: Recorder;
  abort: AbortController;
  hasAudio: boolean;
}

async function openMicrophone(candidate: Session): Promise<void> {
  let timeout: ReturnType<typeof setTimeout> | undefined;
  let detach = () => {};
  try {
    await Promise.race([
      candidate.recorder.start(() => {}),
      new Promise<void>((_resolve, reject) => {
        const abort = () => reject(new DOMException("Microphone request cancelled", "AbortError"));
        candidate.abort.signal.addEventListener("abort", abort, { once: true });
        detach = () => candidate.abort.signal.removeEventListener("abort", abort);
        timeout = setTimeout(() => {
          candidate.recorder.discard();
          reject(new Error("Microphone did not respond. Check Windows microphone privacy permissions and your input device, then try again."));
        }, 8_000);
      }),
    ]);
  } finally {
    clearTimeout(timeout);
    detach();
  }
}

/** Audio and asynchronous results belong to one composer, never the next chat. */
export function useDictation(composer: string | null, insert: (text: string) => void) {
  const [view, setView] = useState<{ status: Status; message: string }>({ status: "idle", message: "" });
  const phase = useRef<Status>("idle");
  const session = useRef<Session | null>(null);
  const currentComposer = useRef(composer);
  const deliver = useRef(insert);
  currentComposer.current = composer;
  deliver.current = insert;

  const update = (status: Status, message = "") => {
    phase.current = status;
    setView({ status, message });
  };
  const owns = (candidate: Session) =>
    session.current === candidate && !candidate.abort.signal.aborted
      && currentComposer.current === candidate.composer;
  const foreground = () => document.visibilityState === "visible" && document.hasFocus()
    && !document.querySelector('[aria-modal="true"]');

  const cancel = useCallback(() => {
    const requestSent = phase.current === "transcribing";
    const previous = session.current;
    session.current = null;
    previous?.abort.abort();
    previous?.recorder.discard();
    phase.current = "idle";
    setView({
      status: "idle",
      message: requestSent ? "Dictation result discarded. A transcription request already sent may still finish." : "",
    });
  }, []);

  useLayoutEffect(() => {
    cancel();
    return cancel;
  }, [composer, cancel]);

  // Permission may still be pending when the window loses focus. A late
  // permission grant must release its tracks rather than start hidden capture.
  useLayoutEffect(() => {
    const blur = () => {
      if (phase.current === "starting") cancel();
    };
    const visibility = () => { if (document.visibilityState !== "visible") blur(); };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && session.current) {
        event.preventDefault();
        cancel();
      }
    };
    window.addEventListener("blur", blur);
    document.addEventListener("visibilitychange", visibility);
    window.addEventListener("keydown", escape);
    return () => {
      window.removeEventListener("blur", blur);
      document.removeEventListener("visibilitychange", visibility);
      window.removeEventListener("keydown", escape);
    };
  }, [cancel]);

  async function transcribe(candidate: Session): Promise<void> {
    update("transcribing", "Transcribing and cleaning up…");
    try {
      const reply = await api.transcribe(candidate.recorder.take());
      if (!owns(candidate)) return;
      if (!reply.text.trim()) throw new Error("Transcription returned no text. Retry or discard the recording.");
      // Revoke ownership before delivery, so no subsequent activation or
      // duplicate completion can insert this recording a second time.
      session.current = null;
      candidate.recorder.discard();
      candidate.abort.abort();
      update("idle");
      deliver.current(reply.text);
    } catch (cause) {
      if (!owns(candidate)) return;
      update("error", cause instanceof Error ? cause.message : "Transcription failed. Retry or discard the recording.");
    }
  }

  async function toggle(): Promise<void> {
    if (phase.current === "transcribing") return;
    if (phase.current === "waiting" || phase.current === "starting") {
      cancel();
      return;
    }
    if (phase.current === "recording" && session.current) {
      const candidate = session.current;
      candidate.recorder.stop();
      candidate.hasAudio = true;
      await transcribe(candidate);
      return;
    }
    // Failed audio is kept until the user explicitly retries or discards it.
    if (session.current?.hasAudio) return;
    cancel();
    const candidate: Session = { composer, recorder: new Recorder(), abort: new AbortController(), hasAudio: false };
    session.current = candidate;
    update("waiting", "Preparing voice models…");
    let requestingMicrophone = false;
    try {
      await waitForVoiceModels((message) => {
        if (owns(candidate)) update("waiting", message);
      }, candidate.abort.signal);
      if (!owns(candidate)) return;
      if (!foreground()) {
        session.current = null;
        candidate.abort.abort();
        candidate.recorder.discard();
        update("ready", "Voice models ready. Activate the microphone to start.");
        return;
      }
      requestingMicrophone = true;
      update("starting", "Waiting for microphone permission…");
      await openMicrophone(candidate);
      if (!owns(candidate)) {
        candidate.recorder.discard();
        return;
      }
      if (!foreground()) {
        cancel();
        return;
      }
      update("recording", "Recording — activate the microphone to transcribe. Escape cancels.");
    } catch (cause) {
      if (!owns(candidate)) return;
      candidate.recorder.discard();
      session.current = null;
      candidate.abort.abort();
      const message = cause instanceof Error ? cause.message : String(cause);
      update("error", requestingMicrophone ? `Microphone unavailable: ${message}` : message);
    }
  }

  async function retry(): Promise<void> {
    const candidate = session.current;
    if (phase.current === "error" && candidate?.hasAudio) await transcribe(candidate);
  }

  const isBusy = () => ["waiting", "starting", "recording", "transcribing"].includes(phase.current);
  return {
    ...view,
    toggle,
    cancel,
    retry,
    canRetry: view.status === "error" && !!session.current?.hasAudio,
    busy: isBusy(),
    isBusy,
  };
}
