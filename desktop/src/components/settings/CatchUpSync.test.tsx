// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CatchUpSync } from "./CatchUpSync";

const mutate = vi.fn();
vi.mock("../../hooks/useApi", () => ({
  useTriggerSync: () => ({ mutate, reset: vi.fn(), isPending: false, isSuccess: false, isError: false }),
}));
vi.mock("../../hooks/useProfileApply", () => ({ useProfileApplying: () => false }));

it("syncs the chosen period", () => {
  render(<CatchUpSync />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "336" } });
  fireEvent.click(screen.getByRole("button", { name: "Sync now" }));
  expect(mutate).toHaveBeenCalledWith(336);
});
