// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { openUrl } from "@tauri-apps/plugin-opener";
import { renderWithClient } from "../../test/renderWithClient";
import { connectionsApi, type DeploymentConnection, type ConnectionAccount } from "../../lib/connections";
import { ConnectWizard } from "./ConnectWizard";

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));
vi.mock("../StartFirstSync", () => ({
  StartFirstSync: () => <button>Start first sync</button>, useFirstSyncPending: () => true,
}));
const mail: DeploymentConnection = { id: "mail", type: "gmail", authMethod: "app-password", label: "Personal Gmail", accounts: [] };
const ms: DeploymentConnection = { id: "work", type: "microsoft", authMethod: "device-code", label: "Microsoft", accounts: [] };
const jira: DeploymentConnection = {
  id: "issues", type: "jira", authMethod: "mcp-basic", label: "Engineering", endpoint: "https://issues.example.com/api",
  keyRequestUrl: "https://issues.example.com/token", accounts: [],
};
const user = (id: string, status: ConnectionAccount["status"] = "connected"): ConnectionAccount => ({
  id, identity: status === "pending" ? null : `${id}@example.com`, status, legacy: false,
});
let connections: DeploymentConnection[];
beforeEach(() => {
  vi.restoreAllMocks();
  vi.mocked(openUrl).mockClear();
  vi.spyOn(connectionsApi, "list");
  vi.spyOn(connectionsApi, "add");
  vi.spyOn(connectionsApi, "verify");
  vi.spyOn(connectionsApi, "remove");
  vi.spyOn(connectionsApi, "sync");
  vi.spyOn(connectionsApi, "start");

  connections = [ms, mail];
  vi.mocked(connectionsApi.list).mockImplementation(async () => ({ schemaVersion: 1, connections }));
});
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

describe("Deployment onboarding", () => {
  it("uses the supplied connection order, labels and count, including repeated connector types", async () => {
    connections = [jira, { ...jira, id: "design", label: "Design", authMethod: "mcp-pat" }, mail];
    renderWithClient(<ConnectWizard onClose={vi.fn()} />);
    expect(await screen.findByRole("heading", { name: "Engineering" })).toBeTruthy();
    expect(screen.getByText("Screen 1 of 3")).toBeTruthy();
    click("Next");
    expect(screen.getByRole("heading", { name: "Design" })).toBeTruthy();
    click("Skip");
    expect(screen.getByRole("heading", { name: "Personal Gmail" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start first sync" })).toBeTruthy();
    click("Back");
    expect(screen.getByRole("heading", { name: "Design" })).toBeTruthy();
  });

  it("generic profiles do not show enterprise forms and an unsupported Microsoft choice initiates no login", async () => {
    renderWithClient(<ConnectWizard inline />);
    await screen.findByRole("heading", { name: "Microsoft" });
    click("Personal Outlook.com account");
    expect(screen.getByText("Not supported at this time")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add account" })).toBeNull();
    click("Next");
    expect(screen.queryByText("Google Workspace")).toBeNull();
    expect(screen.queryByText("API key")).toBeNull();
    expect(connectionsApi.start).not.toHaveBeenCalled();
    expect(connectionsApi.add).not.toHaveBeenCalled();
  });

  it("opens the configured connection by ID after reordering and displays the actual credential destination", async () => {
    connections = [mail, jira, ms];
    renderWithClient(<ConnectWizard initialConnectionId="issues" />);
    await screen.findByRole("heading", { name: "Engineering" });
    expect(screen.getByText(/https:\/\/issues.example.com\/api/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Get a credential for Engineering" }).getAttribute("href")).toBe(jira.keyRequestUrl);
  });

  it("renders safe instructions and only opens explicit HTTPS links on click", async () => {
    connections = [{ ...jira, instructionsMarkdown: "- **Request access** at [Portal](https://help.example.org/access).\n- [Unsafe](javascript:alert%281%29) ![beacon](https://track.example.org/p) <img src=x>" }];
    renderWithClient(<ConnectWizard inline />);
    const portal = await screen.findByRole("link", { name: "Portal" });
    expect(screen.getByText("Request access").tagName).toBe("STRONG");
    expect(screen.queryByRole("link", { name: "Unsafe" })).toBeNull();
    expect(document.querySelector("img")).toBeNull();
    expect(openUrl).not.toHaveBeenCalled();
    fireEvent.click(portal);
    expect(openUrl).toHaveBeenCalledWith("https://help.example.org/access");
  });

  it("only submits verified input to the selected newly allocated account; siblings remain visible", async () => {
    connections = [{ ...mail, accounts: [user("first")] }];
    vi.mocked(connectionsApi.add).mockImplementation(async () => {
      const second = user("second", "pending");
      connections = [{ ...mail, accounts: [user("first"), second] }];
      return second;
    });
    vi.mocked(connectionsApi.verify).mockImplementation(async () => {
      connections = [{ ...mail, accounts: [user("first"), user("second")] }];
    });
    renderWithClient(<ConnectWizard inline />);
    fireEvent.click(await screen.findByRole("button", { name: "Add another account" }));
    fireEvent.change(await screen.findByLabelText("Gmail address"), { target: { value: "second@gmail.com" } });
    fireEvent.change(screen.getByLabelText("Google app password"), { target: { value: "disposable" } });
    click("Connect Gmail");
    await screen.findByText("second@example.com");
    expect(connectionsApi.verify).toHaveBeenCalledWith(expect.objectContaining({ id: "mail" }), "second", "disposable", "second@gmail.com");
    expect(screen.getByText("first@example.com")).toBeTruthy();
  });

  it("collects a customer Jira site and verifies its user's email and masked token on the selected account", async () => {
    const cloud = { ...jira, authMethod: "cloud-api-token", endpoint: null, accounts: [user("customer", "pending")] };
    connections = [cloud];
    vi.mocked(connectionsApi.verify).mockRejectedValue(new Error("Verification failed"));
    renderWithClient(<ConnectWizard inline />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    const site = screen.getByLabelText<HTMLInputElement>("Jira Cloud site URL");
    const token = screen.getByLabelText<HTMLInputElement>("API token");
    expect(site.value).toBe("");
    expect(token.type).toBe("password");
    fireEvent.change(screen.getByLabelText("Account email"), { target: { value: "reader@example.org" } });
    fireEvent.change(token, { target: { value: "fixture-token" } });
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Verify and connect" }).disabled).toBe(true);
    fireEvent.change(site, { target: { value: "https://example.atlassian.net" } });
    click("Verify and connect");
    expect((await screen.findByRole("alert")).textContent).toContain("Verification failed");
    expect(connectionsApi.verify).toHaveBeenCalledWith(cloud, "customer", "fixture-token", "reader@example.org", site.value);
    expect(token.value).toBe("");
  });

  it("shows the site for each connected Jira Cloud account and restores it on reconnect", async () => {
    connections = [{ ...jira, authMethod: "cloud-api-token", endpoint: null,
      accounts: [{ ...user("reader"), site_url: "https://support.atlassian.net" }] }];
    renderWithClient(<ConnectWizard inline />);
    await screen.findByText("https://support.atlassian.net");
    click("Reconnect");
    expect(screen.getByLabelText<HTMLInputElement>("Jira Cloud site URL").value).toBe("https://support.atlassian.net");
    expect(screen.getByLabelText<HTMLInputElement>("Jira Cloud site URL").readOnly).toBe(true);
    expect(screen.getByLabelText<HTMLInputElement>("Account email").value).toBe("reader@example.com");
    expect(screen.getByLabelText<HTMLInputElement>("API token").value).toBe("");
  });

  it("requires confirmation for disconnect and targets only the selected account for sync and removal", async () => {
    connections = [{ ...mail, accounts: [user("first"), user("second")] }];
    vi.mocked(connectionsApi.sync).mockResolvedValue({ account_id: "second", items: 2, failed: [] });
    vi.mocked(connectionsApi.remove).mockImplementation(async () => { connections = [{ ...mail, accounts: [user("first")] }]; });
    renderWithClient(<ConnectWizard inline />);
    await screen.findByText("first@example.com");
    fireEvent.click(screen.getAllByRole("button", { name: "Sync" })[1]);
    await screen.findByText(/2 items synced/);
    expect(connectionsApi.sync).toHaveBeenCalledWith("mail", "second");
    fireEvent.click(screen.getAllByRole("button", { name: "Disconnect" })[1]);
    expect(connectionsApi.remove).not.toHaveBeenCalled();
    click("Confirm disconnect");
    await waitFor(() => expect(screen.queryByText("second@example.com")).toBeNull());
    expect(connectionsApi.remove).toHaveBeenCalledWith("mail", "second");
    expect(screen.getByText("first@example.com")).toBeTruthy();
  });

  it("displays profile errors without falling back to hardcoded connections", async () => {
    vi.mocked(connectionsApi.list).mockRejectedValue(new Error("connections.2.id is duplicated"));
    renderWithClient(<ConnectWizard inline />);
    expect((await screen.findByRole("alert")).textContent).toContain("connections.2.id is duplicated");
    expect(screen.queryByRole("button", { name: "Add account" })).toBeNull();
  });
});
