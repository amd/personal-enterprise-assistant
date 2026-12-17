// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ON_PREM_PROVIDER } from "./hero/tiers";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { activityLabel, ModelPanel } from "./ModelPanel";
import { modelLabel } from "./modelLabel";
import { api } from "../lib/api";

const onPremModel = `${ON_PREM_PROVIDER}.summarizer`;

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, models: vi.fn() },
  };
});

const models = vi.mocked(api.models);
const assignModel = vi.fn<(tag: string, model: string) => void>();
const resetModel = vi.fn<(tag: string) => void>();

function panel({
  drafts,
  failures,
}: {
  drafts?: Record<string, string | null>;
  failures?: Record<string, string>;
} = {}) {
  return <ModelPanel onAssign={assignModel} onReset={resetModel} drafts={drafts} failures={failures} />;
}

// The gateway's own sentence, as `PUT /models/chat` passes it through: the
// route raises `HTTPException(422, str(exc))`, so `ApiError.message` is the
// refusal verbatim rather than a paraphrase of it.
const REFUSAL =
  "'example.tools-unsupported' cannot serve a tag that sends tools. The deployment " +
  "refused every request shape this application can produce, and said: " +
  "HTTP 400: Function tools with reasoning_effort are not supported for this " +
  "model in /v1/chat/completions.";

const STATUS = {
  assignments: [
    {
      tag: "chat",
      target: "example.chat-model",
      model: "chat-model",
      placement: "cloud",
      last_used: null,
      overridden: false,
    },
  ],
  available: [
    { model: "example.chat-model", placement: "cloud" },
    { model: "example.tools-unsupported", placement: "cloud" },
    { model: "example.second-model", placement: "cloud" },
  ],
};

beforeEach(() => {
  vi.resetAllMocks();
  models.mockResolvedValue(STATUS as never);
});

/** `Select` is a custom listbox, not a native `<select>` -- it renders options
 * with an icon each, which a native one cannot do. So choosing is two clicks:
 * open the trigger, then press the option. */
async function choose(model: string) {
  fireEvent.click(await screen.findByRole("button", { name: "Model assigned to chat" }));
  fireEvent.click(await screen.findByRole("option", { name: new RegExp(model) }));
}

describe("activityLabel", () => {
  it("names the associate job for what it does", () => {
    expect(activityLabel("associate")).toBe("Assigning projects");
  });
});

describe("ModelPanel", () => {
  it("labels an on-prem assignment and its picker option with the server destination", async () => {
    const target = onPremModel;
    models.mockResolvedValue({
      ...STATUS,
      cloud_provider: "example",
      assignments: [{ ...STATUS.assignments[0], tag: "summarize", target }],
      available: [...STATUS.available, { model: target, placement: "cloud" }],
    } as never);
    renderWithClient(panel());
    expect(await screen.findByText("On-prem server")).toBeTruthy();
    const picker = screen.getByRole("button", { name: "Model assigned to summarize" });
    expect(picker.getAttribute("title")).toBe(target);
    expect(within(picker).getByLabelText("On-prem server")).toBeTruthy();
    fireEvent.click(picker);
    const option = screen.getByRole("option", { name: new RegExp(onPremModel) });
    expect(within(option).getByText("On-prem server")).toBeTruthy();
    expect(within(option).getByLabelText("On-prem server")).toBeTruthy();
  });

  it("keeps duplicate model names distinct by gateway account in the picker", async () => {
    const first = "gateway-a.gpt-6.1-sol";
    const second = "gateway-b.gpt-6.1-sol";
    models.mockResolvedValue({
      ...STATUS,
      assignments: [{ ...STATUS.assignments[0], target: first }],
      available: [
        { model: first, placement: "cloud" },
        { model: second, placement: "cloud" },
      ],
    } as never);

    renderWithClient(panel());
    fireEvent.click(await screen.findByRole("button", { name: "Model assigned to chat" }));

    const menu = within(screen.getByRole("listbox", { name: "Model assigned to chat" }));
    expect(menu.getByText(modelLabel(first, "cloud"))).toBeTruthy();
    expect(menu.getByText(modelLabel(second, "cloud"))).toBeTruthy();
    expect(menu.getByRole("option", { name: first })).toBeTruthy();
    expect(menu.getByRole("option", { name: second })).toBeTruthy();
  });

  it("shows why a staged assignment was refused in the gateway's own words", async () => {
    renderWithClient(panel({
      drafts: { chat: "example.tools-unsupported" },
      failures: { chat: REFUSAL },
    }));

    expect(await screen.findByText(REFUSAL)).toBeTruthy();
    const indicator = screen.getByLabelText(REFUSAL);
    expect(indicator.getAttribute("title")).toBe(REFUSAL);
    expect(screen.getByText("Pending save")).toBeTruthy();
  });

  it("stages a selection without showing a refusal", async () => {
    renderWithClient(panel());

    await choose("example.tools-unsupported");

    await waitFor(() => expect(assignModel).toHaveBeenCalledWith("chat", "example.tools-unsupported"));
    expect(screen.queryByLabelText(/cannot serve/)).toBeNull();
  });

  it("keeps a saved choice visible while the catalogue verifies it", async () => {
    const reason = "Reconnect the original gateway account to verify this saved choice.";
    models.mockResolvedValue({
      ...STATUS,
      assignments: [{
        ...STATUS.assignments[0],
        pending_model: "legacy-gateway.model",
        error: reason,
      }],
    } as never);

    renderWithClient(panel());

    expect(await screen.findByText(`Saved choice: ${modelLabel("legacy-gateway.model")}`)).toBeTruthy();
    const picker = screen.getByRole("button", { name: "Model assigned to chat" });
    expect(within(picker).getByText(modelLabel("legacy-gateway.model"))).toBeTruthy();
    expect(screen.getByTitle(reason)).toBeTruthy();
    expect(screen.getByText("Cloud")).toBeTruthy();
  });

  it("filters a mixed-case model substring and stages its keyboard selection", async () => {
    renderWithClient(panel());

    fireEvent.click(await screen.findByRole("button", { name: "Model assigned to chat" }));
    const search = await screen.findByRole("combobox", { name: "Search Model assigned to chat" });
    fireEvent.change(search, { target: { value: "TOOLS-UNSUPPORTED" } });
    expect(screen.getByRole("option", { name: "example.tools-unsupported" })).toBeTruthy();
    fireEvent.keyDown(search, { key: "Enter" });

    expect(assignModel).toHaveBeenCalledWith("chat", "example.tools-unsupported");
  });

  it("reports an empty model search result", async () => {
    renderWithClient(panel());

    fireEvent.click(await screen.findByRole("button", { name: "Model assigned to chat" }));
    const search = await screen.findByRole("combobox", { name: "Search Model assigned to chat" });
    fireEvent.change(search, { target: { value: "does-not-exist" } });

    expect((await screen.findByRole("status")).textContent).toContain("No models match");
  });
});

describe("ModelPanel reset to profile default", () => {
  beforeEach(() => {
    models.mockResolvedValue({
      ...STATUS,
      assignments: [
        { ...STATUS.assignments[0], overridden: false },
        { ...STATUS.assignments[0], tag: "rank", overridden: true },
      ],
    } as never);
  });

  it("is offered only for the active profile's overrides regardless of build defaults", async () => {
    renderWithClient(panel());

    expect(await screen.findByRole("button", { name: "Reset rank to profile default" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reset chat to profile default" })).toBeNull();
  });

  it("emits Reset for the active profile's job", async () => {
    renderWithClient(panel());

    fireEvent.click(await screen.findByRole("button", { name: "Reset rank to profile default" }));
    await waitFor(() => expect(resetModel).toHaveBeenCalledWith("rank"));
  });

  it("shows the server's reason when a staged reset fails", async () => {
    const reason = "Could not write the settings table.";
    renderWithClient(panel({ drafts: { rank: null }, failures: { rank: reason } }));

    expect(await screen.findByText(reason)).toBeTruthy();
    const indicator = screen.getByLabelText(reason);
    expect(indicator.getAttribute("title")).toBe(reason);
    expect(screen.getByRole("button", { name: "Reset rank to profile default" })).toBeTruthy();
  });
});
