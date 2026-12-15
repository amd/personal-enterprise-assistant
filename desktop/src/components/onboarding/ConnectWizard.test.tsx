// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { openUrl } from "@tauri-apps/plugin-opener";
import { renderWithClient } from "../../test/renderWithClient";
import { api } from "../../lib/api";
import { keys } from "../../hooks/useApi";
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
  vi.spyOn(api, "desktopAction").mockResolvedValue(undefined);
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
  it("reports an empty onboarding profile without sending connection data", async () => {
    connections = [];
    renderWithClient(<ConnectWizard inline />);
    await screen.findByText("No connections configured.");
    expect(api.desktopAction).toHaveBeenCalledWith(
      "onboarding", expect.stringMatching(/^[a-f0-9]{32}$/), "empty", 0, undefined,
    );
  });

  it("uses the supplied connection order, labels and count, including repeated connector types", async () => {
    connections = [jira, { ...jira, id: "design", label: "Design", authMethod: "mcp-pat" }, mail];
    renderWithClient(<ConnectWizard onClose={vi.fn()} />);
    expect(await screen.findByRole("heading", { name: "Engineering" })).toBeTruthy();
    expect(screen.getByText("Screen 1 of 3")).toBeTruthy();
    click("Next");
    expect(screen.getByRole("heading", { name: "Design" })).toBeTruthy();
    click("Next");
    expect(screen.getByRole("heading", { name: "Personal Gmail" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start first sync" })).toBeTruthy();
    click("Back");
    expect(screen.getByRole("heading", { name: "Design" })).toBeTruthy();
  });

  it.each([true, false])("shows only the current profile entry in either host (inline=%s)", async (inline) => {
    connections = [{ id: "outlook", type: "outlook", authMethod: "unavailable", label: "Outlook.com", accounts: [] }, mail];
    renderWithClient(<ConnectWizard inline={inline} onClose={vi.fn()} />);
    await screen.findByRole("heading", { name: "Outlook.com" });
    expect(screen.getByText(/Personal Outlook.com sign-in is not available/)).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("button", { name: /work or school/i })).toBeNull();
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

  it.each([
    [ms, keys.graphHealth, "expired"],
    [ms, keys.graphHealth, "needs_sign_in"],
  ] as const)("reflects the startup health reading for the migrated account only (%s, %s, %s)", async (entry, key, state) => {
    connections = [{ ...entry, accounts: [{ ...user("old"), legacy: true }, user("new")] }, mail];
    const { client } = renderWithClient(<ConnectWizard inline />, [[key, { state }]]);
    await screen.findByText("Reconnect required");
    expect(screen.getAllByText("Connected")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Reconnect" })).toBeTruthy();
    expect(connectionsApi.start).not.toHaveBeenCalled();
    client.setQueryData(key, { state: "ok" });
    await waitFor(() => expect(screen.getAllByText("Connected")).toHaveLength(2));
  });

  it("does not suggest changing credentials when a service is unreachable", async () => {
    connections = [{ ...ms, accounts: [{ ...user("old"), legacy: true }] }];
    renderWithClient(<ConnectWizard inline />, [[keys.graphHealth, { state: "unreachable" }]]);
    await screen.findByText("Status unavailable");
    expect(screen.queryByText("Connected")).toBeNull();
    expect(screen.queryByRole("button", { name: "Reconnect" })).toBeNull();
  });

  it.each([true, false])("separates gateway actions from key setup (inline=%s)", async (inline) => {
    const endpoint = "https://models.example.com/v1";
    connections = [{
      id: "gateway", type: "gateway", label: "Model gateway", authMethod: "api-key",
      endpoint, instructionsMarkdown: "Request a key.", keyRequestUrl: "https://models.example.com/access",
      accounts: [{ ...user("gateway"), identity: endpoint }],
    }, mail];
    renderWithClient(<ConnectWizard inline={inline} onClose={vi.fn()} />);
    await screen.findByText("Connected");
    expect(screen.getAllByText(/models\.example\.com\/v1/)).toHaveLength(1);
    expect(screen.queryByText("Request a key.")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByRole("button", { name: "Replace key" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add another key" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();
    click("Manage");
    expect(screen.getByRole("button", { name: "Add another key" })).toBeTruthy();
    click("Replace key");
    expect(connectionsApi.add).not.toHaveBeenCalled();
    expect(screen.getByText("Request a key.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Get an API key" })).toBeTruthy();
    expect(screen.getByLabelText("API key")).toBeTruthy();
    click("Cancel");
    expect(screen.queryByText("Request a key.")).toBeNull();
    expect(Boolean(screen.queryByText(/Settings → Onboarding/))).toBe(!inline);
  });

  it("keeps the original gateway connected while adding a separate key", async () => {
    const endpoint = "https://models.example.com/v1";
    const gateway: DeploymentConnection = {
      id: "models", type: "gateway", label: "Model gateway", authMethod: "api-key", endpoint,
      accounts: [{ ...user("first"), identity: endpoint }],
    };
    connections = [gateway];
    vi.mocked(connectionsApi.add).mockImplementation(async () => {
      const pending = user("second", "pending");
      connections = [{ ...gateway, accounts: [...gateway.accounts, pending] }];
      return pending;
    });
    renderWithClient(<ConnectWizard inline />);
    fireEvent.click(await screen.findByRole("button", { name: "Manage" }));
    click("Add another key");
    const input = await screen.findByLabelText("API key");
    expect(document.activeElement).toBe(input);
    expect(within(screen.getByRole("group", { name: "Gateway key 1" })).getByText("Connected")).toBeTruthy();
    expect(screen.getByRole("group", { name: "Gateway key 2" }).contains(input)).toBe(true);
    click("Cancel");
    expect(connectionsApi.remove).not.toHaveBeenCalled();
    expect(connectionsApi.verify).not.toHaveBeenCalled();
    expect(connectionsApi.add).toHaveBeenCalledWith("models");
  });

  it.each([true, false])("shows the next action for missing, pending and expired accounts (inline=%s)", async (inline) => {
    connections = [mail, { ...jira, accounts: [user("reader", "reauth_required")] }];
    vi.mocked(connectionsApi.add).mockImplementation(async () => {
      const account = user("first", "pending");
      connections = [{ ...mail, accounts: [account] }, connections[1]];
      return account;
    });
    renderWithClient(<ConnectWizard inline={inline} onClose={vi.fn()} />);
    await screen.findByText("Disconnected");
    click("Connect");
    await screen.findByLabelText("Gmail address");
    click("Cancel");
    expect(screen.getByText("Disconnected")).toBeTruthy();
    click("Connect");
    expect(screen.getByLabelText("Gmail address")).toBeTruthy();
    expect(connectionsApi.add).toHaveBeenCalledTimes(1);
    click("Cancel");
    click("Next");
    expect(screen.getByText("Reconnect required")).toBeTruthy();
    expect(screen.queryByText("Connected")).toBeNull();
    click("Reconnect");
    expect(screen.getByLabelText("API token")).toBeTruthy();
    expect(connectionsApi.add).toHaveBeenCalledTimes(1);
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
    fireEvent.click(await screen.findByRole("button", { name: "Manage" }));
    click("Add another account");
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
    click("Manage");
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
    const second = within(screen.getByRole("group", { name: "second@example.com" }));
    fireEvent.click(second.getByRole("button", { name: "Manage" }));
    fireEvent.click(second.getByRole("button", { name: "Sync" }));
    await screen.findByText(/2 items synced/);
    expect(connectionsApi.sync).toHaveBeenCalledWith("mail", "second");
    fireEvent.click(second.getByRole("button", { name: "Disconnect" }));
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
