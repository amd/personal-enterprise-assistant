// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { ChatExchangeEntry } from "./ChatExchangeEntry";
import type { ChatMessage } from "../../lib/types";

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

function bubble(reply: Partial<ChatMessage> = {}) {
  return render(<ChatExchangeEntry exchange={{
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
