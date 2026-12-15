// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { RoutingProfileMigration } from "./RoutingProfileMigration";
import { api } from "../lib/api";
import { renderWithClient } from "../test/renderWithClient";
import { keys } from "../hooks/useApi";

const status = {
  cloud_provider: "example",
  assignments: [],
  available: [],
  routing: {
    selected: "balanced",
    default_profile: "balanced",
    browser_imported: false,
  },
};

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("RoutingProfileMigration", () => {
  it("does not create a models query when there is no legacy browser value", () => {
    const models = vi.spyOn(api, "models");
    const view = renderWithClient(<RoutingProfileMigration />);

    expect(models).not.toHaveBeenCalled();
    expect(view.client.getQueryState(keys.models)).toBeUndefined();
  });

  it("imports every legacy profile before any Settings view mounts", async () => {
    localStorage.setItem("cos.routingProfiles.v1", JSON.stringify({
      selected: "turbo",
      overrides: {
        private: { classify: "local-model" },
        turbo: { chat: "example.fast" },
      },
    }));
    vi.spyOn(api, "models").mockResolvedValue(status as never);
    const importProfiles = vi.spyOn(api, "importRoutingProfiles").mockResolvedValue({
      ...status,
      routing: { ...status.routing, browser_imported: true, selected: "turbo" },
    } as never);

    renderWithClient(<RoutingProfileMigration />);

    await waitFor(() => expect(importProfiles).toHaveBeenCalledWith({
      selected: "turbo",
      overrides: {
        private: { classify: "local-model" },
        turbo: { chat: "example.fast" },
      },
    }));
    await waitFor(() => expect(localStorage.getItem("cos.routingProfiles.v1")).toBeNull());
  });

  it("leaves a legacy value alone after the server recorded its import", async () => {
    localStorage.setItem("cos.routingProfiles.v1", JSON.stringify({
      selected: "private",
      overrides: { private: { classify: "local-model" } },
    }));
    vi.spyOn(api, "models").mockResolvedValue({
      ...status,
      routing: { ...status.routing, browser_imported: true },
    } as never);
    const importProfiles = vi.spyOn(api, "importRoutingProfiles");

    renderWithClient(<RoutingProfileMigration />);

    await waitFor(() => expect(api.models).toHaveBeenCalled());
    expect(importProfiles).not.toHaveBeenCalled();
    expect(localStorage.getItem("cos.routingProfiles.v1")).not.toBeNull();
  });

  it("keeps a failed import for one retry after the next model refresh", async () => {
    localStorage.setItem("cos.routingProfiles.v1", JSON.stringify({
      selected: "private",
      overrides: { private: { classify: "local-model" } },
    }));
    vi.spyOn(api, "models").mockResolvedValue(status as never);
    const importProfiles = vi.spyOn(api, "importRoutingProfiles")
      .mockRejectedValueOnce(new Error("backend restarting"))
      .mockResolvedValue({
        ...status,
        routing: { ...status.routing, browser_imported: true, selected: "private" },
      } as never);

    const view = renderWithClient(<RoutingProfileMigration />);

    await waitFor(() => expect(importProfiles).toHaveBeenCalledTimes(1));
    expect(localStorage.getItem("cos.routingProfiles.v1")).not.toBeNull();

    await view.client.refetchQueries({ queryKey: keys.models });

    await waitFor(() => expect(importProfiles).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(localStorage.getItem("cos.routingProfiles.v1")).toBeNull());
  });
});
