// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { modelLabel } from "./modelLabel";

describe("modelLabel", () => {
  it("puts a namespaced model before its provider", () => {
    expect(modelLabel("gateway-a.gpt-6.1-sol", "cloud")).toBe("gpt-6.1-sol · gateway-a");
  });

  it("keeps a dotted local model name unchanged", () => {
    expect(modelLabel("Qwen3.5-8B-GGUF", "local")).toBe("Qwen3.5-8B-GGUF");
  });

  it("keeps an unverified pending model name unchanged", () => {
    expect(modelLabel("gateway-a.gpt-6.1-sol")).toBe("gateway-a.gpt-6.1-sol");
  });
});
