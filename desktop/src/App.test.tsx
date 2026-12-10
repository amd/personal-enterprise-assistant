// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { useEffect } from "react";
import { screen, fireEvent, act, waitFor } from "@testing-library/react";
import { renderWithClient } from "./test/renderWithClient";
import App from "./App";
import { keys } from "./hooks/useApi";
import { api } from "./lib/api";
import { connectionsApi } from "./lib/connections";
import { authApi } from "./lib/authApi";
import type { GraphHealth, TaskRow } from "./lib/types";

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
  TaskNav: (props: { onOpenTask: (key: string) => void; activeTaskKey: string | null; onOpenHelp: () => void }) => {
    rec.pane = props;
    return null;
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
  pane: null as null | { onOpenTask: (key: string) => void; activeTaskKey: string | null; onOpenHelp: () => void },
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
    api: { ...actual.api, manual: vi.fn(), tasks: vi.fn(), chatSessions: vi.fn(), proposals: vi.fn() },
  };
});

vi.mock("./lib/authApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./lib/authApi")>();
  return { ...actual, authApi: { ...actual.authApi, graphHealth: vi.fn() } };
});

// A stand-in that counts mounts, for #167: the real wizard keeps its screen
// index in component state, so "still on the screen the user reached" is
// exactly "never unmounted". Its own Tauri and onboarding dependencies are
// not what this file is about.
const wizard = vi.hoisted(() => ({ mounts: 0, steps: [] as (string | undefined)[] }));
vi.mock("./components/onboarding/ConnectWizard", () => ({
  ConnectWizard: (props: { initialConnectionId?: string; onClose?: () => void }) => {
    useEffect(() => {
      wizard.mounts += 1;
      wizard.steps.push(props.initialConnectionId);
    }, []);
    return (
      <div role="dialog" aria-label="Connect wizard">
        <button onClick={props.onClose}>Close wizard</button>
      </div>
    );
  },
}));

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

// Exactly two, and exactly one is current by default (highest priority, no
// stored key yet) -- so there is exactly one "Set as active task" star in
// the document and no ambiguity about which row the click below lands on.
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
  vi.mocked(api.chatSessions).mockResolvedValue([]);
  vi.mocked(api.proposals).mockResolvedValue([]);
  // `state: "ok"` keeps `useAutoConnectPrompt` closed, so `ConnectWizard`
  // never mounts and this file does not also have to stand up its Tauri
  // and onboarding dependencies to render `App` at all.
  vi.mocked(authApi.graphHealth).mockResolvedValue({ state: "ok" } as unknown as GraphHealth);
  window.localStorage.clear();
  wizard.mounts = 0;
  wizard.steps.length = 0;
});

describe("the auto-opened wizard survives the sign-in it was opened for (#167)", () => {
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
    await screen.findByRole("dialog", { name: "Connect wizard" });
    expect(wizard.steps).toEqual(["changed"]);
    expect(authApi.graphHealth).not.toHaveBeenCalled();
  });

  it("stays mounted when Graph health goes needs_sign_in -> ok", async () => {
    vi.mocked(authApi.graphHealth).mockResolvedValue({
      state: "needs_sign_in",
    } as unknown as GraphHealth);
    const { client } = renderWithClient(<App />);

    await screen.findByRole("dialog", { name: "Connect wizard" });
    expect(wizard.mounts).toBe(1);
    expect(wizard.steps).toEqual(["work"]);

    // What `ConnectWizard.refresh()` does after a successful sign-in.
    vi.mocked(authApi.graphHealth).mockResolvedValue({ state: "ok" } as unknown as GraphHealth);
    await act(() => client.invalidateQueries({ queryKey: keys.graphHealth }));
    await waitFor(() => expect(client.getQueryData(keys.graphHealth)).toEqual({ state: "ok" }));

    expect(screen.getByRole("dialog", { name: "Connect wizard" })).toBeTruthy();
    expect(wizard.mounts).toBe(1);

    // Only the user closes it, and a resolved trigger leaves nothing on disk.
    fireEvent.click(screen.getByText("Close wizard"));
    expect(screen.queryByRole("dialog", { name: "Connect wizard" })).toBeNull();
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissed")).toBeNull();
  });
});

describe("the left nav's task list drives the chat (one chat per task)", () => {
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

  it("opens on the active task's chat, or a draft for it when it has none", async () => {
    const { unmount } = renderApp([session("t-low", "k-low")], "k-low");
    await waitFor(() => expect(lastThread()).toBe("t-low"));
    unmount();

    // Not "the most recent chat": a chat about another task is not this one.
    renderApp([session("t-low", "k-low")], "k-high");
    await waitFor(() => expect(lastChat().focusTaskKey).toBe("k-high"));
    expect(lastThread()).toBeNull();
  });

  it("clicking a task in the nav opens its chat, without remounting the chat view", async () => {
    renderApp([session("t-high", "k-high"), session("t-low", "k-low")], "k-high");
    await waitFor(() => expect(lastThread()).toBe("t-high"));
    const mountsBefore = rec.mounts.count;

    act(() => rec.pane!.onOpenTask("k-low"));

    await waitFor(() => expect(lastThread()).toBe("t-low"));
    expect(lastChat().focusTaskKey).toBe("k-low");
    expect(rec.pane!.activeTaskKey).toBe("k-low");
    // A remount would discard the live tail of whatever is on screen.
    expect(rec.mounts.count).toBe(mountsBefore);
  });

  it("clicking a task with no chat opens a draft for it -- never another task's chat", async () => {
    renderApp([session("t-high", "k-high")], "k-high");
    await waitFor(() => expect(lastThread()).toBe("t-high"));

    act(() => rec.pane!.onOpenTask("k-low"));

    await waitFor(() => expect(lastChat().focusTaskKey).toBe("k-low"));
    expect(lastThread()).toBeNull();
  });

  it("opening a task is navigation: it leaves no 'made the active task' notification", async () => {
    renderApp([], "k-high");
    await waitFor(() => expect(rec.pane).not.toBeNull());

    act(() => rec.pane!.onOpenTask("k-low"));

    await waitFor(() => expect(lastChat().focusTaskKey).toBe("k-low"));
    expect(window.localStorage.getItem("cos.taskSelections")).toBeNull();
  });

  // Review finding: Done in the details card drops the task from
  // the open list, the active task falls back to another one, and the chat
  // the user was in vanished from under them.
  it("keeps the open chat on screen when its task closes from inside it", async () => {
    const { client } = renderApp([session("t-low", "k-low"), session("t-high", "k-high")], "k-low");
    await waitFor(() => expect(lastThread()).toBe("t-low"));

    // What a Done on k-low leads to: the next open-list refetch omits it.
    act(() => client.setQueryData(keys.tasks("open"), [TASKS[1]]));

    await waitFor(() => expect(rec.pane!.activeTaskKey).toBe("k-high"));
    expect(lastThread()).toBe("t-low");

    // Opening a task from the nav is the way on, as usual.
    act(() => rec.pane!.onOpenTask("k-high"));
    await waitFor(() => expect(lastThread()).toBe("t-high"));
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
