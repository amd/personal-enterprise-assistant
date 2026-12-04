// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Where a clicked citation goes.
 *
 * The case worth a test is the one that failed silently. `openUrl`'s grant
 * covers mailto, tel, http and https; a `file://` link to an indexed document
 * was refused with nothing on screen, so the user saw a link, clicked it, and
 * concluded the app was broken. Nothing in the type system distinguishes the
 * two -- both are strings on an anchor -- so only a test keeps them apart.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

const openUrl = vi.fn();
const invoke = vi.fn();

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl }));
vi.mock("@tauri-apps/api/core", () => ({ invoke }));

const { follow, Markdown } = await import("./Markdown");

beforeEach(() => {
  openUrl.mockReset();
  invoke.mockReset();
  invoke.mockResolvedValue(undefined);
});

describe("rendering a citation", () => {
  const HREF = "file:///C:/Users/me/OneDrive/Deck.pptx";

  it("keeps a file:// href on the anchor", () => {
    // The bug this file exists for, and the one the handler tests below
    // could not see. react-markdown sanitises every URL through an allowlist
    // of `https?|ircs?|mailto|xmpp`; `file:` was replaced with the empty
    // string, and an empty href resolves against the page -- so the citation
    // rendered, did nothing when clicked, and copied as the dev server's URL.
    render(<Markdown text={`See [the deck](${HREF}).`} />);
    expect(screen.getByRole("link").getAttribute("href")).toBe(HREF);
  });

  it("still refuses a javascript: href", () => {
    // The protocol that actually matters: this markdown is written by a model
    // from text it read, so widening the allowlist must widen it by exactly
    // one scheme.
    render(<Markdown text="[tap](javascript:alert(1))" />);
    // Queried by text, not by role: an anchor stripped to an empty href is
    // no longer a link to the accessibility tree, which is itself the point.
    expect(screen.getByText("tap").getAttribute("href")).toBe("");
  });

  it("leaves a web link alone", () => {
    render(<Markdown text="[thread](https://example.com/x)" />);
    expect(screen.getByRole("link").getAttribute("href")).toBe("https://example.com/x");
  });
});

describe("follow", () => {
  it("sends a web link to the browser", async () => {
    await follow("https://example.com/thread");
    expect(openUrl).toHaveBeenCalledWith("https://example.com/thread");
    expect(invoke).not.toHaveBeenCalled();
  });

  it("sends a mail link to the browser", async () => {
    // Outlook and Teams citations are the existing behaviour and must not
    // change: this is the half that already worked.
    await follow("mailto:someone@example.com");
    expect(openUrl).toHaveBeenCalledOnce();
    expect(invoke).not.toHaveBeenCalled();
  });

  it("reveals a document rather than opening it", async () => {
    await follow("file:///C:/Users/me/OneDrive/Deck.pptx");
    expect(invoke).toHaveBeenCalledWith("reveal_document", {
      url: "file:///C:/Users/me/OneDrive/Deck.pptx",
    });
    // The point of the split: a local path must never reach `openUrl`, whose
    // job is to hand things to the shell's "open" verb.
    expect(openUrl).not.toHaveBeenCalled();
  });

  it("matches the scheme case-insensitively", async () => {
    // The href is written by a model, so its capitalisation is not ours to
    // assume. `FILE://` reaching `openUrl` would be refused silently, which
    // is the exact bug this replaces.
    await follow("FILE:///C:/Users/me/Deck.pptx");
    expect(invoke).toHaveBeenCalledOnce();
    expect(openUrl).not.toHaveBeenCalled();
  });

  it("says so when a reveal is refused", async () => {
    // A rejected path -- hallucinated, or outside every watched folder --
    // must surface. Swallowing it here would restore the silent nothing.
    const alert = vi.spyOn(window, "alert").mockImplementation(() => {});
    invoke.mockRejectedValue("not inside a folder you chose to index");

    await follow("file:///C:/Windows/System32/calc.exe");

    expect(alert).toHaveBeenCalledWith("not inside a folder you chose to index");
    alert.mockRestore();
  });
});
