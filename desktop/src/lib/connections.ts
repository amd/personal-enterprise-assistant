// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useQuery } from "@tanstack/react-query";
import { request } from "./api";
import type { GraphFinish, GraphStart } from "./types";

export type ConnectionType = "microsoft" | "gmail" | "gateway" | "jira" | "github" | "hackernews";

export interface ConnectionAccount {
  id: string;
  identity: string | null;
  site_url?: string | null;
  status: "pending" | "connected" | "reauth_required";
  legacy: boolean;
}

export interface DeploymentConnection {
  id: string;
  type: ConnectionType;
  label: string;
  authMethod: string;
  endpoint?: string | null;
  tenantId?: string | null;
  keyRequestUrl?: string | null;
  instructionsMarkdown?: string | null;
  accounts: ConnectionAccount[];
}

export const connectionsKey = ["deployment-connections"] as const;

function accountsPath(id: string) {
  return `/connections/${encodeURIComponent(id)}/accounts`;
}

function accountPath(id: string, account: string) {
  return `${accountsPath(id)}/${encodeURIComponent(account)}`;
}

function post<T>(url: string, body?: object) {
  return request<T>(url, { method: "POST", body: body && JSON.stringify(body) }, undefined, false);
}

// The server compares the displayed destination before sending a user-entered
// credential. Changing deployment.json while this screen is open must fail closed.
function destination(connection: DeploymentConnection) {
  return { expected_endpoint: connection.endpoint ?? null, expected_tenant_id: connection.tenantId ?? null };
}

export const connectionsApi = {
  list: () => request<{ schemaVersion: number; connections: DeploymentConnection[] }>("/connections"),
  add: (connection: string) => post<ConnectionAccount>(accountsPath(connection)),
  verify: (connection: DeploymentConnection, account: string, credential: string, email?: string, siteUrl?: string) =>
    post<unknown>(`${accountPath(connection.id, account)}/verify`, { ...destination(connection), email, credential, site_url: siteUrl }),
  start: (connection: DeploymentConnection, account: string) =>
    post<GraphStart>(`${accountPath(connection.id, account)}/start`, destination(connection)),
  finish: (connection: string, account: string) => post<GraphFinish>(`${accountPath(connection, account)}/finish`),
  remove: (connection: string, account: string) =>
    request<void>(accountPath(connection, account), { method: "DELETE" }, undefined, false),
  sync: (connection: string, account: string) =>
    post<{ account_id: string; items: number; failed: string[] }>(`${accountPath(connection, account)}/sync`),
};

export function useConnections() {
  return useQuery({ queryKey: connectionsKey, queryFn: connectionsApi.list, retry: false });
}
