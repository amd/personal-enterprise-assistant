// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import type { ReactElement } from "react";
import { render, screen, fireEvent, act, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ChatView } from "./ChatView";
import { api } from "../../lib/api";
import type { ChatReply, ChatSessionDetail } from "../../lib/types";

/**
 * The bug this file exists for, reported from real use: ask something in
 * task A's chat, star another task while it is thinking (which opens a new
 * chat), and the answer to A's question was pasted into the new chat -- A
 * never got it, and the new chat, holding a reply with no question, then
 * read as "nothing said here" and was reused by the next star.
 *
 * `ChatView` and `ChatPanel` are both real here. `ChatView.test.tsx` mocks the
 * panel, which is exactly the seam the bug lived in: the panel appended to the
 * live tail without asking whose tail it now was.
 */
vi.mock("../ResyncButton", () => ({ ResyncButton: () => null }));
vi.mock("../SyncStatusLine", () => ({ SyncStatusLine: () => null }));
vi.mock("../hero/WorkerEndpoints", () => ({ WorkerEndpoints: () => null }));
// The model-readiness wait before a turn (main's #178) is not under test here.
vi.mock("../../lib/modelActivities", () => ({
  waitForVoiceModels: vi.fn(async () => {}),
  waitForModels: vi.fn(async () => {}),
}));

vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      chat: vi.fn(),
      chatSession: vi.fn(),
      chatSessions: vi.fn(),
      createChatSession: vi.fn(),
      tasks: vi.fn(),
      calendarEvents: vi.fn(),
      activity: vi.fn(),
    },
  };
});

function detail(threadId: string, turns: ChatSessionDetail["turns"]): ChatSessionDetail {
  return {
    session: {
      thread_id: threadId,
      title: "",
      title_locked: false,
      task_key: null,
      created_at: "2026-10-07T08:00:00Z",
      updated_at: "2026-10-07T08:00:00Z",
    },
    turns,
    pending_proposals: [],
  } as ChatSessionDetail;
}

let replyGate: (reply: ChatReply) => void;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.tasks).mockResolvedValue([]);
  vi.mocked(api.calendarEvents).mockResolvedValue([]);
  vi.mocked(api.activity).mockResolvedValue([]);
  vi.mocked(api.chatSessions).mockResolvedValue([]);
  vi.mocked(api.chatSession).mockImplementation(async (id: string) => detail(id, []));
  vi.mocked(api.chat).mockImplementation(
    () => new Promise<ChatReply>((resolve) => (replyGate = resolve)),
  );
});

function view(threadId: string | null, taskKey: string | null = null) {
  return (
    <ChatView
      threadId={threadId}
      onThreadStarted={() => {}}
      prefill=""
      onPrefillConsumed={() => {}}
      focusTaskKey={taskKey}
      currentTaskKey={taskKey}
    />
  );
}

describe("a reply goes to the chat that asked", () => {
  it("lands in the asking chat, not in the one the user moved to while it ran", async () => {
    // Not `renderWithClient`: its `gcTime: 0` would drop A's cached (empty)
    // transcript the moment the user left, so returning would refetch whether
    // or not the late reply marked it stale -- and the "it is there when you
    // come back" half below would prove nothing. The app keeps that cache.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = (ui: ReactElement) => <QueryClientProvider client={client}>{ui}</QueryClientProvider>;
    const { rerender } = render(wrap(view("t-a")));

    fireEvent.change(screen.getByPlaceholderText(/Chat about your tasks/), {
      target: { value: "what is this about?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("what is this about?")).toBeTruthy();

    // Star another task mid-turn: `App` opens a new draft.
    rerender(wrap(view(null)));
    await waitFor(() => expect(screen.queryByText("what is this about?")).toBeNull());

    // The server has the turn now, and A's transcript will say so.
    vi.mocked(api.chatSession).mockImplementation(async (id: string) =>
      detail(id, [
        { role: "user", text: "what is this about?", tools_used: [], at: "2026-10-07T09:00:00Z" },
        { role: "assistant", text: "It is about the retry cap.", tools_used: [], at: "2026-10-07T09:00:05Z" },
      ]),
    );
    await act(async () => {
      replyGate({ text: "It is about the retry cap.", thread_id: "t-a", tools_used: [] } as unknown as ChatReply);
    });

    // Not pasted into the new chat, which also stays genuinely empty -- so a
    // later star correctly reuses it rather than treating a stray reply as
    // conversation.
    expect(screen.queryByText("It is about the retry cap.")).toBeNull();
    // And no typing dots left running in a chat that asked nothing.
    expect(document.querySelector(".animate-bounce")).toBeNull();

    // Back in A, the answer is there.
    rerender(wrap(view("t-a")));
    expect(await screen.findByText("It is about the retry cap.")).toBeTruthy();
    expect(screen.getAllByText("what is this about?")).toHaveLength(1);
  });

  // Review finding: coming back to A *before* the reply arrives reopened the
  // same thread id over a tail that had lost the question, so the answer was
  // written under nothing -- and the transcript, never refetched, lost both
  // on the next switch. It also re-enabled the composer mid-turn.
  it("coming back before the reply: the chat stays busy, and the whole exchange replays", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = (ui: ReactElement) => <QueryClientProvider client={client}>{ui}</QueryClientProvider>;
    const { rerender } = render(wrap(view("t-a")));

    fireEvent.change(screen.getByPlaceholderText(/Chat about your tasks/), {
      target: { value: "what is this about?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("what is this about?")).toBeTruthy();

    rerender(wrap(view("t-b")));
    await waitFor(() => expect(screen.queryByText("what is this about?")).toBeNull());
    rerender(wrap(view("t-a")));

    // Still thinking: the dots are back and a second send is held off.
    await waitFor(() => expect(document.querySelector(".animate-bounce")).not.toBeNull());
    fireEvent.change(screen.getByPlaceholderText(/Chat about your tasks/), {
      target: { value: "and another thing" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(api.chat).toHaveBeenCalledTimes(1);

    vi.mocked(api.chatSession).mockImplementation(async (id: string) =>
      detail(id, [
        { role: "user", text: "what is this about?", tools_used: [], at: "2026-10-07T09:00:00Z" },
        { role: "assistant", text: "It is about the retry cap.", tools_used: [], at: "2026-10-07T09:00:05Z" },
      ]),
    );
    await act(async () => {
      replyGate({ text: "It is about the retry cap.", thread_id: "t-a", tools_used: [] } as unknown as ChatReply);
    });

    // Question and answer together, from the server -- not a bare reply.
    expect(await screen.findByText("It is about the retry cap.")).toBeTruthy();
    expect(screen.getAllByText("what is this about?")).toHaveLength(1);
    await waitFor(() => expect(document.querySelector(".animate-bounce")).toBeNull());
  });

  // Review finding: two drafts both have no thread id, so moving from the
  // draft for one task to the draft for another never reset the tail -- and
  // a send still creating its chat then claimed it as if the user had never
  // left, pinning the old task's chat under the new task's star.
  it("moving from one task's draft to another's drops the first draft's send out of sight", async () => {
    let created!: (s: unknown) => void;
    vi.mocked(api.createChatSession).mockImplementation(
      () => new Promise((resolve) => (created = resolve as (s: unknown) => void)) as never,
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = (ui: ReactElement) => <QueryClientProvider client={client}>{ui}</QueryClientProvider>;
    const { rerender } = render(wrap(view(null, "k-a")));

    fireEvent.change(screen.getByPlaceholderText(/Chat about your tasks/), {
      target: { value: "about task A" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("about task A")).toBeTruthy();

    // Star task B, which has no chat either: still a draft, still no thread.
    rerender(wrap(view(null, "k-b")));
    await waitFor(() => expect(screen.queryByText("about task A")).toBeNull());

    await act(async () => {
      created({
        thread_id: "t-a",
        title: "",
        title_locked: false,
        task_key: "k-a",
        created_at: "2026-10-07T08:00:00Z",
        updated_at: "2026-10-07T08:00:00Z",
      });
    });
    // The turn still goes to A's chat, out of sight...
    await waitFor(() => expect(api.chat).toHaveBeenCalledWith("about task A", "t-a", { focusTaskKey: "k-a" }));
    await act(async () => {
      replyGate({ text: "A's answer", thread_id: "t-a", tools_used: [] } as unknown as ChatReply);
    });
    // ...and nothing of it lands in B's draft.
    expect(screen.queryByText("about task A")).toBeNull();
    expect(screen.queryByText("A's answer")).toBeNull();
  });
});
