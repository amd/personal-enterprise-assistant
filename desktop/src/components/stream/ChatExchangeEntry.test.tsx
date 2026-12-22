// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { ChatExchangeEntry } from "./ChatExchangeEntry";
import { renderWithClient } from "../../test/renderWithClient";
import { api } from "../../lib/api";
import type { ChatMessage, ChatProposal, Proposal } from "../../lib/types";

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

function bubble(reply: Partial<ChatMessage> = {}) {
  return renderWithClient(<ChatExchangeEntry exchange={{
    prompt: { id: "q", role: "user", text: "Find the official Lemonade website" },
    replies: [{ id: "a", role: "assistant", text: "[Official site](https://lemonade-server.ai/)", ...reply }],
  }} />);
}

describe("automatic web search in a normal chat answer", () => {
  it("shows a completed-search status and ordinary clickable citations without another prompt", () => {
    bubble({ toolsUsed: ["search_public_web"], webSearchStatus: "completed" });
    expect(screen.getByText("Searched the web")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Official site" }).getAttribute("href")).toBe("https://lemonade-server.ai/");
    expect(screen.queryByText("search_public_web")).toBeNull();
    expect(screen.queryAllByRole("textbox")).toHaveLength(0);
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("shows an unavailable warning without a success checkmark or raw tool label", () => {
    const { container } = bubble({ toolsUsed: ["search_public_web"], webSearchStatus: "unavailable" });
    expect(screen.getByText("Web search unavailable")).toBeTruthy();
    expect(screen.queryByText("Searched the web")).toBeNull();
    expect(screen.queryByText("search_public_web")).toBeNull();
    expect(container.querySelectorAll("svg")).toHaveLength(1);
  });

  it("does not imply successful search for legacy tool names without a recorded outcome", () => {
    const { container } = bubble({ toolsUsed: ["search_public_web"] });
    expect(screen.queryByText("Searched the web")).toBeNull();
    expect(screen.queryByText("search_public_web")).toBeNull();
    expect(container.querySelectorAll("svg")).toHaveLength(0);
  });

  it("keeps ordinary local-tool attribution separate from a failed web search", () => {
    bubble({ toolsUsed: ["search_items", "search_public_web"], webSearchStatus: "unavailable" });
    expect(screen.getByText("searched your items")).toBeTruthy();
    expect(screen.getByText("Web search unavailable")).toBeTruthy();
    expect(screen.queryByText(/search_public_web/)).toBeNull();
  });
});

describe("calendar decisions in chat", () => {
  afterEach(() => { vi.restoreAllMocks(); });
  const card: ChatProposal = {
    action: "create", proposal_id: "sample", text: "Example",
    preview: { action: "create", headline: "Work block", lines: [], notifies: [], warnings: [] },
  };

  function setup(status: Proposal["status"] = "pending") {
    const current = { ...card, status } as Proposal;
    vi.spyOn(api, "proposal").mockImplementation(async () => ({ ...current }));
    const approve = vi.spyOn(api, "approve").mockImplementation(async () => {
      current.status = "approved";
      return { ...current };
    });
    const apply = vi.spyOn(api, "apply").mockImplementation(async () => {
      current.status = "applied";
      return { ...current };
    });
    const reject = vi.spyOn(api, "reject").mockImplementation(async () => {
      current.status = "rejected";
      return { ...current };
    });
    bubble({ proposals: [card] });
    return { approve, apply, reject };
  }

  it("waits for a click and records approval before applying the displayed proposal", async () => {
    const { approve, apply, reject } = setup();
    const button = await screen.findByRole("button", { name: "Approve" });
    expect(approve).not.toHaveBeenCalled();
    expect(apply).not.toHaveBeenCalled();
    fireEvent.click(button);
    await screen.findByText("Applied to calendar");
    expect(approve).toHaveBeenCalledWith("sample");
    expect(apply).toHaveBeenCalledWith("sample");
    expect(approve.mock.invocationCallOrder[0]).toBeLessThan(apply.mock.invocationCallOrder[0]);
    expect(reject).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("rejects without applying", async () => {
    const { reject, approve, apply } = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    await screen.findByText("Rejected");
    expect(reject).toHaveBeenCalledWith("sample");
    expect(approve).not.toHaveBeenCalled();
    expect(apply).not.toHaveBeenCalled();
  });

  it("never approves a stale card", async () => {
    setup("expired");
    await screen.findByText("Expired");
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("shows an approval error without applying", async () => {
    const { approve, apply } = setup();
    approve.mockRejectedValueOnce(new Error("Approval unavailable"));
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByText(/Approval unavailable/)).toBeTruthy());
    expect(apply).not.toHaveBeenCalled();
  });
});
