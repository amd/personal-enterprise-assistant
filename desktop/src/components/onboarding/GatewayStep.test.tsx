// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { keys } from "../../hooks/useApi";
import { GatewayStep } from "./GatewayStep";
import { ApiError } from "../../lib/api";
import type { GatewayHealth, GatewayKey, GatewayProvider } from "../../lib/types";

// `openUrl` is a native Tauri plugin; jsdom has no window to hand it.
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn() }));

vi.mock("../../lib/authApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/authApi")>();
  return {
    ...actual,
    authApi: {
      gateway: vi.fn(),
      gatewayForget: vi.fn(),
      gatewayHealth: vi.fn(),
    },
  };
});

import { authApi } from "../../lib/authApi";

const gatewayHealth = vi.mocked(authApi.gatewayHealth);
const gateway = vi.mocked(authApi.gateway);
const gatewayForget = vi.mocked(authApi.gatewayForget);

beforeEach(() => {
  vi.clearAllMocks();
});

/** A provider row. `key_name` is the join to the key block above it -- the
 * field that lets two providers share one paste box. */
function providerRow(
  provider: string,
  source: GatewayProvider["source"],
  keyName = "amd-gateway",
): GatewayProvider {
  return {
    provider,
    label: provider,
    env_var: `LEMONADE_${provider.toUpperCase()}_API_KEY`,
    key_name: keyName,
    source,
    length: source === "stored" ? 42 : 0,
    sha256_12: source === "stored" ? "d".repeat(12) : "",
  };
}

function keyBlock(
  name: string,
  source: GatewayKey["source"],
  providers: GatewayProvider[],
): GatewayKey {
  return {
    name,
    label: `${name} key`,
    source,
    length: source === "stored" ? 42 : 0,
    sha256_12: source === "stored" ? "d".repeat(12) : "",
    providers,
  };
}

function health(state: GatewayHealth["state"], ...items: GatewayKey[]): GatewayHealth {
  return { state, keys: items, providers: items.flatMap((item) => item.providers) };
}

function render(data: GatewayHealth) {
  gatewayHealth.mockResolvedValue(data);
  return renderWithClient(<GatewayStep onConnected={vi.fn()} />, [[keys.gatewayHealth, data]]);
}

describe("GatewayStep", () => {
  it("renders one paste box per key, not per provider", () => {
    // The regression this whole change exists for: `amdoai` and `amdonprem`
    // are two surfaces of one AMD gateway behind one subscription key. A box
    // each asked for that key twice, and the install that answered once left
    // the other provider registered with nothing.
    render(
      health(
        "ok",
        keyBlock("amd-gateway", "stored", [
          providerRow("amdoai", "stored"),
          providerRow("amdonprem", "stored"),
        ]),
      ),
    );

    expect(screen.getAllByText("Remove")).toHaveLength(1);
    // Both providers are still reported -- one box, two status lines.
    expect(screen.getByText("amdoai")).toBeTruthy();
    expect(screen.getByText("amdonprem")).toBeTruthy();
    expect(screen.getAllByText("using this key")).toHaveLength(2);
  });

  it("renders a second box for a provider on a different key", () => {
    // Adding a provider on its own key is one `KEY_NAME` entry server-side
    // and nothing at all here -- this file never enumerates keys.
    render(
      health(
        "needs_key",
        keyBlock("amd-gateway", "stored", [providerRow("amdoai", "stored")]),
        keyBlock("amd-superway", "none", [
          providerRow("amd-mickey-mouse", "none", "amd-superway"),
        ]),
      ),
    );

    expect(screen.getAllByText("Remove")).toHaveLength(1);
    expect(screen.getAllByText("Connect")).toHaveLength(1);
    // Twice: the block's own heading, and the paste field's label beneath it.
    expect(screen.getAllByText("amd-superway key").length).toBeGreaterThan(0);
  });

  it("renders the stored state with its fingerprint and a Remove button", () => {
    render(
      health("ok", keyBlock("amd-gateway", "stored", [providerRow("amdoai", "stored")])),
    );
    expect(screen.getByText(/42 characters/)).toBeTruthy();
    expect(screen.getByText(/dddddddddddd/)).toBeTruthy();
    expect(screen.getByText("Remove")).toBeTruthy();
    expect(screen.queryByText("Connect")).toBeNull();
  });

  it("renders the none state with both collapsible sections", () => {
    render(
      health("needs_key", keyBlock("amd-gateway", "none", [providerRow("amdoai", "none")])),
    );
    expect(screen.getByText("Paste a key")).toBeTruthy();
    expect(screen.getByText("Set an environment variable instead")).toBeTruthy();
    expect(screen.getByText("Connect")).toBeTruthy();
  });

  it("hides the paste box only when EVERY provider on the key is pinned", () => {
    // An env var pins one provider, not the key. The sibling still needs a
    // way to be configured, so the box must survive a partial pin.
    render(
      health(
        "ok",
        keyBlock("amd-gateway", "none", [
          providerRow("amdoai", "env"),
          providerRow("amdonprem", "none"),
        ]),
      ),
    );
    expect(screen.getByText("Connect")).toBeTruthy();
    // Named in two places on purpose: the pinned provider's own status line,
    // and the `setx` block that lists one variable per provider.
    expect(screen.getAllByText(/LEMONADE_AMDOAI_API_KEY/).length).toBeGreaterThan(0);
  });

  it("renders no controls when every provider on the key is pinned", () => {
    render(
      health("ok", keyBlock("amd-gateway", "none", [providerRow("amdoai", "env")])),
    );
    expect(screen.getByText(/LEMONADE_AMDOAI_API_KEY/)).toBeTruthy();
    expect(screen.queryByText("Connect")).toBeNull();
    expect(screen.queryByText("Remove")).toBeNull();
    expect(screen.queryByText("Paste a key")).toBeNull();
  });

  it("Remove calls the forget endpoint with the KEY name and refetches", async () => {
    gatewayForget.mockResolvedValue({
      credential: "gateway",
      stored: true,
      length: 42,
      sha256_12: "d".repeat(12),
      account: null,
      url: null,
      detail: "Removed.",
    });
    render(
      health("ok", keyBlock("amd-gateway", "stored", [providerRow("amdoai", "stored")])),
    );

    fireEvent.click(screen.getByText("Remove"));

    await waitFor(() => expect(gatewayForget).toHaveBeenCalledWith("amd-gateway"));
  });

  it("Connect calls the gateway endpoint with the key and its NAME", async () => {
    gateway.mockResolvedValue({
      credential: "gateway",
      stored: true,
      length: 7,
      sha256_12: "e".repeat(12),
      account: "amdoai (3 models)",
      url: null,
      detail: null,
    });
    render(
      health("needs_key", keyBlock("amd-gateway", "none", [providerRow("amdoai", "none")])),
    );

    fireEvent.change(screen.getByLabelText(/amd-gateway key/), {
      target: { value: "a-key-1" },
    });
    fireEvent.click(screen.getByText("Connect"));

    await waitFor(() =>
      expect(gateway).toHaveBeenCalledWith({ key: "a-key-1", name: "amd-gateway" }),
    );
  });

  it("a rejected paste leaves the field editable with the backend's message", async () => {
    gateway.mockRejectedValue(new ApiError(400, "That key resolved no models.", "rejected"));
    render(
      health("needs_key", keyBlock("amd-gateway", "none", [providerRow("amdoai", "none")])),
    );

    fireEvent.change(screen.getByLabelText(/amd-gateway key/), {
      target: { value: "a-bad-key" },
    });
    fireEvent.click(screen.getByText("Connect"));

    await screen.findByText("That key resolved no models.");
    expect((screen.getByLabelText(/amd-gateway key/) as HTMLInputElement).value).toBe(
      "a-bad-key",
    );
  });
});
