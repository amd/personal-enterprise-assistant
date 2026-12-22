// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { useEffect } from "react";
import { screen, fireEvent, act, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "./test/renderWithClient";
import App from "./App";
import { setProfileApplying } from "./hooks/useProfileApply";
import { keys } from "./hooks/useApi";
import { api } from "./lib/api";
import { connectionsApi, type DeploymentConnection } from "./lib/connections";
import { authApi } from "./lib/authApi";
import type { GraphHealth, ServiceStatus, TaskRow } from "./lib/types";

// Outside a Tauri window there is nothing to zoom; `useTextScaleShortcuts`
// (mounted in `App`) calls this unconditionally on mount regardless.
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn().mockResolvedValue(undefined) }));

// None of these are what AC4 or AC16 are about, and all but `ChatView` reach
// for the network on their own. The real `RightDock` and the real
// `TaskGroups` underneath it stay, so the star clicked below is a real
// clickable button rather than a stand-in for one.
vi.mock("./components/chrome/TitleBar", () => ({ TitleBar: () => null }));
// Records its props rather than rendering: the rail cases below press the
// handlers `App` hands it, which is all the rail contributes.
vi.mock("./components/TaskNav", () => ({
  TaskNav: (props: {
    onOpenTask: (key: string, task?: TaskRow) => void;
    activeTaskKey: string | null;
    onOpenThread?: (threadId: string) => void;
    onNewChat?: () => void;
    onOpenHelp: () => void;
    onOpenSettings: () => void;
  }) => {
    rec.pane = props;
    return <button onClick={props.onOpenSettings}>Open settings</button>;
  },
}));
vi.mock("./components/AgendaPanel", () => ({ AgendaPanel: () => null }));
vi.mock("./components/views/ApprovalsView", () => ({ ApprovalsView: () => null }));

/**
 * `ChatView` as a prop recorder plus a mount counter, the same shape
 * `views/ChatView.test.tsx` uses for its own children.
 *
 * The mount counter is the point: a remount here is what a second
 * `useCurrentTask` instance, or a keyed subtree, would look like from
 * outside -- and it would silently discard the live tail of whatever
 * conversation is on screen. A prop that merely *changed value* would not
 * catch that; only counting mounts does.
 */
const rec = vi.hoisted(() => ({
  chat: [] as Array<{ focusTaskKey: string | null; threadId: string | null }>,
  mounts: { count: 0 },
  pane: null as null | {
    onOpenTask: (key: string, task?: TaskRow) => void;
    activeTaskKey: string | null;
    onOpenThread?: (threadId: string) => void;
    onNewChat?: () => void;
    onOpenHelp: () => void;
  },
}));

vi.mock("./components/views/ChatView", () => ({
  ChatView: (props: { focusTaskKey: string | null; threadId: string | null }) => {
    rec.chat.push(props);
    useEffect(() => {
      rec.mounts.count += 1;
    }, []);
    return null;
  },
}));

vi.mock("./lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./lib/api")>();
  return {
    ...actual,
    reportSettingsAction: vi.fn(),
    api: { ...actual.api, manual: vi.fn(), tasks: vi.fn(), task: vi.fn(), chatSessions: vi.fn(), proposals: vi.fn(), status: vi.fn() },
  };
});

vi.mock("./lib/authApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./lib/authApi")>();
  return { ...actual, authApi: { ...actual.authApi, graphHealth: vi.fn(), gatewayHealth: vi.fn() } };
});

// Count mounts while rendering the actual wizard and its connection forms.
const wizard = vi.hoisted(() => ({ mounts: 0, steps: [] as (string | undefined)[] }));
vi.mock("./components/onboarding/ConnectWizard", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./components/onboarding/ConnectWizard")>();
  return {
    ConnectWizard: (props: Parameters<typeof actual.ConnectWizard>[0]) => {
      useEffect(() => {
        wizard.mounts += 1;
        wizard.steps.push(props.initialConnectionId);
      }, []);
      return <actual.ConnectWizard {...props} />;
    },
  };
});

function task(key: string, priority: number, title: string): TaskRow {
  return {
    task_key: key,
    priority,
    status: "open",
    intent: "review",
    title,
    context: null,
    detail: "",
    rank_rationale: "",
  } as unknown as TaskRow;
}

// Exactly two tasks make selection changes unambiguous in the navigation
// cases below. The app deliberately starts with neither selected.
const TASKS = [task("k-low", 10, "Low Priority Task"), task("k-high", 90, "High Priority Task")];

const lastChat = () => rec.chat[rec.chat.length - 1];

beforeEach(() => {
  vi.spyOn(connectionsApi, "list").mockResolvedValue({
    schemaVersion: 1,
    connections: [{ id: "work", type: "microsoft", authMethod: "device-code", label: "Work",
      accounts: [{ id: "existing", identity: "test@example.org", status: "connected", legacy: true }] }],
  });
  vi.mocked(api.manual).mockReset().mockResolvedValue({ sections: [], images: {}, cached: false });
  rec.chat.length = 0;
  rec.mounts.count = 0;
  vi.mocked(api.tasks).mockResolvedValue(TASKS);
  vi.mocked(api.task).mockResolvedValue({ task: TASKS[0] } as never);
  vi.mocked(api.chatSessions).mockResolvedValue([]);
  vi.mocked(api.proposals).mockResolvedValue([]);
  vi.mocked(api.status).mockResolvedValue({ first_sync_started: true } as ServiceStatus);
  // `state: "ok"` keeps `useAutoConnectPrompt` closed, so `ConnectWizard`
  // never mounts and this file does not also have to stand up its Tauri
  // and onboarding dependencies to render `App` at all.
  vi.mocked(authApi.graphHealth).mockResolvedValue({ state: "ok" } as unknown as GraphHealth);
  vi.mocked(authApi.gatewayHealth).mockReset().mockResolvedValue({ state: "ok", providers: [], keys: [] });
  window.localStorage.clear();
  wizard.mounts = 0;
  wizard.steps.length = 0;
});

describe("profile-driven onboarding entry points", () => {
  const profiles: { name: string; connections: Omit<DeploymentConnection, "accounts">[] }[] = [
    { name: "generic defaults", connections: [
      { id: "outlook", type: "outlook", label: "Outlook.com", authMethod: "unavailable" },
      { id: "gmail", type: "gmail", label: "Gmail", authMethod: "app-password" },
      { id: "github", type: "github", label: "GitHub", authMethod: "pat" },
      { id: "jira-cloud", type: "jira", label: "Jira Cloud", authMethod: "cloud-api-token" },
      { id: "hackernews", type: "hackernews", label: "Hacker News", authMethod: "none" },
    ] },
    { name: "a synthetic profile", connections: [
      { id: "issues", type: "jira", label: "Example Issues", authMethod: "mcp-pat",
        endpoint: "https://issues.example.test/mcp" },
      { id: "model-api", type: "gateway", label: "Example Model API", authMethod: "bearer-key",
        endpoint: "https://models.example.test/v1" },
    ] },
    { name: "a profile without Microsoft or a gateway", connections: [
      { id: "news", type: "hackernews", label: "News", authMethod: "none" },
    ] },
  ];

  it.each(profiles)("walks $name in order from first run and Settings", async ({ connections }) => {
    vi.mocked(connectionsApi.list).mockResolvedValue({
      schemaVersion: 1,
      connections: connections.map((connection) => ({
        ...connection,
        accounts: connection.type === "jira" || connection.type === "gateway"
          ? [{ id: `pending-${connection.id}`, identity: null, status: "pending", legacy: false }]
          : [],
      })),
    });
    vi.mocked(api.status).mockResolvedValue({ first_sync_started: false } as ServiceStatus);

    async function walk(dialog: HTMLElement) {
      const pane = within(dialog);
      for (const [index, connection] of connections.entries()) {
        expect(await pane.findByRole("heading", { name: connection.label })).toBeTruthy();
        if (connection.endpoint) {
          expect(pane.getByText(connection.endpoint, { exact: false })).toBeTruthy();
        }
        if (connection.type === "gateway" || connection.authMethod === "cloud-api-token") {
          fireEvent.click(pane.getByRole("button", { name: connection.type === "gateway" ? "Add API key" : "Connect" }));
          if (connection.type === "gateway") {
            expect(pane.getByLabelText("API key")).toBeTruthy();
          } else {
            expect(pane.getByLabelText("Jira Cloud site URL")).toBeTruthy();
            expect(pane.getByLabelText("Account email")).toBeTruthy();
            expect(pane.getByLabelText("API token")).toBeTruthy();
          }
        }
        if (index < connections.length - 1) fireEvent.click(pane.getByRole("button", { name: "Next" }));
      }
      expect(pane.getByRole("button", { name: "Start first sync" })).toBeTruthy();
    }

    const app = renderWithClient(<App />);
    const firstRun = await screen.findByRole("dialog", { name: "Onboarding" });
    await walk(firstRun);
    fireEvent.click(within(firstRun).getByRole("button", { name: "Done" }));
    app.unmount();

    renderWithClient(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Open settings" }));
    const settings = await screen.findByRole("dialog", { name: "Settings" });
    fireEvent.click(within(settings).getByRole("button", { name: "Onboarding" }));
    await walk(settings);
    expect(screen.queryByRole("dialog", { name: "Onboarding" })).toBeNull();
    if (!connections.some((connection) => connection.type === "gateway")) {
      expect(authApi.gatewayHealth).not.toHaveBeenCalled();
    }
  });
});

describe("the auto-opened wizard survives the sign-in it was opened for (#167)", () => {
  it("leaves optional gateways alone until an assigned job needs a particular gateway", async () => {
    const gateway = (id: string): DeploymentConnection => ({
      id, type: "gateway", authMethod: "bearer-key", label: id,
      endpoint: `https://${id}.example.test/v1`, accounts: [],
    });
    vi.mocked(connectionsApi.list).mockResolvedValue({
      schemaVersion: 1, connections: [gateway("optional"), gateway("required")],
    });
    const { client } = renderWithClient(<App />);
    await waitFor(() => expect(client.getQueryData(keys.gatewayHealth)).toMatchObject({ state: "ok" }));
    expect(screen.queryByRole("dialog", { name: "Onboarding" })).toBeNull();

    vi.mocked(authApi.gatewayHealth).mockResolvedValue({
      state: "needs_key", providers: [], keys: [], recovery_connection_id: "removed",
    });
    await act(() => client.invalidateQueries({ queryKey: keys.gatewayHealth }));
    expect(screen.queryByRole("dialog", { name: "Onboarding" })).toBeNull();

    vi.mocked(authApi.gatewayHealth).mockResolvedValue({
      state: "needs_key", providers: [], keys: [], recovery_connection_id: "required",
    });
    await act(() => client.invalidateQueries({ queryKey: keys.gatewayHealth }));
    const dialog = await screen.findByRole("dialog", { name: "Onboarding" });
    expect(within(dialog).getByRole("heading", { name: "required" })).toBeTruthy();
  });

  it("opens the affected tenant without probing a legacy session bound to the previous target", async () => {
    const account = { id: "a", identity: "test@example.org", status: "connected" as const, legacy: false };
    vi.mocked(connectionsApi.list).mockResolvedValue({
      schemaVersion: 1,
      connections: [
        { id: "first", type: "microsoft", authMethod: "device-code", label: "First", accounts: [account] },
        { id: "changed", type: "microsoft", authMethod: "device-code", label: "Changed",
          accounts: [{ ...account, id: "b", status: "reauth_required", legacy: true }] },
      ],
    });
    vi.mocked(authApi.graphHealth).mockClear();
    renderWithClient(<App />);
    await screen.findByRole("dialog", { name: "Onboarding" });
    expect(wizard.steps).toEqual(["changed"]);
    expect(authApi.graphHealth).not.toHaveBeenCalled();
  });

  it("stays mounted when Graph health goes needs_sign_in -> ok", async () => {
    vi.mocked(authApi.graphHealth).mockResolvedValue({
      state: "needs_sign_in",
    } as unknown as GraphHealth);
    const { client } = renderWithClient(<App />);

    await screen.findByRole("dialog", { name: "Onboarding" });
    expect(wizard.mounts).toBe(1);
    expect(wizard.steps).toEqual(["work"]);

    // What `ConnectWizard.refresh()` does after a successful sign-in.
    vi.mocked(authApi.graphHealth).mockResolvedValue({ state: "ok" } as unknown as GraphHealth);
    await act(() => client.invalidateQueries({ queryKey: keys.graphHealth }));
    await waitFor(() => expect(client.getQueryData(keys.graphHealth)).toEqual({ state: "ok" }));

    const dialog = screen.getByRole("dialog", { name: "Onboarding" });
    expect(dialog).toBeTruthy();
    expect(wizard.mounts).toBe(1);

    // Only the user closes it, and a resolved trigger leaves nothing on disk.
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Onboarding" })).toBeNull();
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissed")).toBeNull();
  });
});

describe("the left nav keeps task focus and conversation selection separate", () => {
  const session = (thread_id: string, task_key: string | null) => ({
    thread_id,
    title: thread_id,
    title_locked: false,
    task_key,
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
  });
  const lastThread = () => lastChat().threadId;

  function renderApp(sessions: ReturnType<typeof session>[], active?: string) {
    if (active) window.localStorage.setItem("cos.currentTaskKey", active);
    vi.mocked(api.chatSessions).mockResolvedValue(sessions as never);
    return renderWithClient(<App />, [
      [keys.tasks("open"), TASKS],
      [keys.chatSessions, sessions],
    ]);
  }

  it("continues with the newest saved chat on launch", async () => {
    const { unmount } = renderApp([session("t-low", "k-low")], "k-low");
    await waitFor(() => expect(lastThread()).toBe("t-low"));
    expect(lastChat().focusTaskKey).toBeNull();
    expect(rec.pane!.activeTaskKey).toBeNull();
    unmount();

    renderApp([session("t-low", "k-low")], "k-high");
    await waitFor(() => expect(lastThread()).toBe("t-low"));
  });

  it("clicking a task changes its focus without switching the conversation", async () => {
    renderApp([session("t-high", "k-high"), session("t-low", "k-low")], "k-high");
    await waitFor(() => expect(lastThread()).toBe("t-high"));
    const mountsBefore = rec.mounts.count;

    act(() => rec.pane!.onOpenTask("k-low"));

    await waitFor(() => expect(lastThread()).toBe("t-high"));
    expect(lastChat().focusTaskKey).toBe("k-low");
    expect(rec.pane!.activeTaskKey).toBe("k-low");
    expect(rec.mounts.count).toBe(mountsBefore);

    act(() => rec.pane!.onOpenTask("k-low"));
    expect(rec.pane!.activeTaskKey).toBeNull();
    expect(lastChat().focusTaskKey).toBeNull();
    expect(lastThread()).toBe("t-high");
    expect(rec.mounts.count).toBe(mountsBefore);
  });

  it("opens retained chats only when the Chats tab selects one", async () => {
    renderApp([session("t-high", "k-high"), session("t-low", "k-low")], "k-high");
    await waitFor(() => expect(lastThread()).toBe("t-high"));

    act(() => rec.pane!.onOpenTask("k-low"));
    expect(lastChat().focusTaskKey).toBe("k-low");
    act(() => rec.pane!.onOpenThread?.("t-low"));

    await waitFor(() => expect(lastThread()).toBe("t-low"));
    expect(lastChat().focusTaskKey).toBeNull();
    expect(rec.pane!.activeTaskKey).toBeNull();
  });

  it("opens and reconciles a task that an age filter found beyond the unfiltered result cap", async () => {
    const beyondLimit = task("k-beyond", 5, "Older task beyond the first 200");
    vi.mocked(api.task).mockResolvedValue({ task: beyondLimit } as never);
    const { client } = renderApp([], "k-high");
    await waitFor(() => expect(lastChat().focusTaskKey).toBeNull());

    // The row comes from the age-filtered query. It is absent from App's
    // normal top-200 cache, so the selected detail must be carried until its
    // task-detail query says it closed.
    act(() => rec.pane!.onOpenTask("k-beyond", beyondLimit));

    await waitFor(() => expect(lastChat().focusTaskKey).toBe("k-beyond"));
    expect(rec.pane!.activeTaskKey).toBe("k-beyond");
    await waitFor(() => expect(api.task).toHaveBeenCalledWith("k-beyond"));

    // A Done mutation updates this detail cache before the refreshed base
    // list can contain a lower-priority row, so the explicit selection clears.
    act(() => client.setQueryData(keys.task("k-beyond"), {
      task: { ...beyondLimit, status: "done" },
    }));

    await waitFor(() => expect(rec.pane!.activeTaskKey).toBeNull());
  });

  it("opening a task is navigation: it leaves no 'made the active task' notification", async () => {
    renderApp([], "k-high");
    await waitFor(() => expect(rec.pane).not.toBeNull());

    act(() => rec.pane!.onOpenTask("k-low"));

    await waitFor(() => expect(lastChat().focusTaskKey).toBe("k-low"));
    expect(window.localStorage.getItem("cos.taskSelections")).toBeNull();
  });

  it("starts a fresh draft only when New chat is selected", async () => {
    renderApp([session("t-high", "k-high")], "k-high");
    await waitFor(() => expect(lastThread()).toBe("t-high"));

    act(() => rec.pane!.onOpenTask("k-low"));
    expect(lastChat().focusTaskKey).toBe("k-low");
    act(() => rec.pane!.onNewChat?.());

    await waitFor(() => expect(lastThread()).toBeNull());
    expect(lastChat().focusTaskKey).toBeNull();
    expect(rec.pane!.activeTaskKey).toBeNull();
  });

  it("keeps the selected conversation when its focused task closes", async () => {
    const { client } = renderApp([session("t-low", "k-low"), session("t-high", "k-high")], "k-low");
    await waitFor(() => expect(lastThread()).toBe("t-low"));
    act(() => rec.pane!.onOpenTask("k-low"));
    await waitFor(() => expect(rec.pane!.activeTaskKey).toBe("k-low"));

    // What a Done on k-low leads to: the next open-list refetch omits it.
    act(() => client.setQueryData(keys.tasks("open"), [TASKS[1]]));

    await waitFor(() => expect(rec.pane!.activeTaskKey).toBeNull());
    expect(lastThread()).toBe("t-low");
  });
});
describe("useCurrentTask has exactly one caller left (AC16)", () => {
  it("is called only from App.tsx", () => {
    // `import.meta.glob` rather than `node:fs`: `@types/node` is not a
    // dependency of this project and `npm run build` runs `tsc` over `src`,
    // so a Node import here would break the build rather than the test. Vite
    // resolves this at transform time from `vite/client`, which `vite-env.d.ts`
    // already references.
    const sources = import.meta.glob("./**/*.{ts,tsx}", {
      query: "?raw",
      import: "default",
      eager: true,
    }) as Record<string, string>;

    const callers = Object.entries(sources)
      .map(([file, text]) => [file.replace(/^\.\//, ""), text] as const)
      .filter(([rel]) => !rel.startsWith("hooks/")) // the definition, not a call site
      .filter(([rel]) => !rel.includes(".test."))
      .filter(([, text]) => text.includes("useCurrentTask("))
      .map(([rel]) => rel);

    // This turns the prose warning `NextUpCard.tsx:18-21` used to carry --
    // "two calls would each resolve their own copy... and drift" -- into
    // something that fails a build instead of waiting to be re-read. #109
    // deletes that file along with the comment; this is what takes over
    // guarding the property it described, including against a future revert
    // that quietly restores a second call site.
    expect(callers).toEqual(["App.tsx"]);
  });
});

it("loads the manual at startup and reuses it when Help opens", async () => {
  vi.mocked(api.manual).mockResolvedValue({
    sections: [{ path: "docs/help.md", title: "Overview", markdown: "# Getting started" }],
    images: {}, cached: false,
  });
  renderWithClient(<App />);
  await waitFor(() => expect(api.manual).toHaveBeenCalledOnce());
  expect(screen.queryByRole("dialog", { name: "Help" })).toBeNull();
  act(() => rec.pane!.onOpenHelp());
  expect(await screen.findByRole("heading", { name: "Getting started" })).toBeTruthy();
  const dialog = screen.getByRole("dialog", { name: "Help" });
  fireEvent.click(dialog.parentElement!);
  expect(screen.getByRole("dialog", { name: "Help" })).toBe(dialog);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.getByRole("dialog", { name: "Help" })).toBe(dialog);
  fireEvent.click(dialog.querySelector<HTMLButtonElement>('button[aria-label="Close"]')!);
  expect(screen.queryByRole("dialog", { name: "Help" })).toBeNull();
  expect(api.manual).toHaveBeenCalledOnce();
});

it("keeps Settings open on Models until routing changes finish", () => {
  renderWithClient(<App />);
  fireEvent.click(screen.getByRole("button", { name: "Open settings" }));
  fireEvent.click(screen.getByRole("button", { name: "Models" }));
  const close = screen.getByRole<HTMLButtonElement>("button", { name: "Close" });
  const about = screen.getByRole<HTMLButtonElement>("button", { name: "About" });
  act(() => setProfileApplying(true));
  try {
    expect(close.disabled).toBe(true);
    expect(about.disabled).toBe(true);
    fireEvent.click(about);
    fireEvent.click(close);
    expect(screen.getByRole("region", { name: "Models" })).toBeTruthy();
  } finally {
    act(() => setProfileApplying(false));
  }
  expect(about.disabled).toBe(false);
  fireEvent.click(close);
  expect(screen.queryByRole("dialog", { name: "Settings" })).toBeNull();
});
