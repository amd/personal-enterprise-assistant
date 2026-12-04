// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, afterEach } from "vitest";
import { authApi } from "./authApi";
import { ApiError } from "./api";

// `getApiToken` goes out over Tauri's IPC bridge, which does not exist under
// jsdom. Stubbed here rather than mocking `./api`, because `request` is the
// thing under test -- mocking the module it lives in would assert nothing.
vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("test-token") }));

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("authApi", () => {
  /**
   * The one behaviour the deleted duplicate claimed as its own.
   *
   * `/auth` answers a refused credential with a structured `detail` rather
   * than a sentence. A wrapper that reads only `detail` as a string leaves
   * `ApiError.reason` undefined and the wizard renders "Bad Request" in place
   * of the backend's actual message -- a plausible-looking regression that no
   * type error catches.
   */
  it("carries a structured detail's reason and message onto ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve({
          ok: false,
          status: 400,
          statusText: "Bad Request",
          json: () =>
            Promise.resolve({
              detail: { reason: "invalid_token", message: "That token was rejected." },
            }),
        }),
      ),
    );

    const failure = await authApi.jira({ email: "a@b.c", token: "nope" }).catch((e) => e);

    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).reason).toBe("invalid_token");
    expect((failure as ApiError).message).toBe("That token was rejected.");
    expect((failure as ApiError).status).toBe(400);
  });

  /**
   * `url` used to be hardcoded `""` here, which made the Cloud endpoint the
   * only reachable one from the UI no matter what the screen offered. That is
   * invisible from `JiraStep`'s own tests -- they mock this module, so they
   * assert what the step *passes in*, not what goes on the wire. This is the
   * only place the difference shows.
   */
  function captureBody() {
    // Typed args, so `calls[0][1]` is the init object rather than `never` --
    // `vi.fn(() => ...)` infers a zero-arity signature and an empty tuple.
    const fetchMock = vi.fn((_url: string, _init: RequestInit) =>
      Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) }),
    );
    vi.stubGlobal("fetch", fetchMock);
    return () => JSON.parse(String(fetchMock.mock.calls[0][1].body));
  }

  it("forwards the endpoint for an on-prem Jira", async () => {
    const body = captureBody();
    const url = "https://mcp-platform.amd.com/mcp/xilinx_atlassian";
    await authApi.jira({ token: "pat", url });
    expect(body()).toEqual({ email: "", token: "pat", url });
  });

  it("sends an empty url for Cloud, which selects the default endpoint", async () => {
    const body = captureBody();
    await authApi.jira({ email: "a@example.com", token: "tok" });
    expect(body()).toEqual({ email: "a@example.com", token: "tok", url: "" });
  });

  it("never assembles an Authorization header", async () => {
    // The backend owns `Basic <b64>` and `Token <pat>`; a UI that built either
    // would hold the finished credential in a JS string and make what the user
    // pasted differ from what is sent.
    const body = captureBody();
    await authApi.jira({ token: "pat", url: "https://example.test/mcp/x" });
    const sent = JSON.stringify(body());
    expect(sent).not.toMatch(/Basic /);
    expect(sent).not.toMatch(/Token /);
  });
});
