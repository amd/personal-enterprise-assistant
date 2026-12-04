// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useVoiceConfig } from "../hooks/useApi";
import { boundAccelerator } from "../lib/dictation";
import { DICTATION_ACTION, HOTKEY_EVENT } from "../lib/voiceEvents";
import { useAlerts } from "../hooks/useAlerts";

/**
 * Bind the *stored* dictation hotkey once the webview can ask for it.
 *
 * No native startup binding races the stored disabled/rebound configuration.
 *
 * It runs **once**. Later changes are rebound by the settings section itself,
 * which is where a registration failure can be shown to the person who
 * caused it; reacting to every config change here as well would fire two
 * rebinds for one edit and race them. The guard is a ref rather than an
 * empty dependency list because the configuration is not loaded on the first
 * render, and an effect that ran before the data arrived would bind nothing
 * and never try again.
 *
 * Mounted beside the app because settings may never be opened.
 */
export function VoiceHotkeyBinder() {
  const { data } = useVoiceConfig();
  const done = useRef(false);
  const { raise } = useAlerts();

  useEffect(() => {
    let active = true;
    let dispose: (() => void) | undefined;
    void listen(HOTKEY_EVENT, () => {
      if (active) window.dispatchEvent(new Event(DICTATION_ACTION));
    }).then((unlisten) => {
      if (active) dispose = unlisten;
      else unlisten();
    }).catch((cause) => {
      if (active) raise({
        id: "voice-hotkey-listener",
        tone: "error",
        message: "Could not listen for the dictation shortcut.",
        detail: String(cause),
      });
    });
    return () => { active = false; dispose?.(); };
  }, [raise]);

  useEffect(() => {
    if (!data || done.current) return;
    done.current = true;
    void invoke("rebind_hotkey", { accelerator: boundAccelerator(data) }).catch(
      (cause) => {
        raise({
          id: "voice-hotkey-binding",
          tone: "error",
          message: "Could not bind the dictation shortcut.",
          detail: String(cause),
        });
      },
    );
  }, [data, raise]);

  return null;
}
