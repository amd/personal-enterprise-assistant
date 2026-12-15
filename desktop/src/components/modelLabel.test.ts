// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { modelLabel } from "./modelLabel";

describe("modelLabel", () => {
  it("puts a namespaced model before its provider", () => {
    expect(modelLabel("gateway-a.gpt-6.1-sol")).toBe("gpt-6.1-sol · gateway-a");
  });

  it("keeps a local model name unchanged", () => {
    expect(modelLabel("Qwen3-8B-GGUF")).toBe("Qwen3-8B-GGUF");
  });
});
