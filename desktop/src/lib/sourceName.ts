// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** "outlook_mail" reads as a database column; this is for a person. */
const LABELS: Record<string, string> = {
  gmail: "Gmail",
  outlook_mail: "Mail",
  outlook_calendar: "Calendar",
  teams: "Teams",
  github: "GitHub",
  jira: "Jira",
  hackernews: "Hacker News",
  files: "Local files",
  shared: "Shared files",
  onenote: "OneNote",
};

export function connectorKey(source: string): string {
  return source.startsWith("account/") ? source.slice(source.lastIndexOf("/") + 1) : source;
}

export function connectorName(source: string): string {
  const key = connectorKey(source);
  // Account namespaces and unrecognized suffixes can contain private IDs.
  if (!Object.hasOwn(LABELS, key)) return key === source ? source : "Connected source";
  const label = LABELS[key];
  return key !== source && key.startsWith("outlook_") ? `Outlook ${label}` : label;
}

/** Account health and sync details both carry progress_feed.friendly_error phrases. */
export function connectorFailureMessage(source: string, error: unknown): string {
  const name = connectorName(source);
  const key = connectorKey(source);
  const plural = key === "files" || key === "shared";
  if (error === "unavailable. We'll try again next sync.") {
    return `${name} ${plural ? "are" : "is"} ${error}`;
  }
  if (error === "not connected") return `${name} ${plural ? "need" : "needs"} reconnecting.`;
  return `${name} couldn't sync.`;
}
