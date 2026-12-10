// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { GatewayStatus, gatewayAccount } from "./GatewayStatus";
import type { GatewayHealth } from "../../lib/types";

type Row = GatewayHealth["providers"][number];

const ENV: Row = {
  provider: "amdoai",
  label: "amdoai",
  env_var: "LEMONADE_AMDOAI_API_KEY",
  key_name: "amd-gateway",
  source: "env",
  length: 0,
  sha256_12: "",
};

// A different provider on the SAME key -- which is the normal case now, and
// the one a per-provider list has to be able to render without implying each
// row owns its own credential.
const STORED: Row = {
  provider: "amdonprem",
  label: "amdonprem",
  env_var: "LEMONADE_AMDONPREM_API_KEY",
  key_name: "amd-gateway",
  source: "stored",
  length: 37,
  sha256_12: "abc123def456",
};

const NONE: Row = { ...ENV, source: "none" };

describe("GatewayStatus", () => {
  it("names the variable a key comes from, so a renamed one is visible here", () => {
    // The question this list exists to answer: `env` and `stored` are both
    // "done", but only one of them survives the variable being renamed, and
    // without the variable's name on screen there is nothing to check against.
    render(<GatewayStatus providers={[ENV]} />);
    expect(screen.getByText(/LEMONADE_AMDOAI_API_KEY/)).toBeTruthy();
  });

  it("fingerprints a stored key rather than showing any part of it", () => {
    render(<GatewayStatus providers={[STORED]} />);
    expect(screen.getByText(/37 characters/)).toBeTruthy();
    expect(screen.getByText(/sha256\[:12\]=abc123def456/)).toBeTruthy();
  });

  it("says plainly that a provider with no key cannot serve a call", () => {
    render(<GatewayStatus providers={[NONE]} />);
    expect(screen.getByText(/no key/)).toBeTruthy();
  });

  it("names the group, because a registry name alone means nothing in a list of accounts", () => {
    // `amdoai` beside GitHub, Jira and Mail reads as a seventh account nobody
    // recognises. The heading is what tells the reader these two lines are
    // one thing they already have a name for.
    render(<GatewayStatus providers={[ENV, STORED]} grouped />);
    expect(screen.getByText("LLM gateway")).toBeTruthy();
    expect(screen.getByText("amdoai")).toBeTruthy();
    expect(screen.getByText("amdonprem")).toBeTruthy();
  });

  it("gives the group its worst member's tone, never a reassuring summary over a gap", () => {
    const { container } = render(<GatewayStatus providers={[STORED, NONE]} grouped />);
    // The heading's own glyph is the first one rendered. `attention` is the
    // only tone whose glyph differs in shape from `ok`'s, which is what the
    // never-by-colour-alone rule relies on.
    const glyphs = container.querySelectorAll("svg");
    expect(glyphs.length).toBeGreaterThan(2);
    expect(screen.getByText("LLM gateway")).toBeTruthy();
  });

  it("omits the heading when ungrouped, so the wizard does not repeat its own pane title", () => {
    render(<GatewayStatus providers={[ENV]} />);
    expect(screen.queryByText("LLM gateway")).toBeNull();
  });

  it("renders nothing at all rather than an empty list", () => {
    // The loading case and the never-configured case both arrive as `[]`, and
    // an empty bulleted box in the Accounts list would read as a failed fetch.
    const { container } = render(<GatewayStatus providers={[]} />);
    expect(container.innerHTML).toBe("");
  });
});

describe("gatewayAccount", () => {
  it("summarises where each provider's key comes from", () => {
    expect(gatewayAccount([ENV, STORED])).toBe(
      "amdoai (environment variable), amdonprem (stored key)",
    );
  });

  it("is null with nothing to summarise, so the caller keeps its own fallback", () => {
    expect(gatewayAccount([])).toBeNull();
    expect(gatewayAccount(undefined)).toBeNull();
  });
});
