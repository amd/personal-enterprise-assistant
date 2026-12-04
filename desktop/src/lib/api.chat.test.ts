// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { api, resetBackendReachability } from "./api";

vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("test-token") }));

/**
 * What `POST /chat` carries about the starred task.
 *
 * The server decides which task "this" means from one body field, so the
 * field has to be on the wire every time -- not only when a task happens to
 * be starred. An absent `focus_task_key` and an empty one are different
 * things to a request validator, and "the star just does nothing" is the
 * failure that looks like the agent ignoring the user rather than like a
 * missing field.
 *
 * A sibling file rather than an addition to `api.test.ts`: that file is about
 * the activity-log stub and installs no `fetch` or `./auth` double, so
 * asserting a posted body there would mean giving it a second harness. This
 * one borrows `api.coldstart.test.ts`'s instead, with reachability already
 * true so the cold-start patience never engages and real timers suffice.
 */
function answerOnce() {
  return vi.fn(() =>
    Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ text: "ok", thread_id: "t1", tools_used: [] }),
    }),
  );
}

function postedBody(fetchMock: ReturnType<typeof answerOnce>): string {
  const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("http://127.0.0.1:8765/chat");
  expect(init.method).toBe("POST");
  return init.body as string;
}

beforeEach(() => {
  resetBackendReachability(true);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the task a chat turn is about", () => {
  it("rides on the request as focus_task_key", async () => {
    const fetchMock = answerOnce();
    vi.stubGlobal("fetch", fetchMock);

    await api.chat("hi", "t1", { focusTaskKey: "k1" });

    expect(postedBody(fetchMock)).toBe(
      '{"message":"hi","thread_id":"t1","focus_task_key":"k1"}',
    );
  });

  it("is sent as an empty string when the caller passes no options", async () => {
    // Not omitted: the field's absence and its emptiness must not be two
    // different cases for the server to tell apart.
    const fetchMock = answerOnce();
    vi.stubGlobal("fetch", fetchMock);

    await api.chat("hi");

    expect(JSON.parse(postedBody(fetchMock))).toEqual({
      message: "hi",
      thread_id: "",
      focus_task_key: "",
    });
  });

  it("is sent as an empty string when no task is starred", async () => {
    // `useCurrentTask` hands back `null` while the open list is empty, and
    // `null` is not a string the server's model can accept -- so this layer
    // is where it becomes "". Asserted here and nowhere above, so the
    // conversion has exactly one home.
    const fetchMock = answerOnce();
    vi.stubGlobal("fetch", fetchMock);

    await api.chat("hi", "t1", { focusTaskKey: null });

    expect(JSON.parse(postedBody(fetchMock)).focus_task_key).toBe("");
  });
});
