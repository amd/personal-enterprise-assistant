// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, expect, it, vi } from "vitest";
import { connectionsApi, type DeploymentConnection } from "./connections";

vi.mock("./auth", () => ({ getApiToken: () => Promise.resolve("local-test-token") }));
afterEach(() => { vi.unstubAllGlobals(); });

const jira: DeploymentConnection = {
  id: "site", type: "jira", label: "Issue tracker", authMethod: "mcp-basic",
  endpoint: "https://jira.example.org/api", accounts: [],
};

it("sends credentials to the local account route with the destination shown to the user", async () => {
  const fetch = vi.fn<typeof window.fetch>().mockResolvedValue(new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  await connectionsApi.verify(jira, "second", "fixture-key", "reader@example.org");
  const [url, init] = fetch.mock.calls[0];
  expect(new URL(String(url)).hostname).toBe("127.0.0.1");
  expect(String(url)).toMatch(/\/connections\/site\/accounts\/second\/verify$/);
  expect(JSON.parse(String(init?.body))).toEqual({
    email: "reader@example.org", credential: "fixture-key",
    expected_endpoint: jira.endpoint, expected_tenant_id: null,
  });
});

it("submits the customer Jira site in the local verification body", async () => {
  const fetch = vi.fn<typeof window.fetch>().mockResolvedValue(new Response("{}"));
  vi.stubGlobal("fetch", fetch);
  const cloud = { ...jira, authMethod: "cloud-api-token", endpoint: null };
  await connectionsApi.verify(cloud, "account", "test-token", "test@example.org", "https://example.atlassian.net");
  const [url, init] = fetch.mock.calls[0];
  expect(new URL(String(url)).hostname).toBe("127.0.0.1");
  expect(JSON.parse(String(init?.body))).toEqual({
    expected_endpoint: null, expected_tenant_id: null, credential: "test-token",
    email: "test@example.org", site_url: "https://example.atlassian.net",
  });
});

it("does not retry credential submissions on an ambiguous network failure", async () => {
  const fetch = vi.fn().mockRejectedValue(new TypeError("connection lost"));
  vi.stubGlobal("fetch", fetch);
  await expect(connectionsApi.verify(jira, "second", "fixture-key")).rejects.toThrow();
  expect(fetch).toHaveBeenCalledTimes(1);
});
