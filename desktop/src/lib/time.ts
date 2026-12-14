// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Every timestamp in the API is UTC ISO-8601 with a trailing Z (time_utils.isoformat
// on the backend). Formatting always converts to the browser's local zone --
// there is no server-side timezone conversion to trust or duplicate here.

export function parseIso(value: string): Date {
  return new Date(value);
}

const TIME_FMT = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const DAY_FMT = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short" });
const FULL_FMT = new Intl.DateTimeFormat(undefined, {
  weekday: "short",
  day: "numeric",
  month: "short",
  hour: "numeric",
  minute: "2-digit",
});

// Carry the rounded tenth into the next minute instead of showing 60.0s.
export function formatDuration(ms: number): string {
  const seconds = ms / 1000;
  if (ms < 59_950) return `${seconds.toFixed(1)}s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}m ${whole % 60}s`;
}

export function formatTime(value: string): string {
  return TIME_FMT.format(parseIso(value));
}

export function formatDay(value: string): string {
  return DAY_FMT.format(parseIso(value));
}

export function formatFull(value: string): string {
  return FULL_FMT.format(parseIso(value));
}

/** "Today", "Tomorrow", or a short weekday+date, matching the local calendar day. */
export function dayLabel(value: string): string {
  const date = parseIso(value);
  const now = new Date();
  const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const diffDays = Math.round((startOfDay(date) - startOfDay(now)) / 86_400_000);
  if (diffDays === 0) return "Today";
  if (diffDays === 1) return "Tomorrow";
  return DAY_FMT.format(date);
}

/** Minutes since local midnight, for positioning a moment inside a day timeline. */
export function minutesSinceMidnight(date: Date): number {
  return date.getHours() * 60 + date.getMinutes();
}

const HOUR_FMT = new Intl.DateTimeFormat(undefined, { hour: "numeric" });

/** "7 AM", "2 PM" -- a bare hour label for a day timeline's gridlines. */
export function hourLabel(hour: number): string {
  const date = new Date();
  date.setHours(hour % 24, 0, 0, 0);
  return HOUR_FMT.format(date);
}

/** "<1m ago", "34m ago", "4h ago", "8d ago" -- coarse on purpose, this is ambient status, not a clock. */
export function relativeToNow(value: string | null): string {
  if (!value) return "never";
  const diffMs = Date.now() - parseIso(value).getTime();
  const minutes = Math.floor(diffMs / 60_000);
  if (minutes < 1) return "<1m ago";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

/** A task's age is based on the earliest dated source linked to it. */
export function firstSeenLabel(value: string | null | undefined): string {
  if (!value) return "Age unknown";
  const firstSeenAt = parseIso(value).getTime();
  if (!Number.isFinite(firstSeenAt)) return "Age unknown";
  const ageMs = Math.max(0, Date.now() - firstSeenAt);
  if (ageMs < 86_400_000) return `First seen ${relativeToNow(value)}`;
  const days = Math.floor(ageMs / 86_400_000);
  return `First seen ${days} day${days === 1 ? "" : "s"} ago`;
}
