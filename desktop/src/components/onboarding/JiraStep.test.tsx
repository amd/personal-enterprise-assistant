// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
import { render } from "@testing-library/react";
import { JiraStep } from "./JiraStep";
import { authApi } from "../../lib/authApi";

// The step's job is to send the right *shape* to the right endpoint. Stubbing
// at the api layer is what makes that observable.
vi.mock("../../lib/authApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/authApi")>();
  return { ...actual, authApi: { ...actual.authApi, jira: vi.fn() } };
});
// `openUrl` reaches for Tauri, which is not running under vitest.
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

const jira = vi.mocked(authApi.jira);
const ONPREM = "https://mcp-platform.amd.com/mcp/xilinx_atlassian";

function stored() {
  return { credential: "jira", length: 50, sha256_12: "abc123def456", account: "", detail: "" };
}

function choose(label: string) {
  fireEvent.click(screen.getByRole("button", { name: new RegExp(label, "i") }));
}

function type(labelText: RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(labelText), { target: { value } });
}

beforeEach(() => {
  vi.clearAllMocks();
  jira.mockResolvedValue(stored() as never);
});

describe("choosing which Jira", () => {
  it("offers your own Jira Cloud site first", () => {
    render(<JiraStep onConnected={vi.fn()} />);
    expect(screen.getByRole("button", { name: /Your Jira Cloud site/i }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: /Xilinx Jira/i }).getAttribute("aria-pressed")).toBe("false");
  });

  it("asks for an email on Cloud and not on Xilinx", () => {
    render(<JiraStep onConnected={vi.fn()} />);
    expect(screen.queryByLabelText(/Atlassian account email/i)).toBeTruthy();

    choose("Xilinx Jira");
    // The whole point of the on-prem shape: a PAT identifies the user alone.
    // Asking for an email here is what sent people to the wrong Jira.
    expect(screen.queryByLabelText(/Atlassian account email/i)).toBeNull();
    expect(screen.queryByLabelText(/Personal access token/i)).toBeTruthy();
  });
});

describe("what it sends", () => {
  it("sends email and token to the configured Cloud endpoint", async () => {
    render(<JiraStep onConnected={vi.fn()} />);
    choose("Atlassian Cloud");
    type(/Atlassian account email/i, "me@example.com");
    type(/API token/i, "ATATT-secret");
    fireEvent.click(screen.getByRole("button", { name: /^Connect$/i }));

    await waitFor(() => expect(jira).toHaveBeenCalled());
    expect(jira).toHaveBeenCalledWith({ email: "me@example.com", token: "ATATT-secret", url: "" });
  });

  it("sends the token and the xilinx endpoint, with no email, for on-prem", async () => {
    render(<JiraStep onConnected={vi.fn()} />);
    choose("Xilinx Jira");
    type(/Personal access token/i, "NTU1-secret");
    fireEvent.click(screen.getByRole("button", { name: /^Connect$/i }));

    await waitFor(() => expect(jira).toHaveBeenCalled());
    expect(jira).toHaveBeenCalledWith({ token: "NTU1-secret", url: ONPREM });
  });

  it("sends the customer site and account for a direct connection", async () => {
    render(<JiraStep onConnected={vi.fn()} />);
    choose("Your Jira Cloud site");
    type(/Jira Cloud site URL/i, "https://example.atlassian.net");
    type(/Atlassian account email/i, "me@example.com");
    type(/API token/i, "example-token");
    fireEvent.click(screen.getByRole("button", { name: /^Connect$/i }));
    await waitFor(() => expect(jira).toHaveBeenCalledWith({
      email: "me@example.com", token: "example-token", site: "https://example.atlassian.net", url: "",
    }));
  });

  it("never assembles a header itself", async () => {
    // The backend owns `Token <pat>` and `Basic <b64>`. A UI that prefixed the
    // scheme would make what the user pasted differ from what is sent.
    render(<JiraStep onConnected={vi.fn()} />);
    choose("Xilinx Jira");
    type(/Personal access token/i, "NTU1-secret");
    fireEvent.click(screen.getByRole("button", { name: /^Connect$/i }));

    await waitFor(() => expect(jira).toHaveBeenCalled());
    const sent = JSON.stringify(jira.mock.calls[0][0]);
    expect(sent).not.toMatch(/Token /);
    expect(sent).not.toMatch(/Basic /);
  });
});

describe("switching instance after a connection", () => {
  it("throws the previous form away", async () => {
    // Otherwise a "Saved" panel from the *other* server stays on screen
    // claiming this one is done.
    render(<JiraStep onConnected={vi.fn()} />);
    choose("Atlassian Cloud");
    type(/Atlassian account email/i, "me@example.com");
    type(/API token/i, "ATATT-secret");
    fireEvent.click(screen.getByRole("button", { name: /^Connect$/i }));
    await screen.findByText(/Saved 50 characters/i);

    choose("Xilinx Jira");
    expect(screen.queryByText(/Saved 50 characters/i)).toBeNull();
    expect(screen.queryByLabelText(/Personal access token/i)).toBeTruthy();
  });
});
