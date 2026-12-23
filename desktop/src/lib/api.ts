// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { APP_NAME } from "./app";
import { getApiToken } from "./auth";
import type {
  Activity,
  ActivityEntry,
  Briefing,
  CalendarEvent,
  ChatReply,
  ChatRetention,
  ChatSession,
  ChatSessionDetail,
  Manual,
  ModelStatus,
  Proposal,
  ScopeKind,
  ScopeRow,
  ScopeSource,
  ServiceStatus,
  SourceState,
  SupportLogExport,
  TaskDetail,
  TaskNoteUpdate,
  TaskRow,
  UsageExport,
  UsageReport,
  VoiceAsrDownload,
  VoiceAsrModels,
  VoiceConfig,
  VoiceConfigPatch,
  VoiceTranscript,
} from "./types";

// Matches config.py's Settings.api_port default. Overridable so a packaged
// build that picked a different port at install time still works; read from
// a Tauri-provided value once that exists, hardcoded for now since only one
// port is ever configured in this codebase today.
const BASE_URL = "http://127.0.0.1:8765";

export class ApiError extends Error {
  /**
   * `reason` is the machine-readable half of a structured `detail`.
   *
   * Most of the API answers with a sentence, and a sentence is all a banner
   * needs. Dictation is the exception: "the model is not installed" and "the
   * model is installed and will not start" are both 409s with opposite
   * remedies, and picking between them by matching words in the message is
   * how they come to be confused. So a route that needs to be acted on
   * differently sends `{reason, message, ...}` and this carries the `reason`
   * through; `detail` stays the human sentence either way, so every existing
   * caller is unaffected.
   */
  constructor(
    public status: number,
    public detail: string,
    public reason?: string,
    /** The whole structured detail, for the fields beyond `reason`. */
    public data?: Record<string, unknown>,
  ) {
    super(detail);
  }
}

/** Thrown when the backend cannot be reached at all, as opposed to answering with an error. */
export class BackendUnreachableError extends Error {}

/**
 * Cold-start patience, in one place.
 *
 * The service and the app are started by the same logon task, so they race:
 * measured on a real install, `cosw` started at 13:37:21 and the app at
 * 13:37:33, and `cos serve` needs tens of seconds to bind. Every query fired
 * into a refused connection, and the app rendered "Could not reach the Chief
 * of Staff service" over a backend that came up moments later and stayed up.
 *
 * React Query's `retry` cannot fix this from where it sits. Several hooks
 * pass `retry: false` deliberately -- "a server error is not a transient one
 * worth hiding behind three silent retries" -- which is right for a 500 and
 * wrong for a refused connection. The distinction is only available *here*,
 * where the two are actually told apart, so the waiting belongs here and not
 * in a policy every call site has to opt into correctly.
 *
 * **Patient only until the backend has answered once.** A cold start deserves
 * forty-five seconds; a backend that was up and has since died deserves a
 * fast, visible failure, because by then the banner is true. `seenBackend`
 * is what separates those two, and it is per-process: a reload re-enters the
 * patient state, which is correct, because a reload is also when the user
 * might have just started the service by hand.
 *
 * A rejected fetch can also mean the server handled a POST but its response
 * was lost. Callers with side effects that cannot safely be repeated must set
 * `retryConnectionErrors` to false; they surface that uncertain outcome after
 * one attempt. Existing callers retain the startup-patience default.
 */
const COLD_START_MS = 45_000;
const WARM_RETRY_MS = 3_000;
const BACKOFF_MS = [250, 500, 1_000, 2_000, 3_000];

let seenBackend = false;

/** Test seam. The cold-start window would otherwise make a test that exercises
 * an unreachable backend take forty-five seconds. */
export function resetBackendReachability(seen = false): void {
  seenBackend = seen;
}

const sleep = (ms: number) => new Promise((done) => window.setTimeout(done, ms));

/** Thrown when a call that was given a deadline did not answer inside it.
 *
 * Distinct from `BackendUnreachableError` on purpose: a refused connection
 * says `cos serve` is not there, while this says it is there and did not
 * answer. The remedies differ, so a view that offers "retry" must be able to
 * tell them apart. */
export class RequestTimeoutError extends Error {}

/**
 * Per-call deadline, in ms. Opt-in rather than global.
 *
 * Nothing in this client had a deadline before: every call was a bare `fetch`,
 * which only settles when the OS gives up. That is survivable for the routes
 * that back a whole view -- they render a spinner and the user can see the app
 * is waiting -- but not for one that backs a strip in a corner of the rail,
 * where a hung request is indistinguishable from "nothing has happened yet"
 * and nothing ever comes along to disturb it.
 *
 * Deliberately not applied to every call. `POST /chat` is a model turn and can
 * legitimately take minutes; a timeout chosen to suit `/usage` would abort it
 * mid-answer. So the deadline is a property of the route that asked for one,
 * and `/usage` is the only route that does today.
 */
export async function request<T>(path: string, init?: RequestInit, timeoutMs?: number, retryConnectionErrors = true): Promise<T> {
  const token = await getApiToken();
  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
    ...(init?.headers as Record<string, string> | undefined),
  };
  // A multipart body must carry a boundary, and only the browser knows what
  // it chose -- so the header is DELETED rather than overwritten. Setting it
  // to "multipart/form-data" by hand is the same bug with extra steps: the
  // boundary goes missing and the server answers `400 Missing 'file' field`,
  // which reads like a validation error rather than the header mistake it is.
  //
  // Nothing else may be added here. `allow_headers` on the API is exactly
  // ["Authorization", "Content-Type"], and any additional header fails the
  // CORS preflight silently.
  if (init?.body instanceof FormData) delete headers["Content-Type"];

  // Our own controller even when the caller passed a signal: `init.signal` is
  // only used by the SSE stream, which does not go through here.
  const controller = timeoutMs === undefined ? null : new AbortController();
  const timer = controller ? window.setTimeout(() => controller.abort(), timeoutMs) : undefined;
  try {
    let response: Response;
    const deadline = Date.now() + (seenBackend ? WARM_RETRY_MS : COLD_START_MS);
    for (let attempt = 0; ; attempt++) {
      try {
        response = await fetch(`${BASE_URL}${path}`, {
          ...init,
          signal: controller?.signal,
          headers,
        });
        break;
      } catch (cause) {
        // The abort surfaces here as a generic fetch rejection, so the signal
        // -- not the error -- is what says which of the two this was. A
        // deadline the caller set is theirs; waiting past it to be patient
        // about startup would override an explicit instruction.
        if (controller?.signal.aborted) {
          throw new RequestTimeoutError(`${path} did not answer within ${timeoutMs}ms`, { cause });
        }
        if (!retryConnectionErrors) {
          throw new BackendUnreachableError(
            "The connection to the service was interrupted. The request was not retried; its outcome may be unknown. Check saved results before trying again.",
            { cause },
          );
        }
        if (Date.now() >= deadline) {
          console.error("fetch failed", path, cause);
          throw new BackendUnreachableError(
            `Could not reach the ${APP_NAME} service (${String(cause)}). Is \`cos serve\` running?`,
            { cause },
          );
        }
        await sleep(BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)]);
      }
    }
    // One answer of any kind -- a 401 and a 500 both count -- proves the
    // service is listening, which is the only thing the patience above is
    // waiting for.
    seenBackend = true;

    if (!response.ok) {
      let detail = response.statusText;
      let reason: string | undefined;
      let data: Record<string, unknown> | undefined;
      try {
        const body = (await response.json()) as {
          detail?: string | Record<string, unknown>;
        };
        if (typeof body.detail === "string") detail = body.detail;
        else if (body.detail) {
          // FastAPI puts whatever the handler raised under `detail`, so a
          // structured one arrives as an object here rather than as a string.
          // All three halves are kept: `reason` to branch on, `message` to
          // show, and the object for anything else the route sent.
          data = body.detail;
          reason = typeof data.reason === "string" ? data.reason : undefined;
          if (typeof data.message === "string") detail = data.message;
        }
      } catch {
        // body was not JSON; the status text is all we have
      }
      throw new ApiError(response.status, detail, reason, data);
    }

    if (response.status === 204) return undefined as T;
    // Inside the try, so the deadline covers reading the body too: headers can
    // arrive promptly on a response whose body then never finishes.
    return (await response.json()) as T;
  } finally {
    window.clearTimeout(timer);
  }
}

/** Deadline for `GET /usage`. Long enough for a cold query over the ledger,
 * short enough that the strip says something before the 60s refetch would
 * have replaced the request anyway. */
const USAGE_TIMEOUT_MS = 8_000;

/** Deadline for `GET /logs`, once it exists. Same argument as `/usage`: the
 * card is a transient disclosure in a corner of the rail, and a hung request
 * there is indistinguishable from "nothing has happened yet". Defined now and
 * named in the swap comment below so the replacement cannot forget it. */
export const ACTIVITY_TIMEOUT_MS = 8_000;

// ---------------------------------------------------------------------------
// Activity-log stub. Everything between this banner and its closing one is
// TEMPORARY and goes away with `GET /logs` -- see `api.activityLog`.
// ---------------------------------------------------------------------------

type ActivityLogStubMode = "populated" | "empty" | "error";

/** Where the stub's branch is chosen.
 *
 * `localStorage` rather than a module-local variable, because the empty and
 * error states have to be screenshot-able from a RUNNING app. A module-local
 * export is unreachable from a Tauri webview console and would not invalidate
 * react-query's cache anyway, so in practice the mode would be changed by
 * editing this file three times -- and this is the one file that
 * `scripts/instance.py` marks `--skip-worktree`, where a casual edit is how a
 * change silently misses its own PR. With a storage key, all four states come
 * out of one instance via `localStorage.setItem(...)` + reload, no source edit.
 */
const ACTIVITY_STUB_KEY = "cos.activityLogStub";

function activityLogStubMode(): ActivityLogStubMode {
  const raw = window.localStorage.getItem(ACTIVITY_STUB_KEY);
  return raw === "empty" || raw === "error" ? raw : "populated";
}

/** Test/console helpers. They pick a branch; they produce no data, so the
 * "exactly one function makes activity entries" property is unaffected. */
export function setActivityLogStubMode(mode: ActivityLogStubMode): void {
  window.localStorage.setItem(ACTIVITY_STUB_KEY, mode);
}

export function resetActivityLogStub(): void {
  window.localStorage.removeItem(ACTIVITY_STUB_KEY);
  activityLogStubDelayMs = DEFAULT_ACTIVITY_STUB_DELAY_MS;
}

/** Long enough that the loading skeleton can be caught on a screenshot, short
 * enough not to feel broken. A real `setTimeout`, not fake timers: fake timers
 * plus react-query plus `waitFor` is the flakiest combination available. */
const DEFAULT_ACTIVITY_STUB_DELAY_MS = 600;
let activityLogStubDelayMs: number = DEFAULT_ACTIVITY_STUB_DELAY_MS;

/** Set to 0 in tests. A setter rather than an exported `let`, because an
 * imported binding cannot be assigned from the importing module. */
export function setActivityLogStubDelay(ms: number): void {
  activityLogStubDelayMs = ms;
}

/** UTC ISO-8601 with a trailing `Z`, matching `time_utils.isoformat`: the
 * backend includes sub-second digits only when they are nonzero, so both
 * shapes occur and `lib/activity.ts` must not sort the raw strings. */
function stubStamp(now: number, msAgo: number, micros?: string): string {
  const iso = new Date(now - msAgo).toISOString().replace(/\.\d{3}Z$/, "");
  return micros ? `${iso}.${micros}Z` : `${iso}Z`;
}

const HOUR_MS = 60 * 60 * 1000;

/** The oldest generated entry is exactly this old, so the fixture really does
 * span the 48 hours issue #17 asks for -- twice the window, so the windowing
 * is exercised rather than trivially satisfied. Spacing is derived from it
 * rather than fixed at 2h: a fixed step and a fixed count silently decide the
 * span between them, and 23 entries two hours apart span 44, not 48. */
const STUB_SPAN_MS = 48 * HOUR_MS;
/** 23 generated + the 2 fixed same-second entries below = the 25 the issue names. */
const STUB_GENERATED = 23;

/** 25 entries spanning 48 hours, generated relative to "now". Deliberately
 * includes a >120-character detail (wrapping), a nothing-found line (the card
 * must read naturally when a source had no news), several `task` values, and a
 * same-second pair at differing precision (the string-sort trap). Twelve of the
 * generated entries plus both fixed ones fall inside the 24-hour window, so the
 * limit of 10 always bites.
 *
 * Every line below is INVENTED, and that is a requirement rather than a style
 * choice: this fixture is compiled into the bundle and ships in every built
 * binary, so a real colleague's name, a real address, a real issue key or a
 * real hostname pasted in here to "make the screenshot look right" leaves the
 * machine it was copied from. Keep it synthetic. */
function stubActivityEntries(): ActivityEntry[] {
  const lines: Array<[string, string]> = [
    ["outlook_mail", "found 20 new emails for triage"],
    ["tasks", "opened 4 tasks from the morning mail"],
    ["github", "found no new code reviews"],
    ["jira", "picked up 2 issues moved into In Progress"],
    [
      "outlook_mail",
      "summarised a 31-message thread about the Q4 planning offsite and pulled out the three decisions that still need an owner before Friday's review",
    ],
    ["github", "found 3 pull requests waiting on you"],
    ["jira", "found no new issues assigned to you"],
  ];
  // One `now` for the whole batch, so the same-second pair below really does
  // land in the same second.
  const now = Date.now();
  const entries: ActivityEntry[] = Array.from({ length: STUB_GENERATED }, (_, i) => {
    const [task, detail] = lines[i % lines.length];
    // Evenly spaced from "now" to exactly `STUB_SPAN_MS` ago, inclusive at both
    // ends -- hence `STUB_GENERATED - 1` intervals, not `STUB_GENERATED`.
    const msAgo = Math.round((i * STUB_SPAN_MS) / (STUB_GENERATED - 1));
    return { at: stubStamp(now, msAgo), task, detail };
  });
  // The same-second pair, inside the window and out of order on purpose: the
  // fractional one is the LATER of the two, and a raw string sort disagrees.
  entries.push({
    at: stubStamp(now, 3 * HOUR_MS),
    task: "tasks",
    detail: "closed 1 task",
  });
  entries.push({
    at: stubStamp(now, 3 * HOUR_MS, "512431"),
    task: "outlook_mail",
    detail: "archived 6 newsletters",
  });
  return entries;
}

// --------------------------------------------------------------------------
// End of the activity-log stub's private parts.
// --------------------------------------------------------------------------

type SettingsAction = "onboarding" | "settings_open" | "settings_section" | "theme_changed" | "zoom_changed";

// Only fixed events cross this boundary, never user input or account details.
export async function reportSettingsAction(
  action: SettingsAction, outcome: "ok" | "empty" | "failed" = "ok", section?: string,
) {
  try {
    await api.desktopAction(action, crypto.randomUUID().replaceAll("-", ""), outcome, 0, section);
  } catch {
    // Settings must also work when the local service is unavailable.
  }
}

export const api = {
  manual: () => request<Manual>("/manual"),
  health: () => request<{ status: string; version: string }>("/health"),
  status: () => request<ServiceStatus>("/status"),
  desktopAction: (action: "open_log" | "reveal_log" | SettingsAction, request_id: string,
    outcome: "started" | "launched" | "missing" | "timeout" | "failed" | "ok" | "empty", duration_ms: number, section?: string) =>
    request<void>("/internal/desktop-action", {
      method: "POST", body: JSON.stringify({ action, request_id, outcome, duration_ms, section }),
    }, 3000, false),
  // A dropped response may still have created a file in Downloads.
  exportSupportLogs: () =>
    request<SupportLogExport>("/support/logs/export", { method: "POST" }, 30_000, false),
  // A dropped response may still have created a workbook in Downloads.
  exportUsage: () =>
    request<UsageExport>("/usage/export", { method: "POST" }, 30_000, false),
  sources: () => request<{ sources: SourceState[]; timezone: string; briefing_hour: number }>("/sources"),

  briefing: () => request<Briefing>("/briefing"),

  tasks: (status: string = "open", maxAgeDays?: number) =>
    request<TaskRow[]>(
      `/tasks?status_filter=${status}&limit=200${
        maxAgeDays === undefined ? "" : `&max_age_days=${maxAgeDays}`
      }`,
    ),
  task: (key: string) => request<TaskDetail>(`/tasks/${key}`),
  createTaskNote: (key: string, content: string) =>
    request<NonNullable<TaskDetail["notes"]>[number]>(`/tasks/${key}/notes`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  deleteTaskNote: (key: string, id: number, updatedAt: string) =>
    request<void>(`/tasks/${key}/notes/${id}?updated_at=${encodeURIComponent(updatedAt)}`, {
      method: "DELETE",
    }),
  updateTaskNote: (key: string, update: TaskNoteUpdate) =>
    request<NonNullable<TaskDetail["notes"]>[number]>(`/tasks/${key}/notes`, {
      method: "PUT",
      body: JSON.stringify(update),
    }),
  setTaskStatus: (key: string, status: string) =>
    request<{ task: TaskRow }>(`/tasks/${key}/status`, {
      method: "POST",
      body: JSON.stringify({ status }),
    }),
  editTask: (key: string, field: string, value: unknown) =>
    request<{ task: TaskRow }>(`/tasks/${key}/edit`, {
      method: "POST",
      body: JSON.stringify({ field, value }),
    }),

  calendarEvents: (days = 14) => request<CalendarEvent[]>(`/calendar/events?days=${days}`),
  proposeCancel: (eventId: string, comment = "") =>
    request<{ proposal_id: string; status: string }>(
      `/calendar/events/${eventId}/propose-cancel`,
      { method: "POST", body: JSON.stringify({ comment }) },
    ),

  proposals: (includeDecided = false) =>
    request<Proposal[]>(`/approvals?include_decided=${includeDecided}`),
  proposal: (id: string) => request<Proposal>(`/approvals/${id}`),
  approve: (id: string, edits?: Record<string, unknown>) =>
    request<Proposal>(`/approvals/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ edits: edits ?? null }),
    }),
  reject: (id: string) => request<Proposal>(`/approvals/${id}/reject`, { method: "POST" }),
  apply: (id: string) => request<Proposal>(`/approvals/${id}/apply`, { method: "POST" }),

  // `focusTaskKey` is the task starred as current in the right pane's task
  // list. Always posted, as `""` when there is none: an absent field and an
  // empty one mean the same thing to the server, and sending the field
  // unconditionally keeps the request one shape rather than two.
  chat: (message: string, threadId?: string, opts?: { focusTaskKey?: string | null }) =>
    request<ChatReply>("/chat", {
      method: "POST",
      body: JSON.stringify({
        message,
        thread_id: threadId ?? "",
        focus_task_key: opts?.focusTaskKey ?? "",
      }),
    }, undefined, false),

  chatSessions: () => request<ChatSession[]>("/chat/sessions"),
  chatRetention: () => request<ChatRetention>("/chat/retention"),
  setChatRetention: (enabled: boolean) =>
    request<ChatRetention>("/chat/retention", {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  chatSession: (threadId: string) =>
    request<ChatSessionDetail>(`/chat/sessions/${threadId}`),
  // New conversations are unbound. `taskKey` remains for reopening legacy
  // task-scoped history during migration.
  createChatSession: (title = "", opts?: { taskKey?: string | null }) =>
    request<ChatSession>("/chat/sessions", {
      method: "POST",
      body: JSON.stringify(
        opts?.taskKey ? { title, task_key: opts.taskKey } : { title },
      ),
    }),
  renameChatSession: (threadId: string, title: string) =>
    request<ChatSession>(`/chat/sessions/${threadId}/rename`, {
      method: "POST",
      body: JSON.stringify({ title }),
    }),
  // POST, not DELETE: `allow_methods` in api/app.py is GET, POST and PUT, so
  // the verb is carried in the path instead.
  deleteChatSession: (threadId: string) =>
    request<{ deleted: boolean }>(`/chat/sessions/${threadId}/delete`, {
      method: "POST",
    }),

  triggerSync: (hours = 0) =>
    request<{ started: boolean; detail: string }>(`/sync?hours=${hours}`, { method: "POST" }),

  models: () => request<ModelStatus>("/models"),

  // `model` is the registry name the picker drew -- `amdoai.gpt-6-sol`, not
  // `gpt-6-sol` -- because the same model can be served by more than one
  // provider registration and only some of them are callable from here.
  //
  // The reply is the whole refreshed ModelStatus rather than the one row that
  // changed: the backend confirms the model against Lemonade's catalogue as
  // part of this call, so a client-side guess at the new state would be
  // vouching for something nothing has actually checked.
  assignModel: (tag: string, model: string) =>
    request<ModelStatus>(`/models/${tag}`, {
      method: "PUT",
      body: JSON.stringify({ model }),
    }),
  // Drops the stored choice and hands the tag back to the build's default.
  // Needs no Lemonade, so it is the way out of an assignment that broke after
  // it was stored; the reply is the whole status, same as `assignModel`.
  resetModel: (tag: string) =>
    request<ModelStatus>(`/models/${tag}`, { method: "DELETE" }),
  // Activating a profile is one server-side operation. The service applies
  // the saved choices before answering, so scheduled work and the desktop
  // always see the same assignment table.
  selectRoutingProfile: (profile: string) =>
    request<ModelStatus>("/models/profile", {
      method: "PUT",
      body: JSON.stringify({ profile }),
    }),
  // Older desktop builds kept these choices in browser storage. The endpoint
  // owns the one-time marker and leaves the browser copy in place until it
  // has accepted the complete set.
  importRoutingProfiles: (preferences: {
    selected: string;
    overrides: Record<string, Record<string, string>>;
  }) => request<ModelStatus>("/models/profile/import", {
    method: "POST",
    body: JSON.stringify(preferences),
  }),
  usage: (days = 7) => request<UsageReport>(`/usage?days=${days}`, undefined, USAGE_TIMEOUT_MS),
  // Sync runs and chat turns in one list, newest first, each with its stage
  // breakdown. One endpoint rather than two because "what has this been doing"
  // does not split along that line.
  activity: (limit = 50) => request<Activity[]>(`/activity?limit=${limit}`),

  /**
   * TEMPORARY STUB -- `GET /logs` does not exist yet (issue #17); it is being
   * built separately as a sibling of `/usage` at the app backend level.
   *
   * Everything downstream of this function -- the hook, the windowing, the
   * formatting, the card -- treats what it returns as real. When `/logs`
   * lands, REPLACING THE BODY OF THIS FUNCTION WITH
   *
   *     return request<ActivityEntry[]>("/logs?limit=50", undefined, ACTIVITY_TIMEOUT_MS);
   *
   * IS THE ONLY CHANGE REQUIRED. Delete the mode plumbing and the fixture
   * above at the same time.
   *
   * This is also the ONLY place in the codebase where a hand-made activity
   * entry exists.
   */
  activityLog: async (): Promise<ActivityEntry[]> => {
    await new Promise((resolve) => window.setTimeout(resolve, activityLogStubDelayMs));
    const mode = activityLogStubMode();
    if (mode === "error") {
      // A real `ApiError`, so `ErrorBanner` renders it through the same
      // `error instanceof Error` path every other failure takes.
      throw new ApiError(503, "The activity log is unavailable right now.");
    }
    return mode === "empty" ? [] : stubActivityEntries();
  },

  voiceConfig: () => request<VoiceConfig>("/voice/config"),
  // Separate from `models()` on purpose. That endpoint's `available` list is
  // filtered to models labelled `chat`, and a transcription model has none --
  // which is the same property that keeps the ASR model out of `Tag`. So an
  // ASR model can never appear there, and a settings page reading it would
  // report every install as missing.
  voiceAsrModels: () => request<VoiceAsrModels>("/voice/asr-models"),
  // Starts a *server-owned* download and answers at once. It takes no model
  // name: the server pulls whatever is configured, so nothing reachable on
  // this port can be used to fetch an arbitrary checkpoint onto the disk.
  startAsrDownload: () =>
    request<VoiceAsrDownload>("/voice/asr-models/download", { method: "POST" }),
  // Progress for that job. A 404 means no job rather than a job at zero,
  // which is the difference between "finished or never started" and "keep
  // polling".
  asrDownloadProgress: () => request<VoiceAsrDownload>("/voice/asr-models/download"),
  // A partial object; the whole updated one comes back, so the settings view
  // renders the server's answer rather than merging the reply into what it
  // already had.
  setVoiceConfig: (patch: VoiceConfigPatch) =>
    request<VoiceConfig>("/voice/config", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  // 16 kHz mono WAV, which is the only format the transcription endpoint
  // takes. `file` is the field name the server pins by test -- a different
  // one answers `400 Missing 'file' field`. `request` deletes the JSON
  // Content-Type for a FormData body so the browser sets its own boundary.
  transcribe: (audio: Blob, filename = "dictation.wav") => {
    const form = new FormData();
    form.append("file", audio, filename);
    return request<VoiceTranscript>("/voice/transcribe", {
      method: "POST",
      body: form,
    });
  },

  scopes: (source?: ScopeSource) =>
    request<ScopeRow[]>(`/scopes${source ? `?source=${source}` : ""}`),
  addScope: (source: ScopeSource, kind: ScopeKind, value: string, label = "", weight = 1.0) =>
    request<ScopeRow>("/scopes", {
      method: "POST",
      body: JSON.stringify({ source, kind, value, label, weight }),
    }),
  removeScope: (source: ScopeSource, kind: ScopeKind, value: string) =>
    request<{ removed: boolean }>("/scopes/remove", {
      method: "POST",
      body: JSON.stringify({ source, kind, value }),
    }),
  toggleScope: (source: ScopeSource, kind: ScopeKind, value: string, enabled: boolean) =>
    request<{ enabled: boolean }>("/scopes/toggle", {
      method: "POST",
      body: JSON.stringify({ source, kind, value, enabled }),
    }),
};

export { BASE_URL };
