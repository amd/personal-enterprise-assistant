// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { ActivityView } from "./ActivityView";
import { ApiError, BackendUnreachableError, api } from "../../lib/api";

// The seam the rest of this suite uses: the view still goes through
// `useActivity` -> `api.activity` exactly as it does in production, and only
// the call at the end is replaced.
vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return { ...actual, api: { ...actual.api, activity: vi.fn() } };
});

const activity = vi.mocked(api.activity);

// Braced. `mockReset()` returns the mock, and vitest treats a function
// returned from a hook as that hook's teardown -- see ActivityLogCard.test.tsx
// for what that costs.
beforeEach(() => {
  activity.mockReset();
});

/**
 * The two failures this view could not tell apart.
 *
 * Issue #35: a 500 arrived at the webview as a rejected `fetch`, because the
 * response had lost its CORS header and the browser would not deliver it --
 * so "the service crashed" and "the service is not running" were one sentence,
 * `Could not load activity.`, with nothing to choose between them. The backend
 * half of the fix makes the 500 readable; this is the half that reads it.
 */
describe("ActivityView when the call fails", () => {
  it("shows what the server said when the server answered", async () => {
    activity.mockRejectedValue(
      new ApiError(
        500,
        "The Personal Enterprise Assistant service hit an unexpected error.",
        "server_error",
        {
          reason: "server_error",
          message: "The Personal Enterprise Assistant service hit an unexpected error.",
          remedy: "Check the service log for the traceback.",
        },
      ),
    );

    renderWithClient(<ActivityView />);

    await waitFor(() =>
      expect(
        screen.getByText("The Personal Enterprise Assistant service hit an unexpected error."),
      ).toBeTruthy(),
    );
    // The old copy, which is what both failures used to render.
    expect(screen.queryByText("Could not load activity.")).toBeNull();
  });

  it("names `cos serve` when the service is not there at all", async () => {
    activity.mockRejectedValue(
      new BackendUnreachableError("Could not reach the Personal Enterprise Assistant service"),
    );

    renderWithClient(<ActivityView />);

    await waitFor(() =>
      expect(screen.getByText(/Start it with `cos serve`/)).toBeTruthy(),
    );
  });

  it("still offers a retry", async () => {
    activity.mockRejectedValue(new ApiError(500, "boom"));

    renderWithClient(<ActivityView />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy(),
    );
  });
});
