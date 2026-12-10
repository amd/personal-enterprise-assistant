// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithClient } from "../test/renderWithClient";
import { activityLabel, ModelPanel } from "./ModelPanel";
import { ApiError, api } from "../lib/api";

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
    api: { ...actual.api, models: vi.fn(), assignModel: vi.fn(), resetModel: vi.fn() },
  };
});

const models = vi.mocked(api.models);
const assignModel = vi.mocked(api.assignModel);
const resetModel = vi.mocked(api.resetModel);

// The gateway's own sentence, as `PUT /models/chat` passes it through: the
// route raises `HTTPException(422, str(exc))`, so `ApiError.message` is the
// refusal verbatim rather than a paraphrase of it.
const REFUSAL =
  "'amdoai.gpt-6-astra' cannot serve a tag that sends tools. The deployment " +
  "refused every request shape this application can produce, and said: " +
  "HTTP 400: Function tools with reasoning_effort are not supported for this " +
  "model in /v1/chat/completions.";

const STATUS = {
  assignments: [
    {
      tag: "chat",
      target: "amdoai.gpt-6-sol",
      model: "gpt-6-sol",
      placement: "cloud",
      last_used: null,
      overridden: false,
    },
  ],
  available: [
    { model: "amdoai.gpt-6-sol", placement: "cloud" },
    { model: "amdoai.gpt-6-astra", placement: "cloud" },
    { model: "amdoai.gpt-5.4", placement: "cloud" },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  models.mockResolvedValue(STATUS as never);
});

/** `Select` is a custom listbox, not a native `<select>` -- it renders options
 * with an icon each, which a native one cannot do. So choosing is two clicks:
 * open the trigger, then press the option. */
async function choose(model: string) {
  const jobs = await screen.findByRole("button", { name: "Jobs" });
  if (jobs.getAttribute("aria-expanded") === "false") fireEvent.click(jobs);
  fireEvent.click(await screen.findByRole("button", { name: "Model assigned to chat" }));
  fireEvent.click(await screen.findByRole("option", { name: new RegExp(model) }));
}

describe("activityLabel", () => {
  it("names the associate job for what it does", () => {
    expect(activityLabel("associate")).toBe("Assigning projects");
  });
});

describe("ModelPanel", () => {
  it("shows why an assignment was refused, in the gateway's own words", async () => {
    assignModel.mockRejectedValue(new ApiError(422, REFUSAL));
    renderWithClient(<ModelPanel />);

    await choose("amdoai.gpt-6-astra");

    const indicator = await screen.findByLabelText(REFUSAL);
    // A tooltip as well as an accessible name: the rail is 264px and the
    // reason is a sentence, so it cannot be rendered as text here.
    expect(indicator.getAttribute("title")).toBe(REFUSAL);
  });

  it("says nothing when the assignment succeeds", async () => {
    assignModel.mockResolvedValue(STATUS as never);
    renderWithClient(<ModelPanel />);

    await choose("amdoai.gpt-6-astra");

    await waitFor(() => expect(assignModel).toHaveBeenCalled());
    expect(screen.queryByLabelText(/cannot serve/)).toBeNull();
  });

  it("clears the indicator when another model is chosen", async () => {
    assignModel.mockRejectedValueOnce(new ApiError(422, REFUSAL));
    renderWithClient(<ModelPanel />);

    await choose("amdoai.gpt-6-astra");
    await screen.findByLabelText(REFUSAL);

    assignModel.mockResolvedValue(STATUS as never);
    await choose("amdoai.gpt-5.4");

    // Nothing dismisses it explicitly: `mutate` resets the mutation, so the
    // next attempt is what clears the last one's refusal.
    //
    // It has to be a *different* model. The refusal left the cache untouched,
    // so the row still reads `amdoai.gpt-6-sol` and re-picking that one is
    // caught by the `model !== row.target` guard -- no mutation, nothing
    // reset, indicator still there. That is the honest behaviour rather than
    // the one this test first assumed.
    await waitFor(() => expect(screen.queryByLabelText(REFUSAL)).toBeNull());
  });
});

/**
 * A stored choice that broke needs a way back that does not depend on the
 * thing that broke: `DELETE /models/{tag}` hands the tag to the build's
 * default without asking Lemonade, and only an overridden row offers it.
 */
describe("ModelPanel reset to default", () => {
  const OVERRIDDEN = {
    ...STATUS,
    assignments: [
      { ...STATUS.assignments[0], overridden: false },
      {
        tag: "rank",
        target: "amdoai.gpt-6-astra",
        model: "gpt-6-astra",
        placement: "cloud",
        last_used: null,
        overridden: true,
      },
    ],
  };
  const RESET = {
    ...OVERRIDDEN,
    assignments: [
      OVERRIDDEN.assignments[0],
      { ...OVERRIDDEN.assignments[1], target: "amdoai.gpt-6-sol", model: "gpt-6-sol", overridden: false },
    ],
  };

  async function expand() {
    fireEvent.click(await screen.findByRole("button", { name: "Jobs" }));
  }

  it("is offered only on rows holding a stored choice", async () => {
    models.mockResolvedValue(OVERRIDDEN as never);
    renderWithClient(<ModelPanel />);
    await expand();

    expect(await screen.findByRole("button", { name: "Reset rank to default" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reset chat to default" })).toBeNull();
  });

  it("resets the tag and shows the status the server returns", async () => {
    models.mockResolvedValue(OVERRIDDEN as never);
    resetModel.mockResolvedValue(RESET as never);
    renderWithClient(<ModelPanel />);
    await expand();

    fireEvent.click(await screen.findByRole("button", { name: "Reset rank to default" }));

    await waitFor(() => expect(resetModel).toHaveBeenCalledWith("rank"));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Reset rank to default" })).toBeNull(),
    );
    expect(
      screen.getByRole("button", { name: "Model assigned to rank" }).textContent,
    ).toContain("amdoai.gpt-6-sol");
  });

  it("shows the server's reason when the reset fails", async () => {
    const reason = "Could not write the settings table.";
    models.mockResolvedValue(OVERRIDDEN as never);
    resetModel.mockRejectedValue(new ApiError(500, reason));
    renderWithClient(<ModelPanel />);
    await expand();

    fireEvent.click(await screen.findByRole("button", { name: "Reset rank to default" }));

    const indicator = await screen.findByLabelText(reason);
    expect(indicator.getAttribute("title")).toBe(reason);
    expect(screen.getByRole("button", { name: "Reset rank to default" })).toBeTruthy();
  });
});
