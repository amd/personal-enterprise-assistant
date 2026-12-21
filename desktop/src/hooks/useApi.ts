// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, request } from "../lib/api";
import { authApi } from "../lib/authApi";
import type { ChatSession, ScopeKind, ScopeSource, SyncProgress, TaskDetail, TaskNoteUpdate, VoiceConfigPatch } from "../lib/types";

// Query keys as a flat namespace, so useSSE's invalidation list and each
// hook's own key can never drift apart by a typo in a string literal.
export const keys = {
  briefing: ["briefing"] as const,
  tasks: (status: string, maxAgeDays?: number) =>
    maxAgeDays === undefined ? ["tasks", status] as const : ["tasks", status, maxAgeDays] as const,
  task: (key: string) => ["task", key] as const,
  proposals: ["proposals"] as const,
  calendar: ["calendar"] as const,
  status: ["status"] as const,
  authStatus: ["auth-status"] as const,
  // Its own key, deliberately never `authStatus`. The two answer overlapping
  // questions at opposite costs, and sharing a key would put this one's
  // 60-second cadence onto a route that must not be polled at all.
  graphHealth: ["graph-health"] as const,
  // Same reasoning, its own key: the gateway credential answers a different
  // question than any connector's sign-in state, so it is not folded into
  // `authStatus` even though `GET /auth/status` never carries it either.
  gatewayHealth: ["gateway-health"] as const,
  models: ["models"] as const,
  usage: (days: number) => ["usage", days] as const,
  activity: (limit: number) => ["activity", limit] as const,
  syncProgress: ["sync-progress"] as const,
  voiceConfig: ["voice-config"] as const,
  voiceAsrModels: ["voice-asr-models"] as const,
  asrDownload: ["voice-asr-download"] as const,
  chatSessions: ["chat-sessions"] as const,
  chatRetention: ["chat-retention"] as const,
  chatSession: (threadId: string) => ["chat-session", threadId] as const,
  activityLog: ["activity-log"] as const,
};

/**
 * Which accounts are connected.
 *
 * No `refetchInterval`: the route makes a live network call for five of six
 * connectors, serially, so polling it would keep a sweep permanently in
 * flight. It is refetched explicitly after a successful sign-in instead --
 * `useQueryClient().invalidateQueries({ queryKey: keys.authStatus })`.
 *
 * `staleTime` matches the backend's own short cache, so a remount inside that
 * window does not pay for a round trip the server would have answered from
 * memory anyway.
 */
export function useAuthStatus(enabled = true) {
  return useQuery({
    queryKey: keys.authStatus,
    queryFn: authApi.status,
    enabled,
    retry: false,
    staleTime: 30_000,
  });
}

/**
 * Whether the Microsoft session still works.
 *
 * Polls, where `useAuthStatus` above deliberately does not, and the contrast
 * is the whole point: that route checks five of six connectors over the
 * network serially and rotates the Graph refresh token on the way past, so a
 * poll of it would keep a sweep permanently in flight. This one asks a single
 * question behind a server-side cache, which is what makes a revoked session
 * noticeable at all -- nothing else in the app observes auth failure, because
 * a dead credential produces an `AuthStatus` rather than an HTTP error.
 *
 * 60s matches the cadence every other polling hook here uses.
 *
 * `retry` is left ON, unlike `useAuthStatus`. The dominant first-read failure
 * is "the backend has not finished starting", which is both normal for the
 * first second of a Tauri launch and cheaply retryable; `retry: false` would
 * push the first real reading out to the next interval.
 */
export function useGraphHealth(enabled = true) {
  return useQuery({
    enabled,
    queryKey: keys.graphHealth,
    queryFn: authApi.graphHealth,
    refetchInterval: 60_000,
  });
}

/**
 * Whether the gateway credential is in a state cloud calls can use.
 *
 * Polled on the same 60s cadence as `useGraphHealth`, and cheap for the same
 * kind of reason: the backend route is a credential-store read plus, at most,
 * a short-timeout probe of Lemonade's own health endpoint -- never a call to
 * the gateway itself (`routes/auth.py: _gateway_health`). This is the trigger
 * `useAutoConnectPrompt` reads to decide whether the wizard needs to open on
 * the gateway screen before anything else.
 */
export function useGatewayHealth(enabled = true) {
  return useQuery({
    enabled,
    queryKey: keys.gatewayHealth,
    queryFn: authApi.gatewayHealth,
    refetchInterval: 60_000,
  });
}

export function useBriefing() {
  return useQuery({ queryKey: keys.briefing, queryFn: api.briefing, retry: false });
}

export function useTasks(status: string = "open", maxAgeDays?: number) {
  return useQuery({
    queryKey: keys.tasks(status, maxAgeDays),
    queryFn: () => maxAgeDays === undefined ? api.tasks(status) : api.tasks(status, maxAgeDays),
  });
}

export function useTaskDetail(key: string | null) {
  return useQuery({
    queryKey: keys.task(key ?? ""),
    queryFn: () => api.task(key as string),
    enabled: key !== null,
  });
}

type NoteChange =
  | { action: "create"; content: string }
  | { action: "edit"; update: TaskNoteUpdate }
  | { action: "delete"; id: number; updated_at: string };

export function useTaskNoteChange(key: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (change: NoteChange) => {
      switch (change.action) {
        case "create": return api.createTaskNote(key, change.content);
        case "edit": return api.updateTaskNote(key, change.update);
        case "delete": return api.deleteTaskNote(key, change.id, change.updated_at);
      }
    },
    retry: false,
    // A project or personal change can appear on several tasks.
    onSuccess: () => client.invalidateQueries({ queryKey: ["task"] }),
  });
}

export function useSetTaskStatus() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ key, status }: { key: string; status: string }) =>
      api.setTaskStatus(key, status),
    onSuccess: (result, { key }) => {
      client.setQueryData<TaskDetail>(keys.task(key), (current) =>
        current === undefined ? current : { ...current, task: { ...current.task, ...result.task } },
      );
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: keys.task(key) });
      void client.invalidateQueries({ queryKey: keys.briefing });
    },
  });
}

export function useProposals(includeDecided = false) {
  return useQuery({
    queryKey: [...keys.proposals, includeDecided],
    queryFn: () => api.proposals(includeDecided),
  });
}

export function useProposal(id: string) {
  return useQuery({
    queryKey: [...keys.proposals, id],
    queryFn: () => api.proposal(id),
  });
}

export function useProposalDecision() {
  const client = useQueryClient();
  const decision = useMutation({
    mutationFn: async ({ id, approve }: { id: string; approve: boolean }) => {
      if (!approve) return api.reject(id);
      await api.approve(id);
      return api.apply(id);
    },
    retry: false,
    onSuccess: (proposal) => {
      client.setQueryData([...keys.proposals, proposal.proposal_id], proposal);
      if (proposal.status === "applied") void client.invalidateQueries({ queryKey: keys.calendar });
    },
    // Even a failed apply can change a pending proposal to a decided one.
    onSettled: () => void client.invalidateQueries({ queryKey: keys.proposals }),
  });
  return {
    error: decision.error,
    actions: (id: string) => ({
      onApprove: () => decision.mutate({ id, approve: true }),
      onReject: () => decision.mutate({ id, approve: false }),
      pending: decision.isPending,
    }),
  };
}

export function useCalendarEvents(days = 14) {
  return useQuery({ queryKey: [...keys.calendar, days], queryFn: () => api.calendarEvents(days) });
}

export function useProposeCancel() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, comment }: { eventId: string; comment?: string }) =>
      api.proposeCancel(eventId, comment),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.proposals }),
  });
}

/** How often `/status` is re-asked. Named rather than inlined because the
 * Resync button's optimistic-flag ceiling has to exceed it -- a ceiling
 * shorter than the poll expires while the cache can still hold a pre-click
 * answer, re-enabling the button in the middle of a run. See `CEILING_MS` in
 * `components/ResyncButton.tsx`, where that inequality is asserted. */
export const STATUS_REFETCH_MS = 60_000;

export function useServiceStatus() {
  return useQuery({
    queryKey: keys.status,
    queryFn: api.status,
    refetchInterval: STATUS_REFETCH_MS,
  });
}

export function useSources() {
  return useQuery({ queryKey: ["sources"], queryFn: api.sources, refetchInterval: 60_000 });
}

export function useModels() {
  return useQuery({
    queryKey: keys.models, queryFn: api.models, refetchInterval: 60_000,
    // Older settings can still include the retired transcript cleanup job.
    select: (status) => ({
      ...status, assignments: status.assignments.filter((row) => row.tag !== "dictate"),
    }),
  });
}

/** Move a task type onto another model.
 *
 * The response is the refreshed status, written straight into the cache
 * rather than invalidated: the endpoint installs the routing policy and reads
 * it back before answering, so its body is the only report of what the router
 * now holds. A refetch would ask again and could race the 60s poll into
 * showing the pre-change table for a moment.
 */
/**
 * **The error path is not optional here.** This hook had `onSuccess` and
 * nothing else, so a refused assignment -- the endpoint answers 422 for a
 * model that cannot serve the tag, and 502 when it could not be asked -- left
 * no trace anywhere a user could see. The Settings save flow preserves the
 * reason beside the staged job; `onError` keeps it in the console for a bug
 * report too.
 */
export function useAssignModel() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ tag, model }: { tag: string; model: string }) =>
      api.assignModel(tag, model),
    onSuccess: (status) => client.setQueryData(keys.models, status),
    onError: (error, { tag, model }) =>
      console.error("assignment refused", tag, model, error),
  });
}

/** Hand a tag back to the build's default model, forgetting the stored choice.
 *
 * Same shape as `useAssignModel`: the reply is the whole status, written
 * straight into the cache, and a failure is logged for the same reason. */
export function useResetModel() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (tag: string) => api.resetModel(tag),
    onSuccess: (status) => client.setQueryData(keys.models, status),
    onError: (error, tag) => console.error("reset refused", tag, error),
  });
}

/** Activate one persisted routing profile without replaying seven browser-side writes. */
export function useSelectRoutingProfile() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (profile: string) => api.selectRoutingProfile(profile),
    onSuccess: (status) => client.setQueryData(keys.models, status),
    onError: (error, profile) => console.error("routing profile refused", profile, error),
  });
}

/**
 * Move legacy browser-only routing choices into the backend once.
 *
 * The backend records whether it has already imported them. Keeping that
 * marker server-side means an old browser value cannot overwrite a selection
 * a person makes after upgrading or on another desktop surface.
 */
export function useImportRoutingProfiles() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (preferences: { selected: string; overrides: Record<string, Record<string, string>> }) =>
      api.importRoutingProfiles(preferences),
    onSuccess: (status) => client.setQueryData(keys.models, status),
    onError: (error) => console.error("routing profile import refused", error),
  });
}

/** Token spend over the last `days` local days.
 *
 * Polled rather than invalidated on sync, because the expensive events are
 * chat turns rather than runs -- they arrive between syncs and would otherwise
 * not appear until the next one. The window is whole local days, so the report
 * changes at local midnight as well as when something spends. */
export function useUsage(days = 7) {
  return useQuery({
    queryKey: keys.usage(days),
    queryFn: () => api.usage(days),
    refetchInterval: 60_000,
  });
}

/** The running sync's latest snapshot. Polled only while a sync runs: the event
 * stream does not replay, and a long step can go quiet between events. Here
 * rather than in `api.ts`, which this repo's instance tooling holds out of commits. */
export function useSyncProgress(running: boolean) {
  return useQuery({
    queryKey: keys.syncProgress,
    queryFn: () => request<SyncProgress | null>("/sync/progress"),
    enabled: running,
    refetchInterval: running ? 2_000 : false,
    retry: false,
  });
}

/** Recent sync runs and chat turns, each with its stage breakdown.
 *
 * Only fetched while the panel is open -- `enabled` -- because this is a
 * diagnostic view rather than a persistent one, and it carries every stage of
 * every recent activity. Polled while open, for the same reason `useUsage` is:
 * a chat turn can land between syncs. */
export function useActivity(enabled: boolean, limit = 50, poll = true) {
  return useQuery({
    queryKey: keys.activity(limit),
    queryFn: () => api.activity(limit),
    enabled,
    // Like `useBriefing`, `useAuthStatus` and the rest: a server error is not
    // a transient one worth hiding behind three silent retries. Without this,
    // a 500 took react-query's default three attempts before the view showed
    // anything at all, which is most of why the failure read as "nothing is
    // happening" rather than as an error.
    retry: false,
    refetchInterval: poll ? 30_000 : false,
  });
}

/** Kick off a run. The response says nothing useful about whether one actually
 * started -- `POST /sync` answers before the background task's single-flight
 * check runs -- so the button's live state comes from SSE, not from here. */
export function useTriggerSync() {
  return useMutation({ mutationFn: (hours: number) => api.triggerSync(hours) });
}

// -- Voice dictation -------------------------------------------------------

export function useVoiceConfig() {
  return useQuery({ queryKey: keys.voiceConfig, queryFn: api.voiceConfig });
}

/** Which transcription models Lemonade holds.
 *
 * Kept out of `useModels` deliberately: `ModelStatus.available` is filtered
 * to models labelled `chat`, and an ASR model has no chat surface, so it can
 * never appear there. This is the only endpoint that can say whether the
 * configured model is installed -- which spec §7 requires the settings
 * section to show as a state rather than as a 409 at first use.
 *
 * Not retried. The failure case is "Lemonade is not running", which a retry
 * does not change and which the section renders as its own line.
 */
export function useVoiceAsrModels() {
  return useQuery({
    queryKey: keys.voiceAsrModels,
    queryFn: api.voiceAsrModels,
    retry: false,
  });
}

/** Begin installing the configured speech model.
 *
 * The reply is the job's first snapshot, not a finished download. Lemonade
 * owns the job from here -- it outlives this request, this window and a
 * restart of the app -- so progress is read back by `useAsrDownload` rather
 * than awaited on this promise.
 */
export function useStartAsrDownload() {
  return useMutation({ mutationFn: api.startAsrDownload });
}

/** How far that download has got, while it is running.
 *
 * Polled at 1s: the figures come from the server's own job, so a poll reads
 * real bytes rather than animating a guess, and a second is fast enough to
 * look live without asking a local service 20 times a second.
 *
 * A 404 is the server saying it holds no job for this model. That is not an
 * error worth retrying -- it means finished-and-forgotten, or never started.
 */
export function useAsrDownload(enabled: boolean) {
  return useQuery({
    queryKey: keys.asrDownload,
    queryFn: api.asrDownloadProgress,
    enabled,
    retry: false,
    refetchInterval: 1_000,
    gcTime: 0,
  });
}

/** What the app actually did, for the sync button's hover card.
 *
 * `retry: false`, `staleTime: 0` and `gcTime: 0` are all three deliberate
 * departures from the global client (`main.tsx:15` sets `retry: 1,
 * staleTime: 30_000`), and all three of those defaults are wrong here.
 *
 * A retry puts the error state roughly 2.2s after the pointer arrives --
 * the request, a backoff, then the retry -- by which time the pointer has
 * usually left and unmounted the card, so the user sees nothing at all.
 *
 * A 30-second stale window means the second hover renders cached rows with
 * no loading state: both a wrong answer, since the card's whole claim is
 * "what the app just did", and a skeleton that cannot be reproduced for
 * evidence.
 *
 * No `refetchInterval`: the card is hover-transient, and polling a surface
 * nobody is looking at is spend for nothing. `useAsrDownload` above is the
 * precedent for the same trio.
 */
export function useActivityLog() {
  return useQuery({
    queryKey: keys.activityLog,
    queryFn: api.activityLog,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
}

/** Change part of the dictation configuration.
 *
 * The reply is the whole updated object, written straight into the cache
 * rather than invalidated -- the same reasoning as `useAssignModel`. The
 * server merges the patch and may normalise what it was sent, so its answer
 * is the only description of what is now stored; inferring it client-side
 * would have the page claim a value the server never agreed to.
 *
 * The ASR model list is invalidated too: `present` is computed against the
 * configured model, so changing that model changes the answer.
 */
export function useSetVoiceConfig() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (patch: VoiceConfigPatch) => api.setVoiceConfig(patch),
    onSuccess: (config) => {
      client.setQueryData(keys.voiceConfig, config);
      void client.invalidateQueries({ queryKey: keys.voiceAsrModels });
    },
  });
}

// -- Chat sessions ---------------------------------------------------------

export function useChatSessions() {
  return useQuery({ queryKey: keys.chatSessions, queryFn: api.chatSessions });
}

export function useChatRetention() {
  return useQuery({ queryKey: keys.chatRetention, queryFn: api.chatRetention });
}

export function useSetChatRetention() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (enabled: boolean) => api.setChatRetention(enabled),
    onSuccess: async (retention) => {
      client.setQueryData(keys.chatRetention, retention);
      if (!retention.enabled) return;
      const cached = client.getQueryData<ChatSession[]>(keys.chatSessions) ?? [];
      try {
        // Retention purges by creation time, while the sidebar lists by most
        // recent activity. Only the server's refreshed list can say which
        // cached transcripts were actually deleted.
        const sessions = await api.chatSessions();
        client.setQueryData(keys.chatSessions, sessions);
        const retained = new Set(sessions.map((session) => session.thread_id));
        for (const session of cached) {
          if (!retained.has(session.thread_id)) {
            client.removeQueries({ queryKey: keys.chatSession(session.thread_id), exact: true });
          }
        }
      } catch {
        // The acknowledgement is durable even if the follow-up read failed.
        // Mark the list stale so its next observer refetches authoritative IDs.
        void client.invalidateQueries({ queryKey: keys.chatSessions });
      }
    },
  });
}

/** A conversation's saved turns.
 *
 * `staleTime: Infinity` because the transcript is only ever extended by this
 * window: a reply arrives through `POST /chat` and is appended locally, so a
 * refetch on focus would re-render the same messages and, worse, would drop
 * the routing warning and approval cards that the live reply carries and a
 * replayed turn cannot. Switching chats still fetches -- that is a new key. */
export function useChatSession(threadId: string | null) {
  return useQuery({
    queryKey: keys.chatSession(threadId ?? ""),
    queryFn: () => api.chatSession(threadId as string),
    enabled: threadId !== null,
    staleTime: Infinity,
  });
}

export function useCreateChatSession() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (title?: string) => api.createChatSession(title),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.chatSessions }),
  });
}

export function useRenameChatSession() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ threadId, title }: { threadId: string; title: string }) =>
      api.renameChatSession(threadId, title),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.chatSessions }),
  });
}

export function useDeleteChatSession() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (threadId: string) => api.deleteChatSession(threadId),
    onSuccess: (_result, threadId) => {
      void client.invalidateQueries({ queryKey: keys.chatSessions });
      // The transcript is gone server-side; leaving it cached would replay a
      // deleted conversation if the same id were ever selected again.
      client.removeQueries({ queryKey: keys.chatSession(threadId) });
    },
  });
}

const scopesKey = (source?: ScopeSource) => ["scopes", source ?? "all"] as const;

export function useScopes(source?: ScopeSource) {
  return useQuery({ queryKey: scopesKey(source), queryFn: () => api.scopes(source) });
}

export function useAddScope() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      source,
      kind,
      value,
      label,
      weight,
    }: {
      source: ScopeSource;
      kind: ScopeKind;
      value: string;
      label?: string;
      weight?: number;
    }) => api.addScope(source, kind, value, label, weight),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["scopes"] }),
  });
}

export function useRemoveScope() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ source, kind, value }: { source: ScopeSource; kind: ScopeKind; value: string }) =>
      api.removeScope(source, kind, value),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["scopes"] }),
  });
}

export function useToggleScope() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      source,
      kind,
      value,
      enabled,
    }: {
      source: ScopeSource;
      kind: ScopeKind;
      value: string;
      enabled: boolean;
    }) => api.toggleScope(source, kind, value, enabled),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["scopes"] }),
  });
}
