// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Connector names are safe to show. Account namespaces and their hashes are not. */
const CONNECTOR_NAMES: Record<string, string> = {
  files: "Local files",
  github: "GitHub",
  gmail: "Gmail",
  hackernews: "Hacker News",
  jira: "Jira",
  onenote: "OneNote",
  outlook_calendar: "Outlook Calendar",
  outlook_mail: "Outlook Mail",
  shared: "Shared files",
  teams: "Teams",
};

const ACCOUNT_PREFIX = "account/";
const GRAPH_STATUS = /^(?:(?:UpstreamError|AuthError|OneNote discovery failed|sharedWithMe failed):\s*)?graph\s+(?:HTTP|returned)\s+(\d{3})\b/i;
const SAFE_TEMPORARY_OUTAGE = /^unavailable\. We'll try again next sync\.$/i;
const SAFE_AUTHENTICATION_FAILURE = /^(?:(?:AuthError|OneNote discovery failed):\s*)?(?:not connected|not signed in(?: to Microsoft Graph)?)\.?$/i;
const AUTHENTICATION_FAILURE = /unauthori[sz]ed|forbidden|expired|credential|token/i;

/** The stable connector suffix of an account namespace, when it is known. */
export function connectorKey(source: string): string | null {
  const key = source.startsWith(ACCOUNT_PREFIX) ? source.split("/").at(-1) : source;
  return key && CONNECTOR_NAMES[key] ? key : null;
}

export function isAccountScopedSource(source: string): boolean {
  return source.startsWith(ACCOUNT_PREFIX);
}

/** A name that can be rendered without exposing account IDs or namespace hashes. */
export function connectorName(source: string): string {
  const key = connectorKey(source);
  if (key) return CONNECTOR_NAMES[key];
  return isAccountScopedSource(source) ? "Connected source" : source.replaceAll("_", " ");
}

/** A human action for a source failure. Raw backend errors never reach the UI. */
export function connectorFailureMessage(source: string, error: unknown): string {
  const name = connectorName(source);
  const text = typeof error === "string" ? error : "";
  const plural = name === "Local files" || name === "Shared files";
  // The envelope begins with the response status. Its body can carry an
  // unrelated status or token phrase, so it cannot determine this message.
  const graphStatus = GRAPH_STATUS.exec(text)?.[1];
  if (graphStatus === "503" || graphStatus === "504" || SAFE_TEMPORARY_OUTAGE.test(text)) {
    return `${name} ${plural ? "are" : "is"} unavailable. We'll try again next sync.`;
  }
  if (
    graphStatus === "401"
    || graphStatus === "403"
    || SAFE_AUTHENTICATION_FAILURE.test(text)
  ) {
    return `${name} ${plural ? "need" : "needs"} reconnecting.`;
  }
  if (graphStatus) return `${name} couldn't sync.`;
  if (AUTHENTICATION_FAILURE.test(text)) return `${name} ${plural ? "need" : "needs"} reconnecting.`;
  return `${name} couldn't sync.`;
}
