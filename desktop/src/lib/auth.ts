// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { invoke } from "@tauri-apps/api/core";

// The token lives only in memory on this side too. It is fetched once via
// Tauri's own IPC bridge -- a channel arbitrary web content cannot reach,
// unlike the loopback HTTP API that api/security.py protects -- and never
// written to localStorage, where a compromised extension or a devtools
// inspection could read it back after the fact.
let cached: string | null = null;
let inFlight: Promise<string> | null = null;

export async function getApiToken(): Promise<string> {
  if (cached) return cached;
  if (!inFlight) {
    inFlight = invoke<string>("get_api_token").then((token) => {
      cached = token;
      inFlight = null;
      return token;
    });
  }
  return inFlight;
}

/** Force the next call to re-fetch. Used if the backend restarts and rotates the token. */
export function clearCachedToken(): void {
  cached = null;
}
