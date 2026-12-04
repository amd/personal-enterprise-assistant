// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import {
  activeProfile,
  BACKEND_TIER,
  displayTier,
  endpointModels,
  isFallbackOnly,
  JOB_ORDER,
  modelForTier,
  PROFILES,
} from "./profiles";
import { TIER_ORDER } from "./tiers";
import type { AvailableModel, ModelAssignment } from "../../lib/types";

function assignment(tag: string, target: string): ModelAssignment {
  return {
    tag,
    target,
    model: target.includes(".") ? target.slice(target.indexOf(".") + 1) : target,
    placement: target.includes(".") ? "cloud" : "local",
    last_used: null,
    overridden: false,
  };
}

/** One assignment row per tag, placed on the tier `PROFILES[id].routing`
 * says that tag should be on -- a minimal, always-matching fixture for
 * exercising `activeProfile` against a given table.
 *
 * `"agenthub"` has no target of its own: at the API it is indistinguishable
 * from `"local"` (`BACKEND_TIER`), so a row routed there still carries the
 * bare local model name. */
function rowsFor(id: keyof typeof PROFILES): ModelAssignment[] {
  const TARGET: Record<string, string> = {
    local: "Qwen3-8B-GGUF",
    agenthub: "Qwen3-8B-GGUF",
    onprem: "amdonprem.GLM-5.3-Flash",
    cloud: "amdoai.gpt-6-sol",
  };
  const routing = PROFILES[id].routing;
  return Object.entries(routing).map(([tag, tier]) => assignment(tag, TARGET[tier]));
}

describe("routing tables", () => {
  it("routes extract to Agent Hub in private and balanced, and nowhere else", () => {
    expect(PROFILES.private.routing.extract).toBe("agenthub");
    expect(PROFILES.balanced.routing.extract).toBe("agenthub");
    // Turbo's subtitle promises every job to the cloud, so Agent Hub stays
    // out of it -- the one profile where extract does NOT move.
    expect(PROFILES.turbo.routing.extract).toBe("cloud");
  });

  it("moves no other tag off its prior tier", () => {
    const unaffected: (keyof typeof PROFILES.private.routing)[] = [
      "classify",
      "dictate",
      "summarize",
      "rank",
      "code_review",
      "chat",
    ];
    for (const tag of unaffected) {
      expect(PROFILES.private.routing[tag]).not.toBe("agenthub");
      expect(PROFILES.balanced.routing[tag]).not.toBe("agenthub");
    }
  });

  it("routes associate on-prem in private and to the cloud in balanced and turbo", () => {
    // Private's promise is "off the public cloud", so project assignment --
    // a judgement over the user's own instructions -- stays on AMD hardware.
    expect(PROFILES.private.routing.associate).toBe("onprem");
    expect(PROFILES.balanced.routing.associate).toBe("cloud");
    expect(PROFILES.turbo.routing.associate).toBe("cloud");
  });

  it("lists associate in the jobs order right after extract, and routes every job in every profile", () => {
    expect(JOB_ORDER.indexOf("associate")).toBe(JOB_ORDER.indexOf("extract") + 1);
    expect(JOB_ORDER).toHaveLength(8);
    for (const id of Object.keys(PROFILES) as (keyof typeof PROFILES)[]) {
      expect(Object.keys(PROFILES[id].routing).sort()).toEqual([...JOB_ORDER].sort());
    }
  });

  it("states private's updated subtitle", () => {
    expect(PROFILES.private.subtitle).toBe("Private keeps every job off the public cloud");
  });
});

describe("BACKEND_TIER", () => {
  it("collapses agenthub onto local and leaves every other tier alone", () => {
    expect(BACKEND_TIER.agenthub).toBe("local");
    expect(BACKEND_TIER.local).toBe("local");
    expect(BACKEND_TIER.onprem).toBe("onprem");
    expect(BACKEND_TIER.cloud).toBe("cloud");
  });
});

describe("activeProfile", () => {
  it("matches private when every tag sits on private's tier", () => {
    expect(activeProfile(rowsFor("private"), "amdoai")).toBe("private");
  });

  it("matches balanced when every tag sits on balanced's tier", () => {
    expect(activeProfile(rowsFor("balanced"), "amdoai")).toBe("balanced");
  });

  it("matches turbo when every tag sits on turbo's tier", () => {
    expect(activeProfile(rowsFor("turbo"), "amdoai")).toBe("turbo");
  });

  it("matches private and balanced via the agenthub collapse, not a literal tier match", () => {
    // `extract`'s row can only ever carry the bare local registry name --
    // there is no registry prefix for Agent Hub -- so this is the case that
    // breaks without `BACKEND_TIER`: a direct `tierOf(row.target) ===
    // routing[row.tag]` comparison would read "local" !== "agenthub" and
    // never match either profile.
    expect(activeProfile(rowsFor("private"), "amdoai")).toBe("private");
    const extractRow = rowsFor("private").find((r) => r.tag === "extract")!;
    expect(extractRow.target).toBe("Qwen3-8B-GGUF");
  });

  it("is null on a mixed set that matches no single profile", () => {
    // `classify` on-prem is not part of any of the three tables above.
    const mixed = rowsFor("balanced").map((row) =>
      row.tag === "classify" ? assignment("classify", "amdonprem.GLM-5.3-Flash") : row,
    );
    expect(activeProfile(mixed, "amdoai")).toBeNull();
  });
});

describe("displayTier", () => {
  it("uses the active profile's routing, including agenthub, over the raw target tier", () => {
    const rows = rowsFor("private");
    expect(displayTier("extract", rows, "amdoai")).toBe("agenthub");
    expect(displayTier("classify", rows, "amdoai")).toBe("local");
    // Summarizing, not Chat: under Private the only job off this laptop
    // besides Searching is the on-prem one.
    expect(displayTier("summarize", rows, "amdoai")).toBe("onprem");
    expect(displayTier("chat", rows, "amdoai")).toBe("local");
  });

  it("falls back to tierOf when no profile matches", () => {
    // A manual per-tag reassignment that no longer matches any profile table.
    const mixed = rowsFor("balanced").map((row) =>
      row.tag === "classify" ? assignment("classify", "amdonprem.GLM-5.3-Flash") : row,
    );
    expect(activeProfile(mixed, "amdoai")).toBeNull();
    expect(displayTier("classify", mixed, "amdoai")).toBe("onprem");
    // `extract` is still the bare local name here, and with no profile active
    // there is nothing to say "agenthub" -- the honest answer is `tierOf`'s.
    expect(displayTier("extract", mixed, "amdoai")).toBe("local");
  });

  it("is undefined for a tag with no assignment row and no active profile", () => {
    const mixed = rowsFor("balanced").map((row) =>
      row.tag === "classify" ? assignment("classify", "amdonprem.GLM-5.3-Flash") : row,
    );
    expect(displayTier("nonexistent-tag", mixed, "amdoai")).toBeUndefined();
  });
});

describe("modelForTier", () => {
  const assignments = [
    assignment("classify", "Qwen3-8B-GGUF"),
    assignment("summarize", "amdonprem.GLM-5.3-Flash"),
    assignment("chat", "amdoai.gpt-6-sol"),
  ];
  const available: AvailableModel[] = [
    { model: "Qwen3-8B-GGUF", placement: "local", downloaded: true, recipe: "llamacpp" },
    { model: "some-new-vendor.whatever-7b", placement: "cloud", downloaded: true, recipe: "cloud" },
  ];

  it("prefers a model already assigned to the tier", () => {
    expect(modelForTier("local", available, assignments)).toBe("Qwen3-8B-GGUF");
    expect(modelForTier("onprem", available, assignments)).toBe("amdonprem.GLM-5.3-Flash");
    expect(modelForTier("cloud", available, assignments)).toBe("amdoai.gpt-6-sol");
  });

  it("resolves agenthub to the local model, via the same path as local", () => {
    // There is no "agenthub" model to look for -- Agent Hub runs the local
    // model -- so this must return exactly what `modelForTier("local", ...)`
    // returns, not a special case of its own.
    expect(modelForTier("agenthub", available, assignments)).toBe(
      modelForTier("local", available, assignments),
    );
    expect(modelForTier("agenthub", available, assignments)).toBe("Qwen3-8B-GGUF");
  });

  it("falls back to the catalogue when nothing is assigned to the tier yet", () => {
    // No row here runs on-prem, so this has to come from `available` -- but
    // there is none in `available` either, so this actually pins the next
    // rung down: see the fallback test below for that case split out.
    const noOnPrem = [assignment("classify", "Qwen3-8B-GGUF"), assignment("chat", "amdoai.gpt-6-sol")];
    expect(modelForTier("cloud", available, noOnPrem)).toBe("amdoai.gpt-6-sol");
  });

  it("falls back to the first catalogue entry on that tier when nothing is assigned there", () => {
    const localOnly = [assignment("classify", "Qwen3-8B-GGUF")];
    expect(modelForTier("cloud", available, localOnly)).toBe("some-new-vendor.whatever-7b");
  });

  it("falls back to the documented default when neither assignments nor the catalogue have one", () => {
    expect(modelForTier("onprem", available, [assignment("classify", "Qwen3-8B-GGUF")])).toBe(
      "amdonprem.GLM-5.3-Flash",
    );
    expect(modelForTier("local", [], [])).toBe("Qwen3-8B-GGUF");
    expect(modelForTier("cloud", [], [])).toBe("amdoai.gpt-6-sol");
  });

  // The regression this ordering exists for. Applying a profile used to scan
  // the catalogue before consulting the pinned name, so coming from Turbo --
  // where nothing is assigned locally -- the scan returned whatever sorted
  // first and all three local jobs silently moved to `Gemma-4-E4B-it-GGUF`.
  it("prefers the endpoint's pinned model over another model of the same tier", () => {
    const catalogue: AvailableModel[] = [
      { model: "Gemma-4-E4B-it-GGUF", placement: "local", downloaded: true, recipe: "llamacpp" },
      { model: "Qwen3-8B-GGUF", placement: "local", downloaded: true, recipe: "llamacpp" },
    ];

    // Nothing assigned locally at all -- the Turbo case.
    expect(modelForTier("local", catalogue, [assignment("chat", "amdoai.gpt-6-sol")])).toBe(
      "Qwen3-8B-GGUF",
    );

    // And still, when a *different* local model is already the live
    // assignment: a profile is a fixed recipe, so it moves the job back onto
    // the pinned model rather than leaving it where it happens to be.
    expect(
      modelForTier("local", catalogue, [assignment("classify", "Gemma-4-E4B-it-GGUF")]),
    ).toBe("Qwen3-8B-GGUF");
  });

  it("still answers with the pinned name when the tier is absent everywhere", () => {
    // On-prem's standing condition on a machine whose provider discovers
    // nothing. `undefined` would make the profile silently skip the job;
    // naming the model produces a refusal that says which model, which is the
    // only thing that tells a reader the endpoint is the problem.
    expect(modelForTier("onprem", [], [])).toBe("amdonprem.GLM-5.3-Flash");
  });
});

describe("endpointModels", () => {
  it("is one name per endpoint, de-duplicated across agenthub and local", () => {
    // Four tiers, three names: Agent Hub runs the local model.
    expect(endpointModels()).toEqual([
      "Qwen3-8B-GGUF",
      "amdonprem.GLM-5.3-Flash",
      "amdoai.gpt-6-sol",
    ]);
  });

  it("agrees with modelForTier for every tier", () => {
    for (const tier of TIER_ORDER) {
      expect(endpointModels()).toContain(modelForTier(tier, [], []));
    }
  });
});

describe("isFallbackOnly", () => {
  const assignments = [assignment("classify", "Qwen3-8B-GGUF"), assignment("chat", "amdoai.gpt-6-sol")];
  const available: AvailableModel[] = [
    { model: "Qwen3-8B-GGUF", placement: "local", downloaded: true, recipe: "llamacpp" },
    { model: "amdoai.gpt-6-sol", placement: "cloud", downloaded: true, recipe: "cloud" },
  ];

  it("is true for a tier with no assignment and no catalogue entry", () => {
    expect(isFallbackOnly("onprem", available, assignments, "amdoai")).toBe(true);
  });

  it("is false when a live assignment already sits on the tier", () => {
    expect(isFallbackOnly("local", available, assignments, "amdoai")).toBe(false);
  });

  it("is false when the catalogue (not an assignment) carries a model on the tier", () => {
    const noLocalAssignment = [assignment("chat", "amdoai.gpt-6-sol")];
    expect(isFallbackOnly("local", available, noLocalAssignment, "amdoai")).toBe(false);
  });

  it("resolves agenthub via the same backend-tier collapse as modelForTier", () => {
    expect(isFallbackOnly("agenthub", available, assignments, "amdoai")).toBe(false);
  });
});
