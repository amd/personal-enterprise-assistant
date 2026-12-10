// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TIER_ORDER } from "../tiers";
import { MachineArt } from "./MachineArt";

describe.each(TIER_ORDER)("MachineArt: %s", (tier) => {
  it("keeps the illustration and arcs decorative", () => {
    const { container } = render(<MachineArt tier={tier} />);
    expect(container.firstElementChild?.getAttribute("aria-hidden")).toBe("true");
    expect(container.querySelector("img")?.getAttribute("alt")).toBe("");
    expect(container.querySelector("svg")).not.toBeNull();
  });
});
