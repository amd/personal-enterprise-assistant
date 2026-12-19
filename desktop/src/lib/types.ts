// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The API contract, as named types.
//
// These are ALIASES over `schema.d.ts`, which is generated from the repo-root
// `openapi.json`, which is generated from the Pydantic models in
// `api/schemas.py`. The backend is the single source of truth and there is now
// a mechanical path from it to here, so a field renamed in Python breaks this
// build immediately and points at the field -- rather than type-checking
// cleanly and failing at runtime, which is what the previous hand-maintained
// version of this file could not prevent.
//
// To change the contract:
//     cos internal openapi > openapi.json     # in the repo root
//     npm run gen                             # in desktop/
// and commit both generated files alongside the Python change, so the whole
// contract move is one reviewable diff.
//
// Aliases rather than importing `components["schemas"]["TaskRow"]` at every
// call site: the names below are what `api.ts` and every component already
// import, so regenerating changed the definitions without touching a single
// consumer.

import type { components, paths } from "./schema";

type S = components["schemas"];

// Tasks and briefings
export type TaskContext = S["TaskContext"];
export type ChainMember = S["ChainMember"];
export type TaskRow = S["TaskRow"];
export type ProjectRow = S["ProjectRow"];
export type ProjectsResponse = S["ProjectsResponse"];
export type ProjectDeleteResponse = S["ProjectDeleteResponse"];
export type Evidence = S["Evidence"];
export type TaskReview = S["TaskReview"];
export type TaskNoteUpdate = S["TaskNoteUpdate"];
export type TaskDetail = S["TaskDetail"];
export type Briefing = S["Briefing"];

// Calendar and approvals
export type ProposalPreview = S["ProposalPreview"];
export type Proposal = S["Proposal"];
/** Derived rather than aliased: a bare `Literal[...]` is inlined as an enum on
 * the field it annotates, so there is no `ProposalStatus` component to point
 * at. Reading it off the field keeps it generated either way. */
export type ProposalStatus = Proposal["status"];
export type CalendarEvent = S["CalendarEvent"];

// Chat
export type ChatProposal = S["ChatProposal"];
export type ChatReply = S["ChatReply"];
export type ChatSession = S["ChatSession"];
export type ChatTurn = S["ChatTurn"];
export type ChatSessionDetail = S["ChatSessionDetail"];
export type ChatRetention = S["ChatRetention"];

// Scopes, models, system
export type ScopeRow = S["ScopeRow"];
export type RouteUse = S["RouteUse"];
export type ModelAssignment = S["ModelAssignment"];
export type AvailableModel = S["AvailableModel"];
export type ModelStatus = S["ModelStatus"];
export type SourceState = S["SourceState"];
export type ServiceStatus = S["ServiceStatus"];
export type SupportLogExport = S["SupportLogExport"];

// Connector sign-in.
//
// `ConnectorAuth` is not `SourceState`, which is next to it above and means
// *fetch* health -- when a source last ran and whether it failed. This one is
// about credentials. Keeping both names explicit is why the backend model is
// `ConnectorAuth` rather than the `AuthStatus` its dataclass is called.
export type ConnectorAuth = S["ConnectorAuth"];
/** Which stored credential a source signs in with. Three sources share
 * "graph", which is why the wizard has one screen per credential rather than
 * one per source. Read off the field because a bare `Literal` is inlined. */
export type CredentialKind = ConnectorAuth["credential"];
export type AuthState = ConnectorAuth["state"];
export type GraphStart = S["GraphStart"];
export type GraphFinish = S["GraphFinish"];
// One field, and it is the same `AuthState` above rather than a parallel
// union -- `GET /auth/graph/health` answers the Microsoft half of the same
// question `/auth/status` answers for every source, just cheaply enough to
// poll.
export type GraphHealth = S["GraphHealth"];
// The gateway credential's own health, not `AuthState` -- there is no source
// that signs in with it (no row in `ConnectorAuth` names "gateway"), so its
// states describe the key's own reachability rather than a connector's.
export type GatewayHealth = S["GatewayHealth"];
// One row per onboarded provider ("amdoai", "amdonprem"). `source` is the
// three-state precedence (`env` > `stored` > `none`), and `stored` means the
// key named by `key_name` covers this provider -- possibly a key its sibling
// also uses. A status line now, not a block: the paste box belongs to the
// key, which is `GatewayKey` below.
export type GatewayProvider = S["GatewayProvider"];
// One credential the user pastes, with every provider it serves. The unit
// `GatewayStep.tsx` renders a paste box for -- one box per key, not per
// provider, since `amdoai` and `amdonprem` share one AMD subscription key.
export type GatewayKey = S["GatewayKey"];
export type CredentialStored = S["CredentialStored"];

// Token usage
export type UsageTotals = S["UsageTotals"];
export type UsageByTag = S["UsageByTag"];
export type UsageDay = S["UsageDay"];
export type UsageRun = S["UsageRun"];
export type UsageReport = S["UsageReport"];
export type UsageExport = S["UsageExport"];

// Stage timing. `Activity` is a sync run or a single chat turn; `kind` says
// which, and for chat `id` identifies the turn while `thread_id` identifies
// the conversation it belongs to.
export type StageRow = S["StageRow"];
export type Activity = S["Activity"];
export type SyncProgress = S["SyncProgress"];
export type SyncLogLine = S["SyncLogLine"];
export type RunDetail = S["RunDetail"];

// Activity log -- the hover card on the sync button. Distinct from `Activity`
// above, which is a sync run or chat turn with its stage breakdown: this is one
// line of prose about something the app did, and `GET /logs` is still a stub
// (issue #17). If `/activity` turns out to subsume `/logs`, this type and its
// endpoint go away together -- see the follow-up issue.
//
// NOT generated -- the one exception in this file. `GET /logs` has no Pydantic
// model yet (issue #17), so it is absent from `openapi.json` and `npm run gen`
// cannot produce an alias for it. When the endpoint lands, replace this with
//     export type ActivityEntry = S["ActivityEntry"];
// and delete this comment; the follow-up issue carries that as a criterion.
export interface ActivityEntry {
  /** UTC ISO-8601 with a trailing Z, per the repo convention. Never rendered raw. */
  at: string;
  /** Source/task identifier, e.g. "outlook_mail". Carried through; not what the line reads as. */
  task: string;
  /** The human sentence, e.g. "found 20 new emails for triage". */
  detail: string;
}

// Voice dictation
export type VoiceAsrDownload = S["VoiceAsrDownload"];
export type VoiceAsrModels = S["VoiceAsrModels"];
export type VoiceConfig = S["VoiceConfig"];
export type VoiceConfigPatch = S["VoiceConfigPatch"];
export type VoiceTranscript = S["VoiceTranscript"];

/** A task as the briefing lists it. The briefing returns full rows, so this is
 * the same shape -- kept as a distinct name because the views read differently
 * and one of them may narrow later. */
export type BriefingTask = TaskRow;

// -- Hand-written, and staying that way -----------------------------------

/** One bubble as this window renders it.
 *
 * Wider than the wire's `ChatTurn`, which is what a *replayed* turn can
 * honestly carry: `routedCorrectly` and the inline proposals are facts about a
 * request that just happened, and nothing records them per message. A reopened
 * chat therefore fills in the first three fields and leaves the rest undefined,
 * rather than defaulting them to values that would claim the reply was
 * correctly routed without anything having checked. */
export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  toolsUsed?: string[];
  /** Recorded tool outcome, independent of whether a web tool was attempted. */
  webSearchStatus?: "completed" | "unavailable" | null;
  proposals?: ChatProposal[];
  routedCorrectly?: boolean;
  /** When this was said, UTC ISO-8601 with a trailing `Z`.
   *
   * `null` rather than absent is the normal case for a replayed turn written
   * before the app stamped messages at all, and it means "the time was never
   * recorded" -- not "today", and not the time of whatever happened nearby.
   * The stream shows no time for it. */
  at?: string | null;
}

/** The kinds each connector actually reads. Deliberately NARROWER than the
 * wire type, which is a plain string because the backend validates the pair
 * at runtime against `scopes.py: SOURCE_KINDS` and returns a 422. Generating
 * these would widen them to `string` and let the Settings view offer a
 * combination the server will reject. */
export type ScopeSource = "github" | "hackernews" | "jira" | "files" | "shared";
export type ScopeKind = "repo" | "login" | "topic" | "project" | "folder" | "collection";

export type Manual = paths["/manual"]["get"]["responses"][200]["content"]["application/json"];
