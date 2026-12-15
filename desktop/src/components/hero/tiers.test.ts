// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from "vitest";
import { runningTags, tierOf, TIER_FILL, TIER_META, TIER_ORDER, TIER_WASH } from "./tiers";
import type { StageRow } from "../../lib/types";

describe("TIER_ORDER and metadata", () => {
  it("runs This laptop, Agent Hub, On-prem server, Cloud, in that order", () => {
    expect(TIER_ORDER).toEqual(["local", "agenthub", "onprem", "cloud"]);
  });

  it("gives Agent Hub its own name, fill and wash, distinct from the others", () => {
    expect(TIER_META.agenthub.name).toBe("Agent Hub");
    expect(TIER_FILL.agenthub).not.toBe(TIER_FILL.local);
    expect(TIER_FILL.agenthub).not.toBe(TIER_FILL.cloud);
    expect(TIER_WASH.agenthub).not.toEqual(TIER_WASH.cloud);
  });
});

/**
 * The three-tier split is derived, so these are the rules that hold it up.
 *
 * `placement` is binary in the API and must stay that way -- it answers a
 * privacy question that genuinely has two answers -- so the third column
 * comes from the registry-name prefix. If that derivation drifts, a job that
 * leaves the machine gets drawn under "On-prem server", which is the one way
 * this panel can lie about something that matters.
 */
describe("tierOf", () => {
  it("reads a bare model name as local", () => {
    // Only a cloud provider registration contributes a prefix, so the absence
    // of a dot is structural rather than a fact about any deployment.
    expect(tierOf("Qwen3-8B-GGUF")).toBe("local");
    expect(tierOf("Qwen3.6-35B-A3B-MTP-GGUF".replace(/\./g, "-"))).toBe("local");
  });

  it("reads the amdonprem registration as on-prem", () => {
    expect(tierOf("amdonprem.GLM-5.3-Flash")).toBe("onprem");
    expect(tierOf("amdonprem.GPT-oss-120B")).toBe("onprem");
  });

  it("reads any other registration as cloud, including ones it has never seen", () => {
    // The fallback direction is deliberate: an unrecognised provider is far
    // likelier to be a second cloud gateway than a second on-prem box, and
    // guessing the other way tells the user their data stayed inside when it
    // did not.
    expect(tierOf("amdoai.gpt-6-sol")).toBe("cloud");
    expect(tierOf("some-new-vendor.whatever-7b")).toBe("cloud");
  });

  it("lets the reported cloud provider win over the on-prem name", () => {
    // A naming accident must never downgrade the privacy answer.
    expect(tierOf("amdonprem.GLM-5.3-Flash", "amdonprem")).toBe("cloud");
  });

  it("does not hardcode the default cloud provider", () => {
    // `amdoai` is today's default and is not special-cased anywhere; it lands
    // in cloud via the fallback, which is why a deployment that renames it
    // still works.
    expect(tierOf("amdoai.gpt-6-sol")).toBe(tierOf("renamed-gateway.gpt-6-sol"));
  });
});

/** A model name with a dot in the *model* part, which several real ones have
 * (`glm-5.2`, `gpt-5.4`). The split is on the FIRST dot for exactly this. */
describe("tierOf with dots inside the model name", () => {
  it("splits on the first dot only", () => {
    expect(tierOf("amdoai.gpt-5.4")).toBe("cloud");
    expect(tierOf("amdonprem.GLM-5.3-Flash")).toBe("onprem");
  });

  // The bug this parameter exists for, pinned with the exact name that
  // produced it. `Qwen3-0.6B-GGUF` is a LOCAL model installed by Lemonade;
  // its version number carries a dot, so the prefix rules read provider
  // `Qwen3-0` and answered "cloud". The hero then offered a 0.6B local model
  // as the cloud tier's model and Turbo moved four jobs onto it, drawn under
  // the Cloud heading -- a privacy panel reporting the exact opposite of the
  // truth.
  it("is misled by a version number when given only the name", () => {
    expect(tierOf("Qwen3-0.6B-GGUF", "amdoai")).toBe("cloud");
  });

  it("is correct when the server's placement comes with it", () => {
    expect(tierOf("Qwen3-0.6B-GGUF", "amdoai", "local")).toBe("local");
  });

  it("still splits cloud into on-prem and cloud when placement says cloud", () => {
    // `placement` is binary on the backend, so `"cloud"` must NOT short
    // circuit -- the third tier is derived from the prefix exactly as before.
    expect(tierOf("amdonprem.GLM-5.3-Flash", "amdoai", "cloud")).toBe("onprem");
    expect(tierOf("amdoai.gpt-6-sol", "amdoai", "cloud")).toBe("cloud");
  });

  it("uses a configured route location instead of provider-name inference", () => {
    expect(tierOf("cos-gateway-abc.gpt-6.1-sol", "cos-gateway-abc", "cloud", "onprem")).toBe("onprem");
    expect(tierOf("amdonprem.gpt-6.1-sol", "amdonprem", "cloud", "cloud")).toBe("cloud");
  });
});

/**
 * `tierOf` must never be "fixed" to recognise Agent Hub -- see the long
 * comment on it in `tiers.ts`. A registry name alone cannot distinguish the
 * laptop from Agent Hub, so every input here, prefixed or not, must land on
 * one of the three machine-identifying tiers.
 */
describe("tierOf never returns agenthub", () => {
  it("has no registry prefix that resolves to it", () => {
    for (const target of ["Qwen3-8B-GGUF", "amdonprem.GLM-5.3-Flash", "amdoai.gpt-6-sol"]) {
      expect(tierOf(target)).not.toBe("agenthub");
    }
  });
});

function stage(name: string, durationMs: number, tag = ""): StageRow {
  return {
    stage: name,
    tag,
    duration_ms: durationMs,
    outcome: "ok",
    model: "",
    placement: "",
    seq: 0,
    started_at: "2026-10-12T07:00:00Z",
    calls: 0,
    cached_input_tokens: 0,
    default_used: false,
    error: "",
    input_tokens: 0,
    items_in: 0,
    items_out: 0,
    output_tokens: 0,
  };
}

describe("runningTags", () => {
  it("uses duration, not outcome, to find the in-flight stage", () => {
    // `Span.outcome` defaults to "ok" (`stage_log.py:130`), so an in-flight
    // stage already claims to have succeeded. Reading outcome would mark
    // every finished stage as running and the running one as finished.
    const tags = runningTags([stage("classify", 1200, "classify"), stage("rank", 0, "rank")]);
    expect([...tags]).toEqual(["rank"]);
  });

  it("maps by stage name while the tag is still blank", () => {
    // `tag` is learned on first completion (`stage_log.py:160-163`) but a
    // stage publishes on entry (`:208-209`) -- so the row we most want to
    // read is exactly the one whose tag is empty.
    expect([...runningTags([stage("narrate", 0)])]).toEqual(["summarize"]);
    expect([...runningTags([stage("review", 0)])]).toEqual(["code_review"]);
    expect([...runningTags([stage("associate", 0)])]).toEqual(["associate"]);
  });

  it("lights nothing for a stage that calls no model", () => {
    // `fetch`, `identity` and `cluster` belong to no tier. Attributing them
    // to one would be a privacy claim invented out of nothing.
    expect(runningTags([stage("fetch", 0), stage("cluster", 0)]).size).toBe(0);
  });

  it("is empty when there is no live run at all", () => {
    expect(runningTags(undefined).size).toBe(0);
  });
});
