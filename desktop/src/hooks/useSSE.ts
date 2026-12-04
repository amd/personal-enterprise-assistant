// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from "react";
import { getApiToken } from "../lib/auth";
import { BASE_URL } from "../lib/api";

export interface ServerEvent {
  type: string;
  data: Record<string, unknown>;
}

/**
 * Subscribes to /events and calls `onEvent` for each pipeline event as it
 * arrives. Built on fetch + a stream reader rather than `EventSource`,
 * because `EventSource` cannot set an Authorization header -- and putting
 * the token in the URL instead is exactly the leak api.ts avoids everywhere
 * else (query strings end up in history, proxy logs, and browser memory
 * dumps).
 *
 * Reconnects with backoff on drop; a closed lid or a sleeping laptop ends
 * the stream from the server side, not with an error this hook should
 * escalate.
 */
/**
 * End of one SSE frame. **CRLF is not optional here, and `"\n\n"` alone is the
 * bug this pattern exists to prevent.**
 *
 * The spec allows CR, LF or CRLF as a line terminator, and our server
 * (`sse_starlette`) emits CRLF: `event: sync.progress\r\ndata: {...}\r\n\r\n`.
 * There are no two adjacent `\n` in that -- a `\r` sits between them -- so an
 * `indexOf("\n\n")` never matches, the buffer grows without bound, and *not one
 * event is ever delivered*. It fails completely and silently: the connection is
 * open, the server is writing, `onEvent` simply never fires, and every symptom
 * shows up somewhere else as "the UI did not react".
 *
 * Non-global on purpose: `exec` must restart at index 0 on each pass, since the
 * loop below consumes from the front of the buffer each time.
 */
const FRAME_SEPARATOR = /\r?\n\r?\n/;

export function useSSE(onEvent: (event: ServerEvent) => void): void {
  const handler = useRef(onEvent);
  handler.current = onEvent;

  useEffect(() => {
    let cancelled = false;
    let controller: AbortController | null = null;
    let retryDelay = 1000;

    async function connect(): Promise<void> {
      while (!cancelled) {
        controller = new AbortController();
        try {
          const token = await getApiToken();
          const response = await fetch(`${BASE_URL}/events`, {
            headers: { Authorization: `Bearer ${token}`, Accept: "text/event-stream" },
            signal: controller.signal,
          });
          if (!response.body) throw new Error("no response body");
          retryDelay = 1000; // a successful connect resets the backoff

          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";

          while (!cancelled) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });

            let separator: RegExpExecArray | null;
            while ((separator = FRAME_SEPARATOR.exec(buffer)) !== null) {
              const frame = buffer.slice(0, separator.index);
              buffer = buffer.slice(separator.index + separator[0].length);
              parseFrame(frame, handler.current);
            }
          }
        } catch {
          // Connection dropped or never opened. Fall through to the retry
          // wait below; a laptop waking from sleep is the common case.
        }
        if (cancelled) return;
        await new Promise((resolve) => setTimeout(resolve, retryDelay));
        retryDelay = Math.min(retryDelay * 2, 30_000);
      }
    }

    void connect();
    return () => {
      cancelled = true;
      controller?.abort();
    };
  }, []);
}

function parseFrame(frame: string, onEvent: (event: ServerEvent) => void): void {
  let type = "message";
  const dataLines: string[] = [];
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith("event:")) type = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (type === "ping" || dataLines.length === 0) return;
  try {
    onEvent({ type, data: JSON.parse(dataLines.join("\n")) as Record<string, unknown> });
  } catch {
    // A malformed frame must not take the whole subscription down with it.
  }
}
