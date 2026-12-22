// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { useState } from "react";
import { screen, fireEvent, act } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { ChatPanel } from "./ChatPanel";
import { api, ApiError } from "../lib/api";
import type { ChatMessage, ChatReply, ChatSessionDetail } from "../lib/types";
import { DICTATION_ACTION } from "../lib/voiceEvents";
import { waitForModels, waitForVoiceModels } from "../lib/modelActivities";
import { useVoiceConfig } from "../hooks/useApi";

const recording = vi.hoisted(() => ({
  start: vi.fn(),
  stop: vi.fn(),
  discard: vi.fn(),
  take: vi.fn(() => new Blob(["speech"])),
}));
vi.mock("../lib/dictation", () => ({
  Recorder: class {
    start = recording.start;
    stop = recording.stop;
    discard = recording.discard;
    take = recording.take;
  },
}));
vi.mock("../lib/modelActivities", () => ({
  waitForVoiceModels: vi.fn(async () => {}),
  waitForModels: vi.fn(async () => {}),
}));
vi.mock("../hooks/useApi", async (importOriginal) => ({
  ...await importOriginal<typeof import("../hooks/useApi")>(),
  useVoiceConfig: vi.fn(),
}));

// Stubbed at the api layer rather than at the hooks, so the panel's own call
// into `api.chat` -- the thing under test -- stays real wiring.
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      chat: vi.fn(),
      chatSession: vi.fn(),
      createChatSession: vi.fn(),
      transcribe: vi.fn(),
    },
  };
});

const chat = vi.mocked(api.chat);

/**
 * The panel is what turns a starred task into a field on the request.
 *
 * It does not choose the task and it does not decide what `null` means on the
 * wire -- it is handed a key and must pass that key, unaltered, to every turn
 * it sends. Pinning it here is what makes "starring a task changes the next
 * question" true without a reload: the key arrives as a prop, so a re-render
 * is all it takes, and a panel that read it once at mount would pass this
 * file's first test and fail the user.
 */
const REPLY = {
  text: "sure",
  thread_id: "t1",
  tools_used: [],
} as unknown as ChatReply;

/**
 * The lifted state `ChatView` owns since #112, held here so the panel is
 * driven the way its real parent drives it. Writing the setters as no-ops
 * would let a turn that never appended anything still pass.
 */
function Harness({
  focusTaskKey,
  threadId = "t1",
  onThreadStarted = () => {},
  onFocusSent = () => {},
}: {
  focusTaskKey: string | null;
  threadId?: string | null;
  onThreadStarted?: (id: string) => void;
  onFocusSent?: () => void;
}) {
  const [live, setLive] = useState<ChatMessage[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <ChatPanel
      threadId={threadId}
      onThreadStarted={onThreadStarted}
      onThreadClaimed={() => {}}
      prefill=""
      onPrefillConsumed={() => {}}
      focusTaskKey={focusTaskKey}
      onFocusSent={onFocusSent}
      live={live}
      setLive={setLive}
      sending={sending}
      setSending={setSending}
      error={error}
      setError={setError}
      onSent={() => {}}
      claimTail={() => 0}
      ownsTail={() => true}
    />
  );
}

function renderPanel(focusTaskKey: string | null) {
  return renderWithClient(<Harness focusTaskKey={focusTaskKey} />);
}

it("uses only the normal chat composer, with no separate public web prompt", () => {
  renderPanel(null);
  expect(screen.queryByRole("region", { name: "Public web search" })).toBeNull();
  expect(screen.queryByRole("textbox", { name: "Public web query" })).toBeNull();
  expect(screen.getAllByRole("textbox")).toHaveLength(1);
});

it("keeps line breaks in the draft and sends only on plain Enter", async () => {
  chat.mockResolvedValue(REPLY);
  renderPanel(null);
  const draft = screen.getByRole("textbox");
  fireEvent.change(draft, { target: { value: "First line" } });
  expect(fireEvent.keyDown(draft, { key: "Enter", shiftKey: true })).toBe(true);
  fireEvent.change(draft, { target: { value: "First line\nSecond line" } });
  fireEvent.keyDown(draft, { key: "Enter", isComposing: true });
  expect(chat).not.toHaveBeenCalled();
  await act(async () => { fireEvent.keyDown(draft, { key: "Enter" }); });
  expect(chat).toHaveBeenCalledExactlyOnceWith("First line\nSecond line", "t1", { focusTaskKey: null });
});

it("carries the recorded web outcome on the live assistant reply", async () => {
  chat.mockResolvedValue({ ...REPLY, web_search_status: "completed" } as ChatReply);
  const setLive = vi.fn();
  renderWithClient(<ChatPanel
    threadId="t1" onThreadStarted={vi.fn()} onThreadClaimed={vi.fn()}
    prefill="" onPrefillConsumed={vi.fn()} focusTaskKey={null}
    live={[]} setLive={setLive} sending={false} setSending={vi.fn()}
    error={null} setError={vi.fn()} onSent={vi.fn()}
    claimTail={() => 1} ownsTail={() => true}
  />);
  await sendMessage("Find the official Lemonade website");
  const messages = setLive.mock.calls.reduce((all: ChatMessage[], [update]) => update(all), []);
  expect(messages.find((message: ChatMessage) => message.role === "assistant")?.webSearchStatus).toBe("completed");
});

async function sendMessage(text: string) {
  fireEvent.change(screen.getByPlaceholderText(/Chat about your tasks/), {
    target: { value: text },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await act(async () => {});
}

/** A parent that can re-star without remounting the panel. */
function Restarrable() {
  const [key, setKey] = useState("k1");
  return (
    <>
      <button onClick={() => setKey("k2")}>star k2</button>
      <Harness focusTaskKey={key} />
    </>
  );
}

function OneTurnFocus() {
  const [key, setKey] = useState<string | null>("k1");
  return <Harness focusTaskKey={key} onFocusSent={() => setKey(null)} />;
}

beforeEach(() => {
  // jsdom implements no scrolling at all, and the panel scrolls its transcript
  // to the bottom on every new message -- so without this the assertion fails
  // on the environment rather than on the behaviour.
  Element.prototype.scrollTo = () => {};
  vi.clearAllMocks();
  vi.mocked(useVoiceConfig).mockReturnValue({
    data: { enabled: true },
  } as ReturnType<typeof useVoiceConfig>);
  vi.mocked(waitForModels).mockReset().mockResolvedValue(undefined);
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  recording.start.mockResolvedValue(undefined);
  vi.mocked(api.transcribe).mockResolvedValue({ text: "Dictated.", transcript: "dictated", ms: 10 });
  chat.mockResolvedValue(REPLY);
  vi.mocked(api.chatSession).mockResolvedValue({
    turns: [],
    pending_proposals: [],
  } as unknown as ChatSessionDetail);
});

describe("dictation in the editable draft", () => {

  it("loads dictation settings quietly while typed chat remains usable", async () => {
    vi.mocked(useVoiceConfig).mockReturnValue({
      data: undefined, error: null, isPending: true,
    } as ReturnType<typeof useVoiceConfig>);
    renderPanel(null);
    expect(screen.queryByText(/Loading dictation settings/)).toBeNull();
    const microphone = screen.getByRole("button", { name: "Dictation unavailable" });
    expect((microphone as HTMLButtonElement).disabled).toBe(true);
    expect(microphone.title).toContain("Loading dictation settings");
    await sendMessage("Show my tasks");
    expect(chat).toHaveBeenCalled();
  });
  async function start() {
    fireEvent.click(screen.getByRole("button", { name: "Start dictation" }));
    await act(async () => {});
  }
  function input() {
    return screen.getByPlaceholderText(/Chat about your tasks/) as HTMLTextAreaElement;
  }

  it("does not prepare or capture through either action when dictation is disabled", async () => {
    vi.mocked(useVoiceConfig).mockReturnValue({
      data: { enabled: false },
    } as ReturnType<typeof useVoiceConfig>);
    renderPanel(null);
    const microphone = screen.getByRole("button", { name: "Dictation disabled" }) as HTMLButtonElement;
    expect(microphone.disabled).toBe(true);
    expect(screen.getByText("Dictation is disabled in Settings.")).toBeDefined();
    fireEvent.click(microphone);
    act(() => { window.dispatchEvent(new Event(DICTATION_ACTION)); });
    await act(async () => {});
    expect(waitForVoiceModels).not.toHaveBeenCalled();
    expect(recording.start).not.toHaveBeenCalled();
  });

  it("inserts into an unsent draft and creates neither a turn nor a session", async () => {
    renderWithClient(<Harness focusTaskKey={null} threadId={null} />);
    fireEvent.change(input(), { target: { value: "Before  after" } });
    input().setSelectionRange(7, 7);
    await start();
    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    await act(async () => {});
    expect(input().value).toBe("Before Dictated. after");
    expect(input().selectionStart).toBe(16);
    expect(chat).not.toHaveBeenCalled();
    expect(api.createChatSession).not.toHaveBeenCalled();
    expect(api.transcribe).toHaveBeenCalledOnce();
  });

  it("preserves edits and uses the current selection when transcription finishes", async () => {
    let finish!: (value: { text: string; transcript: string; ms: number }) => void;
    vi.mocked(api.transcribe).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    renderPanel(null);
    fireEvent.change(input(), { target: { value: "Original" } });
    await start();
    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    fireEvent.change(input(), { target: { value: "Edited replacement suffix" } });
    input().setSelectionRange(7, 18);
    await act(async () => { finish({ text: "Dictated.", transcript: "dictated", ms: 10 }); });
    expect(input().value).toBe("Edited Dictated. suffix");
    expect(chat).not.toHaveBeenCalled();
  });

  it("does not leave a stale caret update when the selected text already matches", async () => {
    renderPanel(null);
    fireEvent.change(input(), { target: { value: "Dictated." } });
    input().setSelectionRange(0, 9);
    await start();
    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    await act(async () => {});
    expect(input().selectionStart).toBe(9);
    fireEvent.change(input(), { target: { value: "Dictated.!" } });
    expect(input().selectionStart).toBe(10);
  });

  it("uses the same action for the shortcut and blocks Enter while capture/transcription are busy", async () => {
    let finish!: (value: { text: string; transcript: string; ms: number }) => void;
    vi.mocked(api.transcribe).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    renderPanel(null);
    fireEvent.change(input(), { target: { value: "Do not send" } });
    act(() => { window.dispatchEvent(new Event(DICTATION_ACTION)); });
    await act(async () => {});
    fireEvent.keyDown(input(), { key: "Enter" });
    act(() => { window.dispatchEvent(new Event(DICTATION_ACTION)); });
    fireEvent.keyDown(input(), { key: "Enter" });
    act(() => { window.dispatchEvent(new Event(DICTATION_ACTION)); });
    expect(api.transcribe).toHaveBeenCalledOnce();
    expect(chat).not.toHaveBeenCalled();
    await act(async () => { finish({ text: "Done.", transcript: "done", ms: 10 }); });
    fireEvent.keyDown(input(), { key: "Enter" });
    await act(async () => {});
    expect(chat).toHaveBeenCalledOnce();
  });

  it("blocks Enter in the same event batch as a microphone activation", async () => {
    renderPanel(null);
    fireEvent.change(input(), { target: { value: "Keep unsent" } });
    act(() => {
      window.dispatchEvent(new Event(DICTATION_ACTION));
      fireEvent.keyDown(input(), { key: "Enter" });
    });
    await act(async () => {});
    expect(waitForModels).not.toHaveBeenCalled();
    expect(chat).not.toHaveBeenCalled();
    expect(input().value).toBe("Keep unsent");
  });

  it("Escape discards capture without uploading or modifying the draft", async () => {
    renderPanel(null);
    fireEvent.change(input(), { target: { value: "Keep me" } });
    await start();
    fireEvent.keyDown(input(), { key: "Escape" });
    expect(recording.discard).toHaveBeenCalled();
    expect(api.transcribe).not.toHaveBeenCalled();
    expect(input().value).toBe("Keep me");
  });

  it("does not deliver into a newly selected chat", async () => {
    let finish!: (value: { text: string; transcript: string; ms: number }) => void;
    vi.mocked(api.transcribe).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    function Switchable() {
      const [thread, setThread] = useState("one");
      return <><button onClick={() => setThread("two")}>Switch chat</button><Harness focusTaskKey={null} threadId={thread} /></>;
    }
    renderWithClient(<Switchable />);
    fireEvent.change(input(), { target: { value: "Keep draft" } });
    await start();
    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    fireEvent.click(screen.getByRole("button", { name: "Switch chat" }));
    await act(async () => { finish({ text: "Wrong chat", transcript: "wrong chat", ms: 10 }); });
    expect(input().value).toBe("Keep draft");
    expect(chat).not.toHaveBeenCalled();
  });

  it("preserves a failed draft and offers retry using the same recording", async () => {
    vi.mocked(api.transcribe).mockRejectedValueOnce(new Error("Speech service unavailable"));
    renderPanel(null);
    fireEvent.change(input(), { target: { value: "Keep draft" } });
    input().setSelectionRange(10, 10);
    await start();
    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    await act(async () => {});
    expect(screen.getByRole("alert").textContent).toContain("Speech service unavailable");
    expect(input().value).toBe("Keep draft");
    fireEvent.click(screen.getByRole("button", { name: "Retry transcription" }));
    await act(async () => {});
    expect(input().value).toBe("Keep draftDictated.");
    expect(recording.start).toHaveBeenCalledOnce();
    expect(api.transcribe).toHaveBeenCalledTimes(2);
    expect(chat).not.toHaveBeenCalled();
  });
});

describe("the starred task on a chat turn", () => {
  it("creates an unbound session before sending its first focused turn", async () => {
    const pinned = vi.fn();
    chat.mockResolvedValueOnce({ ...REPLY, thread_id: "t-new" } as ChatReply);
    vi.mocked(api.createChatSession).mockResolvedValue({
      thread_id: "t-new",
      title: "",
      title_locked: false,
      task_key: null,
      created_at: "2026-10-07T08:00:00Z",
      updated_at: "2026-10-07T08:00:00Z",
    });
    renderWithClient(<Harness focusTaskKey="k9" threadId={null} onThreadStarted={pinned} />);
    await sendMessage("what is this about");

    expect(api.createChatSession).toHaveBeenCalledWith("");
    expect(vi.mocked(api.createChatSession).mock.invocationCallOrder[0]).toBeLessThan(
      chat.mock.invocationCallOrder[0],
    );
    expect(chat).toHaveBeenCalledWith("what is this about", "t-new", { focusTaskKey: "k9" });
    expect(pinned).toHaveBeenCalledWith("t-new");
  });

  it("keeps an unbound chat when the focused task has closed", async () => {
    vi.mocked(api.createChatSession).mockResolvedValueOnce({
      thread_id: "t-new",
      title: "",
      title_locked: false,
      task_key: null,
      created_at: "2026-10-07T08:00:00Z",
      updated_at: "2026-10-07T08:00:00Z",
    });
    chat.mockRejectedValueOnce(
      new ApiError(422, "No open task with that key."),
    );
    renderWithClient(<Harness focusTaskKey="k-gone" threadId={null} />);
    await sendMessage("still worth asking");

    expect(api.createChatSession).toHaveBeenCalledTimes(1);
    expect(chat).toHaveBeenCalledWith("still worth asking", "t-new", { focusTaskKey: "k-gone" });
    expect(await screen.findByText(/No open task with that key/i)).toBeTruthy();
  });

  it("waits for shared chat prerequisites before sending the explicit turn", async () => {
    let ready!: () => void;
    const pending = new Promise<void>((resolve) => { ready = resolve; });
    vi.mocked(waitForModels).mockImplementation((_purpose, waiting) => {
      waiting("Waiting for Qwen3-4B-Instruct-2507-GGUF");
      return pending;
    });
    renderPanel(null);
    await sendMessage("wait for the model");
    expect(chat).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toBe("Waiting for Qwen3-4B-Instruct-2507-GGUF");
    expect((screen.getByPlaceholderText(/Chat about your tasks/) as HTMLTextAreaElement).value).toBe("wait for the model");
    expect(waitForModels).toHaveBeenCalledWith("chat", expect.any(Function), expect.any(AbortSignal));
    await act(async () => { ready(); });
    expect(chat).toHaveBeenCalledExactlyOnceWith("wait for the model", "t1", { focusTaskKey: null });
  });

  it("preserves the draft and reports preparation failures without creating a turn/session", async () => {
    vi.mocked(waitForModels).mockRejectedValue(new Error("Qwen3 model failed to load. Retry preparation."));
    renderWithClient(<Harness focusTaskKey={null} threadId={null} />);
    await sendMessage("keep this unsent draft");
    expect((screen.getByPlaceholderText(/Chat about your tasks/) as HTMLTextAreaElement).value).toBe("keep this unsent draft");
    expect(screen.getByRole("alert").textContent).toContain("Qwen3 model failed to load. Retry preparation.");
    expect(api.createChatSession).not.toHaveBeenCalled();
    expect(chat).not.toHaveBeenCalled();
  });

  it("keeps an unsent draft when model status stays unavailable", async () => {
    vi.mocked(waitForModels).mockRejectedValueOnce(
      new Error("Model status is temporarily unavailable. Check that Lemonade is running, then try again."),
    );
    renderWithClient(<Harness focusTaskKey={null} threadId={null} />);
    await sendMessage("keep this while Lemonade recovers");

    expect((screen.getByPlaceholderText(/Chat about your tasks/) as HTMLTextAreaElement).value)
      .toBe("keep this while Lemonade recovers");
    expect(screen.getByRole("alert").textContent)
      .toContain("Model status is temporarily unavailable. Check that Lemonade is running, then try again.");
    expect(api.createChatSession).not.toHaveBeenCalled();
    expect(chat).not.toHaveBeenCalled();
  });

  it("detaches a pending chat prerequisite wait when the composer unmounts", async () => {
    let ready!: () => void;
    vi.mocked(waitForModels).mockReturnValue(new Promise((resolve) => { ready = resolve; }));
    const { unmount } = renderPanel(null);
    await sendMessage("do not send after navigation");
    const signal = vi.mocked(waitForModels).mock.calls[0][2];
    unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => { ready(); });
    expect(chat).not.toHaveBeenCalled();
    expect(api.createChatSession).not.toHaveBeenCalled();
  });

  it("is passed to api.chat alongside the message", async () => {
    renderPanel("k9");
    await sendMessage("what is this about");

    expect(chat).toHaveBeenCalledWith("what is this about", "t1", {
      focusTaskKey: "k9",
    });
  });

  it("sends an explicit task focus only once", async () => {
    renderWithClient(<OneTurnFocus />);

    await sendMessage("focus this task");
    await sendMessage("then complete it");

    expect(chat).toHaveBeenNthCalledWith(1, "focus this task", "t1", {
      focusTaskKey: "k1",
    });
    expect(chat).toHaveBeenNthCalledWith(2, "then complete it", "t1", {
      focusTaskKey: null,
    });
  });

  it("is passed through as null when nothing is starred", async () => {
    // `api.ts` is where null becomes "", and it is asserted there. The panel's
    // job is only not to invent a value of its own.
    renderPanel(null);
    await sendMessage("hello");

    expect(chat).toHaveBeenCalledWith("hello", "t1", { focusTaskKey: null });
  });

  it("uses the key it has at send time, not the one it mounted with", async () => {
    // The whole point of lifting the hook: starring a different task changes
    // the next question with no reload.
    //
    // Driven by a parent that re-renders rather than by `rerender()`, because
    // `renderWithClient` wraps the tree in its provider and re-rendering the
    // bare element would drop it.
    renderWithClient(<Restarrable />);
    fireEvent.click(screen.getByRole("button", { name: "star k2" }));
    await sendMessage("and this one");

    expect(chat).toHaveBeenCalledWith("and this one", "t1", {
      focusTaskKey: "k2",
    });
  });
});
