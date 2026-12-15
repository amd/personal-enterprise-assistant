// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { isFallbackOnly, JOB_ORDER, PROFILE_ORDER } from "./profiles";
import { needsChange, profileChanges, readPreferences } from "./routingPreferences";
import type { AvailableModel, ModelAssignment, ModelStatus } from "../../lib/types";

function assignment(tag: string, target: string): ModelAssignment {
  return {
    tag,
    target,
    model: target.includes(".") ? target.slice(target.indexOf(".") + 1) : target,
    placement: target.includes(".") ? "cloud" : "local",
    last_used: null,
    overridden: false,
    source: "build",
  };
}

describe("local profile defaults", () => {
  const local: ModelStatus = {
    assignments: JOB_ORDER.map((tag) => assignment(tag, "local-model")),
    available: [],
    cloud_provider: "example",
  };
  it("starts on Balanced with no overrides and leaves every job local in all three profiles", () => {
    const prefs = readPreferences(local);
    expect(prefs).toEqual({ selected: "balanced", overrides: {} });
    expect(local.assignments).toHaveLength(7);
    expect(JOB_ORDER).not.toContain("dictate");
    for (const id of PROFILE_ORDER) expect(profileChanges(id, prefs, local)).toEqual([]);
  });

  it("accepts the deployed build default once the backend clears the override", () => {
    const managed = { ...local, assignments: [assignment("chat", "company.managed-model")] };
    expect(profileChanges("balanced", { selected: "balanced", overrides: {} }, managed)).toEqual([]);
  });

  it("restores the backend default for each uncustomized job including an overridden local model", () => {
    const changed = {
      ...local,
      assignments: local.assignments.map((row) => ({ ...row, overridden: true })),
    };
    for (const id of PROFILE_ORDER) {
      expect(profileChanges(id, { selected: id, overrides: {} }, changed)).toEqual(
        JOB_ORDER.map((tag) => ({ tag, target: null })),
      );
    }
  });

  it("reapplies an inherited target to clear an unresolved saved choice", () => {
    const row = {
      ...assignment("chat", "example.inherited-model"),
      pending_model: "legacy-gateway.model",
      error: "Reconnect the original gateway account.",
    };

    expect(needsChange(row, "example.inherited-model")).toBe(true);
  });
});

describe("isFallbackOnly", () => {
  const assignments = [assignment("classify", "local-model"), assignment("chat", "example.chat-model")];
  const available: AvailableModel[] = [
    { model: "local-model", placement: "local", downloaded: true, recipe: "llamacpp" },
    { model: "example.chat-model", placement: "cloud", downloaded: true, recipe: "cloud" },
  ];

  it("is true for a tier with no assignment and no catalogue entry", () => {
    expect(isFallbackOnly("onprem", available, assignments, "example")).toBe(true);
  });

  it("is false when a live assignment already sits on the tier", () => {
    expect(isFallbackOnly("local", available, assignments, "example")).toBe(false);
  });

  it("is false when the catalogue (not an assignment) carries a model on the tier", () => {
    const noLocalAssignment = [assignment("chat", "example.chat-model")];
    expect(isFallbackOnly("local", available, noLocalAssignment, "example")).toBe(false);
  });

  it("resolves agenthub via the same backend-tier collapse as the local endpoint", () => {
    expect(isFallbackOnly("agenthub", available, assignments, "example")).toBe(false);
  });
});
