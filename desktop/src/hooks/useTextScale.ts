// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useSyncExternalStore } from "react";
import { invoke } from "@tauri-apps/api/core";
import { isMac } from "../lib/platform";

export const TEXT_SCALE_KEY = "cos.textScale";
export const TEXT_SCALE_OPTIONS = [100, 110, 125, 150, 175, 200] as const;
const DEFAULT = 100;

const listeners = new Set<() => void>();

function stored(): number {
  const value = Number(localStorage.getItem(TEXT_SCALE_KEY));
  return (TEXT_SCALE_OPTIONS as readonly number[]).includes(value) ? value : DEFAULT;
}

function apply(percent: number): void {
  // Outside Tauri (tests, plain browser) there is no webview zoom to set.
  invoke("apply_text_scale", { percent }).catch(() => {});
}

/** 100% is "match Windows" -- WebView2 already applies that setting -- so
 * choosing it removes the key rather than storing it. */
export function setTextScale(next: number): void {
  if (next === DEFAULT) localStorage.removeItem(TEXT_SCALE_KEY);
  else localStorage.setItem(TEXT_SCALE_KEY, String(next));
  apply(next);
  listeners.forEach((listener) => listener());
}

function step(direction: 1 | -1): void {
  const options = TEXT_SCALE_OPTIONS as readonly number[];
  const index = options.indexOf(stored()) + direction;
  if (index >= 0 && index < options.length) setTextScale(options[index]);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTextScale(): { percent: number; setPercent: (percent: number) => void } {
  return { percent: useSyncExternalStore(subscribe, stored), setPercent: setTextScale };
}

/** Mounted once, in `App`: applies the stored zoom and owns Ctrl +/-/0
 * (Command on macOS), the zoom keys every other desktop app uses. */
export function useTextScaleShortcuts(): void {
  useEffect(() => {
    apply(stored());
    const onKey = (event: KeyboardEvent) => {
      const [wanted, other] = isMac()
        ? [event.metaKey, event.ctrlKey] : [event.ctrlKey, event.metaKey];
      if (!wanted || other || event.altKey) return;
      if (event.key === "=" || event.key === "+") step(1);
      else if (event.key === "-" || event.key === "_") step(-1);
      else if (event.key === "0") setTextScale(DEFAULT);
      else return;
      event.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
