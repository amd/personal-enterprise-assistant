// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, within, waitFor } from "@testing-library/react";
import { invoke } from "@tauri-apps/api/core";
import pkg from "../../../package.json";
import { DEMO_MODE_KEY } from "../../hooks/useDemoMode";
import type { ModelStatus } from "../../lib/types";
import { api, ApiError } from "../../lib/api";
import { renderWithClient } from "../../test/renderWithClient";
import { AboutSection, SettingsView } from "./SettingsView";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));

describe("AboutSection", () => {
  // The reason the section exists: a release has to be identifiable from
  // inside the app, by someone reading it back over a call.
  it("names the app and the version it is running", () => {
    render(<AboutSection />);

    const version = screen.getByText(pkg.version);
    expect(version.parentElement?.textContent).toBe(`Chief of Staff ${pkg.version}`);
    expect(version.classList.contains("text-sm")).toBe(true);
  });

  // Not a literal in the component: the release bumps five files, and a
  // hand-written sixth is the one that would go stale.
  it("takes the version from the build rather than a literal", () => {
    render(<AboutSection />);

    expect(screen.getByText(new RegExp(`\\b${pkg.version.replace(/\./g, "\\.")}\\b`))).toBeTruthy();
  });
});

describe("SettingsView", () => {
  it("exports support logs on request and shows the file to attach", async () => {
    const path = "C:\\Users\\Example\\Downloads\\support.log";
    const save = vi.spyOn(api, "exportSupportLogs").mockResolvedValue({ path });
    try {
      renderWithClient(<SettingsView />);
      fireEvent.click(screen.getByRole("button", { name: "About" }));
      expect(save).not.toHaveBeenCalled();
      const button = screen.getByRole<HTMLButtonElement>("button", { name: "Export support logs" });
      fireEvent.click(button);
      expect(button.disabled).toBe(true);
      expect(await screen.findByText(path)).toBeTruthy();
      expect(screen.getByRole("status").textContent).toMatch(/attach/i);
      expect(save).toHaveBeenCalledTimes(1);
      expect(button.disabled).toBe(false);
    } finally {
      save.mockRestore();
    }
  });

  it("distinguishes an empty log window from an export failure and allows retry", async () => {
    const save = vi.spyOn(api, "exportSupportLogs")
      .mockRejectedValueOnce(new ApiError(404, "No service logs are available for the last 24 hours."))
      .mockRejectedValueOnce(new ApiError(500, "Internal detail"));
    try {
      render(<AboutSection />);
      const button = screen.getByRole("button", { name: "Export support logs" });
      fireEvent.click(button);
      expect(await screen.findByText(/No service logs.*24 hours/)).toBeTruthy();
      fireEvent.click(button);
      expect((await screen.findByRole("alert")).textContent).toMatch(/Could not export support logs/);
      expect(screen.queryByText(/No service logs/)).toBeNull();
      expect(screen.queryByText(/Internal detail/)).toBeNull();
    } finally {
      save.mockRestore();
    }
  });

  it("switches job assignments from Models with Demo off", async () => {
    const local = "local-model";
    const cloud = "example.chat-model";
    localStorage.setItem("cos.routingProfiles.v1", JSON.stringify({
      selected: "balanced", overrides: { turbo: { classify: cloud } },
    }));
    const statusFor = (model: string): ModelStatus => ({
      cloud_provider: "example",
      assignments: [{ tag: "classify", target: model, model, placement: model === local ? "local" : "cloud",
        last_used: null, overridden: model !== local }],
      available: [local, cloud].map((name) => ({
        model: name, placement: name === local ? "local" : "cloud",
        downloaded: true, recipe: name === local ? "llamacpp" : "cloud",
      })),
    });
    const models = vi.spyOn(api, "models").mockResolvedValue(statusFor(local));
    const assign = vi.spyOn(api, "assignModel").mockImplementation(async (_tag, model) => statusFor(model));
    const reset = vi.spyOn(api, "resetModel").mockResolvedValue(statusFor(local));
    try {
      renderWithClient(<SettingsView />);
      expect(screen.getByRole<HTMLInputElement>("checkbox", { name: "Demo" }).checked).toBe(false);
      fireEvent.click(screen.getByRole("button", { name: "Models" }));
      fireEvent.click(await screen.findByRole("button", { name: "Turbo" }));
      await waitFor(() => expect(assign).toHaveBeenCalledWith("classify", cloud));
      const balanced = screen.getByRole<HTMLButtonElement>("button", { name: "Balanced" });
      await waitFor(() => expect(balanced.disabled).toBe(false));
      fireEvent.click(balanced);
      await waitFor(() => expect(reset).toHaveBeenCalledWith("classify"));
    } finally {
      reset.mockRestore();
      assign.mockRestore();
      models.mockRestore();
    }
  });

  it("shows the Choose folder action with its readable label in Files", async () => {
    const scopes = vi.spyOn(api, "scopes").mockResolvedValue([]);
    try {
      renderWithClient(<SettingsView />);
      fireEvent.click(screen.getByRole("button", { name: "Files" }));
      expect(await screen.findByRole("button", { name: "Choose folder..." })).toBeTruthy();
    } finally {
      scopes.mockRestore();
    }
  });

  it("does not offer a web search setting or model picker", () => {
    renderWithClient(<SettingsView />);
    const nav = screen.getByRole("navigation", { name: "Settings sections" });
    expect(within(nav).queryByRole("button", { name: "Web search" })).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Search model" })).toBeNull();
  });

  it("places Demo under Appearance and preserves its choice across navigation", () => {
    renderWithClient(<SettingsView />);

    const nav = screen.getByRole("navigation", { name: "Settings sections" });
    expect(within(nav).queryByRole("button", { name: "Demo" })).toBeNull();
    const appearance = screen.getByRole("region", { name: "Appearance" });
    expect(within(appearance).getByRole("heading", { name: "Demo", level: 3 })).toBeTruthy();
    const toggle = within(appearance).getByRole<HTMLInputElement>("checkbox", { name: "Demo" });
    expect(toggle.checked).toBe(false);

    fireEvent.click(screen.getByText("Off"));
    expect(toggle.checked).toBe(true);
    expect(window.localStorage.getItem(DEMO_MODE_KEY)).toBe("1");

    fireEvent.click(within(nav).getByRole("button", { name: "About" }));
    fireEvent.click(within(nav).getByRole("button", { name: "Appearance" }));
    expect(screen.getByRole<HTMLInputElement>("checkbox", { name: "Demo" }).checked).toBe(true);

    fireEvent.click(screen.getByText("On"));
    expect(screen.getByRole<HTMLInputElement>("checkbox", { name: "Demo" }).checked).toBe(false);
    expect(window.localStorage.getItem(DEMO_MODE_KEY)).toBeNull();
  });

  it("opens on Appearance and shows only the selected one", () => {
    renderWithClient(<SettingsView />);

    const nav = screen.getByRole("navigation", { name: "Settings sections" });
    expect(nav.querySelector('[aria-current="page"]')?.textContent).toBe("Appearance");
    expect(screen.queryByText(pkg.version)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "About" }));

    expect(screen.getByRole("button", { name: "About" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByText(pkg.version)).toBeTruthy();
  });

  it("lists its sections alphabetically", () => {
    renderWithClient(<SettingsView />);

    const labels = Array.from(
      screen.getByRole("navigation", { name: "Settings sections" }).querySelectorAll("button"),
    ).map((b) => b.textContent ?? "");
    expect(labels).toEqual([...labels].sort((a, b) => a.localeCompare(b)));
    expect(labels).toContain("Onboarding");
  });
});


it("shows the backend state and refreshes it after stopping the backend", async () => {
  let running = true;
  const bridge = vi.mocked(invoke);
  bridge.mockImplementation(async (command) => {
    if (command === "backend_controls") {
      return { running, stopOnClose: false, development: false };
    }
    if (command === "stop_backend") {
      running = false;
      return undefined;
    }
    return undefined;
  });

  try {
    renderWithClient(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "General" }));
    const setting = await screen.findByRole<HTMLInputElement>("checkbox", {
      name: "Stop backend when the app closes",
    });
    expect(setting.checked).toBe(false);
    expect(await screen.findByText("Running")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Stop backend" }));
    expect(await screen.findByText("Stopped")).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Stop backend" }).disabled).toBe(true);
  } finally {
    bridge.mockReset();
  }
});


it("lets development builds turn off stop on close", async () => {
  const bridge = vi.mocked(invoke);
  let stopOnClose = true;
  bridge.mockImplementation(async (command, args) => {
    if (command === "set_stop_backend_on_close") {
      stopOnClose = (args as { enabled: boolean }).enabled;
    }
    return { running: true, stopOnClose, development: true };
  });
  try {
    renderWithClient(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "General" }));
    await screen.findByText("Running");
    const setting = screen.getByRole<HTMLInputElement>("checkbox", {
      name: "Stop backend when the app closes",
    });
    expect(setting.checked).toBe(true);
    expect(setting.disabled).toBe(false);
    fireEvent.click(setting);
    await screen.findByRole("checkbox", { name: "Stop backend when the app closes", checked: false });
    expect(bridge).toHaveBeenCalledWith("set_stop_backend_on_close", { enabled: false });
  } finally {
    bridge.mockReset();
  }
});

it("saves the installed release preference and reads it back", async () => {
  let stopOnClose = false;
  const bridge = vi.mocked(invoke);
  bridge.mockImplementation(async (command, args) => {
    if (command === "set_stop_backend_on_close") {
      stopOnClose = (args as { enabled: boolean }).enabled;
    }
    return { running: true, stopOnClose, development: false };
  });
  try {
    renderWithClient(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "General" }));
    await screen.findByText("Running");
    const setting = screen.getByRole<HTMLInputElement>("checkbox", {
      name: "Stop backend when the app closes",
    });
    expect(setting.checked).toBe(false);
    fireEvent.click(setting);
    await screen.findByRole("checkbox", { name: "Stop backend when the app closes", checked: true });
    expect(stopOnClose).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "About" }));
    fireEvent.click(screen.getByRole("button", { name: "General" }));
    expect(await screen.findByRole("checkbox", {
      name: "Stop backend when the app closes",
      checked: true,
    })).toBeTruthy();
  } finally {
    bridge.mockReset();
  }
});
