// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import { TaskNav } from "./components/TaskNav";
import { RightDock, type SidePanel } from "./components/RightDock";
import { ActivityView } from "./components/views/ActivityView";
import { ChatView } from "./components/views/ChatView";
import { SettingsView, SETTINGS_SUBTITLE } from "./components/views/SettingsView";
import { ManualView, useManual } from "./components/views/ManualView";
import { Modal } from "./components/ui/Modal";
import { useConnections, microsoftPromptConnection, canReadLegacyHealth } from "./lib/connections";
import { ConnectWizard } from "./components/onboarding/ConnectWizard";
import { AutoOpenedContext } from "./components/onboarding/autoOpened";
import { TitleBar } from "./components/chrome/TitleBar";
import { SearchQueryContext } from "./components/ui/Highlight";
import { useAutoConnectPrompt } from "./hooks/useAutoConnectPrompt";
import {
  useChatSessions,
  useGatewayHealth,
  useGraphHealth,
  useProposals,
  useServiceStatus,
  useTaskDetail,
  useTasks,
} from "./hooks/useApi";
import { useChatsPaneCollapsed } from "./hooks/useChatsPaneCollapsed";
import { useCurrentTask } from "./hooks/useCurrentTask";
import { useProfileApplying } from "./hooks/useProfileApply";
import { useDemoMode } from "./hooks/useDemoMode";
import { useWideNav } from "./hooks/useMediaQuery";
import { useTheme } from "./hooks/useTheme";
import { useTextScaleShortcuts } from "./hooks/useTextScale";
import { APP_NAME } from "./lib/app";
import type { CalendarEvent, TaskRow } from "./lib/types";
import { diagnostic } from "./lib/diagnostics";

// Chat is the shell: the day's header and the conversation. The side pane
// holds the open task list -- including a task's detail, which opens inside
// that list rather than anywhere else -- above a strip of the day's calendar,
// and lends the whole pane to approvals. Settings is a dialog over the top, so
// there is no second destination to navigate back from.
export default function App() {
  useEffect(() => { diagnostic("react_mounted"); }, []);
  const [panel, setPanel] = useState<SidePanel>(null);
  const manual = useManual();
  const [helpOpen, setHelpOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const profileApplying = useProfileApplying();
  // The nav's search, held here so the chat can highlight what it matched.
  const [taskQuery, setTaskQuery] = useState("");
  // First run starts at the top of the profile. Credential recovery opens
  // the affected connection and only probes legacy health when needed.
  const status = useServiceStatus();
  const directory = useConnections();
  const connections = directory.isError ? [] : directory.data?.connections ?? [];
  const microsoft = microsoftPromptConnection(connections);
  const expiredMicrosoft = microsoft?.accounts.some((a) => a.status === "reauth_required");
  const useLegacyGraph = canReadLegacyHealth(microsoft);
  const graphHealth = useGraphHealth(useLegacyGraph);
  const gatewayHealth = useGatewayHealth(connections.some((connection) => connection.type === "gateway"));
  const gateway = connections.find((connection) => connection.type === "gateway"
    && connection.id === gatewayHealth.data?.recovery_connection_id);
  const graphTrigger = useLegacyGraph ? graphHealth : {
    isLoading: false, isError: false,
    data: microsoft ? { state: expiredMicrosoft ? "expired" as const :
      microsoft.accounts.some((a) => a.status === "connected") ? "ok" as const : "needs_sign_in" as const } : undefined,
  };
  // Only open a credential form for the connection identified by the backend.
  const gatewayTrigger = gatewayHealth.data?.state === "needs_key" && !gateway
    ? { ...gatewayHealth, data: undefined } : gatewayHealth;
  const firstRun = status.isPending ? null :
    status.data?.first_sync_started === false && connections.length > 0;
  const autoPrompt = useAutoConnectPrompt(graphTrigger, gatewayTrigger, firstRun);
  // A dialog, like Settings, rather than a pane: a stage breakdown is seven
  // rows of five columns and neither rail is wide enough to hold one without
  // wrapping the thing being compared.
  const [activityOpen, setActivityOpen] = useState(false);
  const [prefill, setPrefill] = useState("");
  // Mounted here rather than read, so the stored theme is applied to <html>
  // on startup; the control that changes it lives in Settings.
  useTheme();
  useTextScaleShortcuts();
  const proposals = useProposals(false);
  const sessions = useChatSessions();
  // Owned here rather than inside the pane: the grid template below and the
  // pane itself both need the answer, and this file is the single owner of the
  // shell's layout.
  const chatsPane = useChatsPaneCollapsed();
  const demo = useDemoMode();
  const wideNav = useWideNav();

  // One active task, two subtrees. The control that sets it is a row in the
  // left nav; the thing that sends it is the chat panel in the middle
  // column. Those are siblings in the grid below, props do not flow sideways,
  // and there is no context carrying it -- so `App` is their only common
  // ancestor and the lowest place this can live.
  //
  // It must stay a single call. Two `useCurrentTask` instances would each
  // resolve their own copy from their own render of the list and drift the
  // moment one re-rendered without the other: the user stars a task and the
  // next question is still about the old one, with nothing on screen to say
  // so. `App.test.tsx` fails the build if a second call site appears.
  //
  // `useTasks("open")` is one TanStack cache entry, also read by the pane's
  // own list, so reading it here costs no extra request. An age-filtered list
  // applies its limit before its own result cap, so it can surface a real task
  // below this cache's first 200 rows. Retain that one selected row here until
  // the task-detail route confirms it is no longer open.
  const [openedTask, setOpenedTask] = useState<TaskRow | null>(null);
  const tasks = useTasks("open");
  const baseTasks = tasks.data ?? [];
  const selectedTaskMissingFromBase =
    openedTask !== null && !baseTasks.some((task) => task.task_key === openedTask.task_key);
  const selectedTaskDetail = useTaskDetail(
    selectedTaskMissingFromBase ? openedTask?.task_key ?? null : null,
  );
  const selectedTaskIsOpen =
    openedTask !== null &&
    (selectedTaskDetail.data?.task.status ?? openedTask.status) === "open";
  const selectedOpenTask = selectedTaskMissingFromBase && selectedTaskIsOpen && openedTask !== null
    ? {
        ...openedTask,
        ...selectedTaskDetail.data?.task,
        // The detail route is deliberately a bare task row. Keep list-only
        // context and age metadata when it has no replacement for them.
        context: selectedTaskDetail.data?.task.context ?? openedTask.context,
        first_seen_at: selectedTaskDetail.data?.task.first_seen_at ?? openedTask.first_seen_at,
        has_review: selectedTaskDetail.data?.review ? 1 : openedTask.has_review,
      }
    : null;
  const openTasks = selectedOpenTask === null ? baseTasks : [...baseTasks, selectedOpenTask];
  const { currentTaskKey, setCurrentTaskKey } = useCurrentTask(
    openTasks,
  );
  const currentTask = openTasks.find((task) => task.task_key === currentTaskKey) ?? null;

  useEffect(() => {
    if (openedTask === null) return;
    const hasJoinedBaseList = baseTasks.some((task) => task.task_key === openedTask.task_key);
    const hasClosed = selectedTaskDetail.data?.task.status !== undefined
      && selectedTaskDetail.data.task.status !== "open";
    if (hasJoinedBaseList || hasClosed) setOpenedTask(null);
  }, [openedTask, baseTasks, selectedTaskDetail.data]);

  // A conversation and a focused task are independent. The user can keep one
  // conversation open while moving between task context, then use its focus
  // hint for a direct update in that same conversation.
  const [threadId, setThreadId] = useState<string | null>(null);
  const [chatChoiceMade, setChatChoiceMade] = useState(false);
  const [draftSince, setDraftSince] = useState(() => new Date().toISOString());
  // A focused row is an explicit one-turn override. The service remembers it
  // for this conversation after that turn; carrying the locally persisted nav
  // selection into a new or reopened chat would overwrite that context.
  const [nextTurnFocusKey, setNextTurnFocusKey] = useState<string | null>(null);
  const openNewChat = useCallback(() => {
    setChatChoiceMade(true);
    setThreadId(null);
    setDraftSince(new Date().toISOString());
    setNextTurnFocusKey(null);
  }, []);

  // A saved conversation is the continuation point after restart. Once the
  // user selects a chat or starts a fresh one, their choice takes precedence.
  useEffect(() => {
    if (!chatChoiceMade && sessions.data !== undefined) {
      setThreadId(sessions.data[0]?.thread_id ?? null);
      setChatChoiceMade(true);
    }
  }, [chatChoiceMade, sessions.data]);

  useLayoutEffect(() => {
    if (threadId !== null && sessions.data && !sessions.data.some((session) => session.thread_id === threadId)) {
      openNewChat();
    }
  }, [threadId, sessions.data, openNewChat]);

  // Opening a task changes the focused task. It deliberately leaves the
  // conversation selected in the Chats tab alone.
  const openTask = useCallback(
    (key: string, task?: TaskRow) => {
      setOpenedTask(
        task !== undefined && !baseTasks.some((row) => row.task_key === key) ? task : null,
      );
      setCurrentTaskKey(key, { notify: false });
      setNextTurnFocusKey(key);
    },
    [setCurrentTaskKey, baseTasks],
  );

  function handleMoveEvent(event: CalendarEvent): void {
    setPrefill(`Move "${event.subject}" to `);
    setPanel(null);
  }

  return (
    // Our own title bar above the app, because the alert button has to sit
    // left of minimise and Windows will not put anything there. The cost --
    // owning the drag region, double-click-to-maximise, and Snap Layouts
    // being unreachable -- is recorded in `TitleBar.tsx` rather than
    // discovered later.
    <SearchQueryContext.Provider value={taskQuery}>
    <div className="h-dvh flex flex-col">
      <TitleBar title={APP_NAME} />
      {/* Two complete literals rather than one interpolated template.
          Tailwind v4 scans source for whole class names, so a column template
          assembled by interpolating the width produces no CSS at all and
          yields an unstyled grid that still renders -- as three equal
          columns, which reads as "a bit narrow" rather than as a failure.
          `tests/test_design_tokens.py` pins both strings, because jsdom loads
          no stylesheet and no vitest test can see this.

          The nav is 360px, or 560px on a wide window, where it puts its
          projects in a column beside the tasks (`useWideNav`, the same query
          the list reads). The right pane is the calendar at 320px, or 480px
          with the demo task list above it -- and demo always collapses the
          nav, so it has one template. */}
      <div
        className={`flex-1 min-h-0 grid ${
          demo.enabled
            ? "grid-cols-[56px_1fr_480px]"
            : chatsPane.collapsed
              ? "grid-cols-[56px_1fr_320px] max-[1152px]:grid-cols-[56px_1fr_224px]"
              : wideNav
                ? "grid-cols-[560px_1fr_320px]"
                : "grid-cols-[360px_1fr_320px] max-[1152px]:grid-cols-[360px_1fr_224px]"
        }`}
      >
      <TaskNav
        collapsed={chatsPane.collapsed}
        onToggleCollapsed={chatsPane.toggle}
        query={taskQuery}
        onQueryChange={setTaskQuery}
        activeTaskKey={currentTaskKey}
        onOpenTask={openTask}
        sessions={sessions.data ?? []}
        activeThreadId={threadId}
        onOpenThread={(id) => {
          setChatChoiceMade(true);
          setThreadId(id);
          setNextTurnFocusKey(null);
        }}
        onNewChat={openNewChat}
        helpOpen={helpOpen}
        onOpenHelp={() => setHelpOpen(true)}
        settingsOpen={settingsOpen}
        onOpenSettings={() => setSettingsOpen(true)}
        activityOpen={activityOpen}
        onOpenActivity={() => setActivityOpen(true)}
        approvalsOpen={panel?.kind === "approvals"}
        onToggleApprovals={() =>
          setPanel((current) => (current?.kind === "approvals" ? null : { kind: "approvals" }))
        }
        pendingApprovals={proposals.data?.length ?? 0}
      />

      <main className="min-h-0 overflow-hidden">
        <ChatView
          threadId={threadId}
          onThreadStarted={setThreadId}
          draftSince={threadId === null ? draftSince : null}
          prefill={prefill}
          onPrefillConsumed={() => setPrefill("")}
          focusTaskKey={nextTurnFocusKey}
          onFocusSent={() => setNextTurnFocusKey(null)}
          currentTaskKey={currentTaskKey}
          currentTask={currentTask}
        />
      </main>

      <RightDock
        panel={panel}
        onClose={() => setPanel(null)}
        onProposalMade={() => setPanel({ kind: "approvals" })}
        onMoveEvent={handleMoveEvent}
      />
      {helpOpen && (
        <Modal title="Help" width={880} centered onClose={() => setHelpOpen(false)}>
          <ManualView manual={manual} />
        </Modal>
      )}
      {settingsOpen && (
        <Modal
          title="Settings"
          detail={SETTINGS_SUBTITLE}
          closeDisabled={profileApplying}
          width={880}
          centered
          onClose={() => setSettingsOpen(false)}
        >
          <SettingsView onClose={() => setSettingsOpen(false)} />
        </Modal>
      )}

      {/* A different trigger starts a new wizard instance at its own connection. */}
      {autoPrompt.open && (
        <AutoOpenedContext.Provider value={true}>
          <ConnectWizard
            key={autoPrompt.trigger}
            initialConnectionId={autoPrompt.trigger === "gateway" ? gateway?.id :
              autoPrompt.trigger === "graph" ? microsoft?.id : undefined}
            onClose={autoPrompt.dismiss}
          />
        </AutoOpenedContext.Provider>
      )}

      {activityOpen && (
        <Modal
          title="Sync History"
          detail="Where each run's time went, stage by stage."
          width={920}
          onClose={() => setActivityOpen(false)}
        >
          <ActivityView />
        </Modal>
      )}
      </div>
    </div>
    </SearchQueryContext.Provider>
  );
}
