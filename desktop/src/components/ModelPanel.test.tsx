// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ON_PREM_PROVIDER } from "./hero/tiers";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { activityLabel, ModelPanel } from "./ModelPanel";
import { modelLabel } from "./modelLabel";
import { ApiError, api } from "../lib/api";

const onPremModel = `${ON_PREM_PROVIDER}.summarizer`;

/**
 * A refused assignment has to reach the user's eyes.
 *
 * The server refusing is only half the fix. `useAssignModel` had no error
 * path, so react-query swallowed the rejection, the cache was never written,
 * and the `<Select>` snapped back to its old value with nothing said --
 * leaving "refused" and "accepted, then every message fails" identical from
 * where the user is standing, which is the complaint this whole change is
 * about.
 */
vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, models: vi.fn(), usage: vi.fn() },
  };
});

const models = vi.mocked(api.models);
const assignModel = vi.fn<(tag: string, model: string) => Promise<void>>();
const resetModel = vi.fn<(tag: string) => Promise<void>>();
const isOverridden = vi.fn<(tag: string) => boolean>();

function panel() {
  return <ModelPanel onAssign={assignModel} onReset={resetModel} isOverridden={isOverridden} />;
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
  isOverridden.mockReturnValue(false);
  vi.mocked(api.usage).mockResolvedValue({ by_tag: [] } as never);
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

  it("shows why an assignment was refused, in the gateway's own words", async () => {
    assignModel.mockRejectedValue(new ApiError(422, REFUSAL));
    renderWithClient(panel());

    await choose("example.tools-unsupported");

    const indicator = await screen.findByLabelText(REFUSAL);
    // A tooltip as well as an accessible name: the rail is 264px and the
    // reason is a sentence, so it cannot be rendered as text here.
    expect(indicator.getAttribute("title")).toBe(REFUSAL);
  });

  it("says nothing when the assignment succeeds", async () => {
    assignModel.mockResolvedValue(undefined);
    renderWithClient(panel());

    await choose("example.tools-unsupported");

    await waitFor(() => expect(assignModel).toHaveBeenCalled());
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

  it("clears the indicator when another model is chosen", async () => {
    assignModel.mockRejectedValueOnce(new ApiError(422, REFUSAL));
    renderWithClient(panel());

    await choose("example.tools-unsupported");
    await screen.findByLabelText(REFUSAL);

    assignModel.mockResolvedValue(undefined);
    await choose("example.second-model");

    // Nothing dismisses it explicitly: `mutate` resets the mutation, so the
    // next attempt is what clears the last one's refusal.
    //
    // It has to be a *different* model. The refusal left the cache untouched,
    // so the row still reads `example.chat-model` and re-picking that one is
    // caught when it is already healthy, so no mutation runs and the old
    // refusal remains. A pending saved choice is different: that corrective
    // same-target selection is intentionally sent to clear it.
    await waitFor(() => expect(screen.queryByLabelText(REFUSAL)).toBeNull());
  });
});

describe("ModelPanel reset to profile default", () => {
  beforeEach(() => {
    models.mockResolvedValue({
      ...STATUS,
      assignments: [
        { ...STATUS.assignments[0], overridden: true },
        { ...STATUS.assignments[0], tag: "rank", overridden: false },
      ],
    } as never);
    isOverridden.mockImplementation((tag) => tag === "rank");
  });

  it("is offered only for the active profile's overrides regardless of build defaults", async () => {
    renderWithClient(panel());

    expect(await screen.findByRole("button", { name: "Reset rank to profile default" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reset chat to profile default" })).toBeNull();
  });

  it("resets the job through the active profile", async () => {
    resetModel.mockResolvedValue(undefined);
    renderWithClient(panel());

    fireEvent.click(await screen.findByRole("button", { name: "Reset rank to profile default" }));
    await waitFor(() => expect(resetModel).toHaveBeenCalledWith("rank"));
  });

  it("shows the server's reason when the reset fails", async () => {
    const reason = "Could not write the settings table.";
    resetModel.mockRejectedValue(new ApiError(500, reason));
    renderWithClient(panel());

    fireEvent.click(await screen.findByRole("button", { name: "Reset rank to profile default" }));

    const indicator = await screen.findByLabelText(reason);
    expect(indicator.getAttribute("title")).toBe(reason);
    expect(screen.getByRole("button", { name: "Reset rank to profile default" })).toBeTruthy();
  });
});
