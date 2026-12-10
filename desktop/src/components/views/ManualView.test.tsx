// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, screen } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { ManualView, useManual } from "./ManualView";
import { renderWithClient } from "../../test/renderWithClient";
import { api } from "../../lib/api";

function Help() {
  return <ManualView manual={useManual()} />;
}

it("loads once and renders sections, formatted text and bundled images", async () => {
  const image = "data:image/png;base64,AAAA";
  const load = vi.spyOn(api, "manual").mockResolvedValue({
    cached: true,
    images: { "docs/images/tasks.png": image },
    sections: [
      { path: "docs/manual/start.md", title: "Start", markdown: "# Start here\n\n[Read Tasks](tasks.md)" },
      { path: "docs/manual/tasks.md", title: "Tasks", markdown: "# Task list\n\n1. Select **Tasks**.\n\n![Example task list](../images/tasks.png)\n\n![Untrusted](https://example.org/tracking.png)" },
    ],
  });
  try {
    renderWithClient(<Help />);
    expect(screen.getByRole("status").querySelector("svg")?.getAttribute("class")).toContain("motion-safe:animate-spin");
    fireEvent.click(await screen.findByRole("link", { name: "Read Tasks" }));
    expect(screen.getByRole("heading", { name: "Task list" })).toBeTruthy();
    expect(screen.getByRole("listitem").querySelector("strong")?.textContent).toBe("Tasks");
    expect(screen.getByRole("img", { name: "Example task list" }).getAttribute("src")).toBe(image);
    expect(screen.queryByRole("img", { name: "Untrusted" })).toBeNull();
    expect(screen.getByRole("button", { name: "Tasks" }).getAttribute("aria-current")).toBe("page");
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(screen.getByRole("heading", { name: "Start here" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
    expect(screen.queryByText("Showing the saved manual.")).toBeNull();
    expect(load).toHaveBeenCalledTimes(1);
  } finally {
    load.mockRestore();
  }
});
