// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { TaskNav } from "./components/TaskNav";
import { RightDock, type SidePanel } from "./components/RightDock";
import { ActivityView } from "./components/views/ActivityView";
import { ChatView } from "./components/views/ChatView";
import { SettingsView, SETTINGS_SUBTITLE } from "./components/views/SettingsView";
import { ManualView, useManual } from "./components/views/ManualView";
import { Modal } from "./components/ui/Modal";
import { useConnections, type DeploymentConnection } from "./lib/connections";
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
  useTasks,
} from "./hooks/useApi";
import { useChatsPaneCollapsed } from "./hooks/useChatsPaneCollapsed";
import { useCurrentTask } from "./hooks/useCurrentTask";
import { useDemoMode } from "./hooks/useDemoMode";
import { useWideNav } from "./hooks/useMediaQuery";
import { useTheme } from "./hooks/useTheme";
import { useTextScaleShortcuts } from "./hooks/useTextScale";
import { APP_NAME } from "./lib/app";
import type { CalendarEvent } from "./lib/types";
import { diagnostic } from "./lib/diagnostics";

// An expired sibling needs its own connection's screen even if an earlier
// connection of the same type is healthy.
function promptConnection(connections: DeploymentConnection[], type: "microsoft" | "gateway") {
  const matching = connections.filter((connection) => connection.type === type);
  return matching.find((connection) => connection.accounts.some((account) => account.status === "reauth_required"))
    ?? matching[0];
}

function canReadLegacyHealth(connection?: DeploymentConnection) {
  return Boolean(connection?.accounts.some((account) => account.legacy && account.status === "connected"));
}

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
  // The nav's search, held here so the chat can highlight what it matched.
  const [taskQuery, setTaskQuery] = useState("");
  // Opened by itself when the Microsoft session dies; the manual path is the
  // Onboarding section in Settings.
  //
  // The automatic half exists because one credential sits behind mail,
  // calendar and Teams, so a revoked session takes all three down at once
  // with nothing on screen to say why -- and the fix was a button two levels
  // into Settings that you had to already suspect to go looking for.
  //
  // The trigger reads `GET /auth/graph/health`, never `/auth/status`. That
  // route checks five of six connectors over the network, serially, and its
  // Teams row rotates the Graph refresh token on every call, so polling it
  // would be expensive and would churn the very credential being asked
  // about. `useAutoConnectPrompt` holds the rules -- it opens on `expired`
  // and `needs_sign_in`, and why the other states are excluded is documented
  // there.
  //
  const directory = useConnections();
  const connections = directory.isError ? [] : directory.data?.connections ?? [];
  const microsoft = promptConnection(connections, "microsoft");
  const gateway = promptConnection(connections, "gateway");
  const expiredMicrosoft = microsoft?.accounts.some((a) => a.status === "reauth_required");
  const expiredGateway = gateway?.accounts.some((a) => a.status === "reauth_required");
  const useLegacyGraph = !expiredMicrosoft && canReadLegacyHealth(microsoft);
  const useLegacyGateway = !expiredGateway && canReadLegacyHealth(gateway);
  const graphHealth = useGraphHealth(useLegacyGraph);
  const gatewayHealth = useGatewayHealth(useLegacyGateway);
  const graphTrigger = useLegacyGraph ? graphHealth : {
    isLoading: false, isError: false,
    data: microsoft ? { state: expiredMicrosoft ? "expired" as const :
      microsoft.accounts.some((a) => a.status === "connected") ? "ok" as const : "needs_sign_in" as const } : undefined,
  };
  const gatewayTrigger = useLegacyGateway ? gatewayHealth : {
    isLoading: false, isError: false,
    data: gateway ? { state: !expiredGateway && gateway.accounts.some((a) => a.status === "connected")
      ? "ok" as const : "needs_key" as const } : undefined,
  };
  const autoPrompt = useAutoConnectPrompt(graphTrigger, gatewayTrigger);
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
  // own list, so reading it here costs no extra request.
  const tasks = useTasks("open");
  const { currentTaskKey, focusTaskKey, setCurrentTaskKey } = useCurrentTask(
    tasks.data ?? [],
  );

  // **The open chat is the active task's chat.** The left nav is the open
  // task list; clicking a task makes it active (`openTask`), and the chat
  // shown is the one bound to it -- the server holds at most one per task,
  // created bound the moment its first prompt is sent -- or a draft for it
  // when it has none yet. There is no separate "which thread is open" state
  // to keep in step with the task: keeping two agreeing across a turn that
  // takes seconds is what once produced two chats for one task.
  //
  // The one exception is `strayThread`: a first prompt whose task closed a
  // moment before sending lands in a chat about no task (`ChatPanel`'s 422
  // fallback). Nothing in the nav leads to it, so it is held open until the
  // next task is opened.
  const [strayThread, setStrayThread] = useState<string | null>(null);
  const taskThread =
    currentTaskKey === null
      ? undefined
      : (sessions.data ?? []).find((s) => s.task_key === currentTaskKey)?.thread_id;
  const threadId = strayThread ?? taskThread ?? null;
  const isDraft = threadId === null;
  // When the current draft began. Its stream starts there: syncs from before
  // it belong to the conversations they happened in, not to a page the user
  // just asked to be blank. Recomputed whenever a draft opens or the active
  // task moves to another chat-less task.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const draftSince = useMemo(() => (isDraft ? new Date().toISOString() : null), [isDraft, currentTaskKey]);

  // Opening a task is navigation, not a selection worth announcing in the
  // stream: the task's details card is what says which task this is.
  const opening = useRef(false);
  const openTask = useCallback(
    (key: string) => {
      // Only a real change runs the effect below, so only then is there a
      // flag for it to consume.
      opening.current = key !== currentTaskKey;
      setStrayThread(null);
      setCurrentTaskKey(key, { notify: false });
    },
    [setCurrentTaskKey, currentTaskKey],
  );

  // Done from the details card closes the task the open chat is
  // about, and `useCurrentTask` then falls back to another task -- which
  // would swap the chat out from under the user mid-thought. When the active
  // task changes without a nav click, keep the chat that was open on screen
  // (as a stray) until the user opens a task themselves.
  const previous = useRef({ key: currentTaskKey, thread: threadId });
  useEffect(() => {
    const before = previous.current;
    previous.current = { key: currentTaskKey, thread: threadId };
    if (opening.current) {
      opening.current = false;
      return;
    }
    if (before.key !== currentTaskKey && before.key !== null && before.thread !== null) {
      setStrayThread(before.thread);
    }
  }, [currentTaskKey, threadId]);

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
          onThreadStarted={setStrayThread}
          draftSince={draftSince}
          prefill={prefill}
          onPrefillConsumed={() => setPrefill("")}
          focusTaskKey={focusTaskKey}
          currentTaskKey={currentTaskKey}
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
          width={880}
          centered
          onClose={() => setSettingsOpen(false)}
        >
          <SettingsView />
        </Modal>
      )}

      {/* Automatic opens only. The gate latches it open until the user closes
          it, and records a dismissal only for a trigger still live at close;
          see `useAutoConnectPrompt`. Keyed on the step so that closing the
          gateway screen while Graph still needs attention remounts at the
          Microsoft screen rather than leaving the user where they were. The
          provider tells the Microsoft screen no click is in the chain; see
          `autoOpened.ts`. */}
      {autoPrompt.open && (
        <AutoOpenedContext.Provider value={true}>
          <ConnectWizard
            key={autoPrompt.step}
            initialConnectionId={autoPrompt.step === 0 ? gateway?.id : microsoft?.id}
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
