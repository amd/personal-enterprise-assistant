// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { ChatView } from "./ChatView";
import { renderWithClient } from "../../test/renderWithClient";
import { setDemoMode } from "../../hooks/useDemoMode";
import { keys } from "../../hooks/useApi";
import { api } from "../../lib/api";
import type { ChatReply, TaskRow } from "../../lib/types";

const rec = vi.hoisted(() => ({ focusTaskKeys: [] as Array<string | null> }));

vi.mock("../ChatPanel", () => ({
  ChatPanel: (props: {
    focusTaskKey: string | null;
    live: Array<{ id: string; role: "user" | "assistant"; text: string }>;
    setLive: (update: (previous: Array<{ id: string; role: "user" | "assistant"; text: string }>) => Array<{ id: string; role: "user" | "assistant"; text: string }>) => void;
    setSending: (sending: boolean) => void;
  }) => {
    rec.focusTaskKeys.push(props.focusTaskKey);
    return (
      <input
        placeholder="fake-composer"
        onKeyDown={(event) => {
          if (event.key !== "Enter") return;
          const text = (event.target as HTMLInputElement).value;
          props.setLive((previous) => [...previous, { id: "live-user", role: "user", text }]);
          props.setSending(true);
          void api.chat(text, "t1", { focusTaskKey: props.focusTaskKey }).then((reply) => {
            props.setLive((previous) => [...previous, { id: "live-assistant", role: "assistant", text: reply.text }]);
          }).finally(() => props.setSending(false));
        }}
      />
    );
  },
}));

vi.mock("../ResyncButton", () => ({ ResyncButton: () => <button type="button">Sync</button> }));
vi.mock("../SyncStatusLine", () => ({ SyncStatusLine: () => <span>Sync status</span> }));
vi.mock("../hero/WorkerEndpoints", () => ({
  WorkerEndpoints: () => <section aria-label="Worker Endpoints" />,
}));
vi.mock("../../lib/projects", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/projects")>();
  return { ...actual, listProjects: vi.fn(() => new Promise(() => {})) };
});
vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      chat: vi.fn(),
      chatSession: vi.fn(),
      task: vi.fn(() => new Promise(() => {})),
      tasks: vi.fn(),
    },
  };
});

function task(key: string, title: string): TaskRow {
  return {
    task_key: key,
    priority: 90,
    status: "open",
    intent: "reply",
    title,
    context: null,
    detail: "",
    rank_rationale: "",
  } as unknown as TaskRow;
}

const TASKS = [task("k-high", "High Priority Task"), task("k-low", "Low Priority Task")];

function session(taskKey: string | null = null) {
  return {
    session: {
      thread_id: "t1",
      title: "",
      title_locked: false,
      task_key: taskKey,
      created_at: "2026-10-07T08:00:00Z",
      updated_at: "2026-10-07T08:00:00Z",
    },
    turns: [],
    pending_proposals: [],
  } as Awaited<ReturnType<typeof api.chatSession>>;
}

function renderView(
  currentTaskKey: string | null = null,
  options: { threadId?: string | null; focusTaskKey?: string | null } = {},
) {
  return renderWithClient(
    <ChatView
      threadId={options.threadId === undefined ? "t1" : options.threadId}
      onThreadStarted={() => {}}
      prefill=""
      onPrefillConsumed={() => {}}
      focusTaskKey={options.focusTaskKey ?? null}
      currentTaskKey={currentTaskKey}
      currentTask={TASKS.find((task) => task.task_key === currentTaskKey)}
    />,
    [[keys.tasks("open"), TASKS]],
  );
}

beforeEach(() => {
  rec.focusTaskKeys.length = 0;
  setDemoMode(false);
  vi.clearAllMocks();
  vi.mocked(api.tasks).mockResolvedValue(TASKS);
  vi.mocked(api.chatSession).mockResolvedValue(session());
  vi.mocked(api.chat).mockResolvedValue({ text: "general kenobi", thread_id: "t1", tools_used: [] } as unknown as ChatReply);
});

describe("ChatView", () => {
  it("keeps sync controls in compact chrome outside the transcript", () => {
    const { container } = renderView();

    expect(screen.getByRole("button", { name: "Sync" })).toBeTruthy();
    expect(screen.getByText("Sync status")).toBeTruthy();
    const panes = Array.from(container.firstElementChild!.children).map((child) => child.getAttribute("data-pane"));
    expect(panes).toEqual(["chrome", "stream", "chrome"]);
  });

  it("shows details only for a task explicitly selected in this session", async () => {
    vi.mocked(api.chatSession).mockResolvedValue(session("k-high"));
    renderView();

    await waitFor(() => expect(api.chatSession).toHaveBeenCalled());
    expect(screen.queryByRole("region", { name: "Active task" })).toBeNull();
  });

  it("puts an explicitly selected task before the conversation", async () => {
    const { container } = renderView("k-high");

    const details = await screen.findByRole("region", { name: "Active task" });
    expect(details.textContent).toContain("High Priority Task");
    expect(details.closest("[data-pane]")?.getAttribute("data-pane")).toBe("task");
    expect(Array.from(container.firstElementChild!.children, child => child.getAttribute("data-pane")))
      .toEqual(["chrome", "task", "stream", "chrome"]);
  });

  it("keeps the explicit task card in the opt-in demo layout", async () => {
    setDemoMode(true);
    try {
      renderView("k-low");

      expect(await screen.findByRole("region", { name: "Worker Endpoints" })).toBeTruthy();
      expect((await screen.findByRole("region", { name: "Active task" })).textContent).toContain("Low Priority Task");
    } finally {
      setDemoMode(false);
    }
  });

  it("forwards a one-turn focus hint unchanged to the composer", () => {
    renderView(null, { focusTaskKey: "k-low" });

    expect(rec.focusTaskKeys.at(-1)).toBe("k-low");
  });

  it("shows an optimistic message once while a turn is in flight", async () => {
    let resolve!: (reply: ChatReply) => void;
    vi.mocked(api.chat).mockReturnValue(new Promise<ChatReply>((done) => { resolve = done; }));
    renderView();

    const input = screen.getByPlaceholderText("fake-composer");
    fireEvent.change(input, { target: { value: "hello there" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByText("hello there")).toBeTruthy();

    resolve({ text: "general kenobi", thread_id: "t1", tools_used: [] } as unknown as ChatReply);
    expect(await screen.findByText("general kenobi")).toBeTruthy();
    expect(screen.getAllByText("hello there")).toHaveLength(1);
  });
});
