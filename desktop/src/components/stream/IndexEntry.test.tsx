// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, fireEvent } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Stream } from "./Stream";
import type { StreamEntry } from "../../lib/stream";

describe("idle Index notice", () => {
  it("uses neutral wording in a shaded box, with no active indexing label or bar", () => {
    const entry: Extract<StreamEntry, { kind: "index" }> = {
      kind: "index", id: "backlog", at: "2026-11-17T17:00:00Z",
      atMs: Date.parse("2026-11-17T17:00:00Z"),
      progress: {
        phase: "indexing", done: 2367, total: 2384,
        text: "17 items awaiting indexing. These will be indexed during the next sync.",
      },
    };
    const { container } = render(<Stream entries={[entry]} />);
    const toggle = screen.getByRole("button", { name: /Index 17 awaiting indexing/ });
    const detail = screen.getByText(entry.progress.text);
    expect(detail.parentElement?.classList.contains("font-mono")).toBe(true);
    expect(detail.parentElement?.classList.contains("bg-zinc-100/80")).toBe(true);
    expect(screen.queryByText("Indexing")).toBeNull();
    expect(container.querySelector("[aria-hidden='true'].h-1.w-full")).toBeNull();
    fireEvent.click(toggle);
    expect(screen.queryByText(entry.progress.text)).toBeNull();
  });
});
