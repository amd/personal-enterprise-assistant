// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi } from "vitest";
import { act, screen, fireEvent, within, waitFor } from "@testing-library/react";
import { invoke } from "@tauri-apps/api/core";
import pkg from "../../../package.json";
import { DEMO_MODE_KEY } from "../../hooks/useDemoMode";
import type { ModelStatus } from "../../lib/types";
import { api } from "../../lib/api";
import { renderWithClient } from "../../test/renderWithClient";
import { AboutSection, SettingsView } from "./SettingsView";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));

// Keep status refreshes off the native bridge used by the support log tests.
vi.spyOn(api, "status").mockRejectedValue(new Error("Offline"));

describe("AboutSection", () => {
  it.each([
    { running_as: "sample-user", label: "Personal Enterprise Assistant is running for sample-user" },
    { running_as: null, label: "Account unavailable" },
  ])("shows the running account or a fallback for $running_as", ({ running_as, label }) => {
    renderWithClient(<AboutSection />, [[["status"], { running_as }]]);
    expect(screen.getByText(label)).toBeTruthy();
  });

  // The reason the section exists: a release has to be identifiable from
  // inside the app, by someone reading it back over a call.
  it("names the app and the version it is running", () => {
    renderWithClient(<AboutSection />);

    const version = screen.getByText(pkg.version);
    expect(version.parentElement?.textContent).toBe(`Personal Enterprise Assistant ${pkg.version}`);
    expect(version.classList.contains("text-sm")).toBe(true);
  });

  // Not a literal in the component: the release bumps five files, and a
  // hand-written sixth is the one that would go stale.
  it("takes the version from the build rather than a literal", () => {
    renderWithClient(<AboutSection />);

    expect(screen.getByText(new RegExp(`\\b${pkg.version.replace(/\./g, "\\.")}\\b`))).toBeTruthy();
  });
});

describe("SettingsView", () => {
  it("opens the longer sync from its own section", async () => {
    renderWithClient(<SettingsView />);
    fireEvent.click(screen.getByRole("button", { name: "Sync" }));
    expect(await screen.findByRole("button", { name: "Sync now" })).toBeTruthy();
  });

  const report = vi.spyOn(api, "desktopAction").mockResolvedValue(undefined);
  it("selects the actual service log path for attaching without Explorer", async () => {
    const path = "C:\\Example Folder\\logs\\cos.log";
    vi.mocked(invoke).mockResolvedValueOnce(path);
    renderWithClient(<AboutSection />);
    const field = await screen.findByDisplayValue<HTMLInputElement>(path);
    fireEvent.click(field);
    expect(field.readOnly).toBe(true);
    expect(field.selectionStart).toBe(0);
    expect(field.selectionEnd).toBe(path.length);
  });

  it("opens the live log directly without exporting a copy", async () => {
    vi.mocked(invoke).mockResolvedValueOnce(null).mockResolvedValueOnce(true);
    renderWithClient(<AboutSection />);
    expect(screen.queryByRole("button", { name: /Export support logs/ })).toBeNull();
    expect(screen.getByDisplayValue(/cos\.log/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open log file" }));
    expect(invoke).toHaveBeenCalledWith("open_service_log");
    await waitFor(() => expect(report).toHaveBeenLastCalledWith(
      "open_log", expect.stringMatching(/^[0-9a-f]{32}$/), "launched", expect.any(Number),
    ));
    expect(report.mock.calls.at(-2)).toEqual([
      "open_log", report.mock.calls.at(-1)?.[1], "started", expect.any(Number),
    ]);
  });

  it("selects the live log in Explorer while keeping the editor available", async () => {
    vi.mocked(invoke).mockResolvedValueOnce(null).mockResolvedValueOnce(true);
    renderWithClient(<AboutSection />);
    fireEvent.click(screen.getByRole("button", { name: "Show in File Explorer" }));
    expect(invoke).toHaveBeenCalledWith("reveal_service_log");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Open log file" }).disabled).toBe(false);
    await waitFor(() => expect(report).toHaveBeenLastCalledWith(
      "reveal_log", expect.any(String), "launched", expect.any(Number),
    ));
  });

  it.each([
    ["Open log file", "Show in File Explorer"],
    ["Show in File Explorer", "Open log file"],
  ])("disables only %s for one second without changing its label", async (label, other) => {
    vi.useFakeTimers();
    try {
      vi.mocked(invoke).mockResolvedValueOnce(null).mockResolvedValueOnce(true);
      renderWithClient(<AboutSection />);
      const button = screen.getByRole<HTMLButtonElement>("button", { name: label });
      fireEvent.click(button);
      expect(button.textContent).toBe(label);
      await act(async () => { await vi.advanceTimersByTimeAsync(999); });
      expect(button.disabled).toBe(true);
      expect(screen.getByRole<HTMLButtonElement>("button", { name: other }).disabled).toBe(false);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(button.disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("allows retry at one second and ignores an older launch failure", async () => {
    vi.useFakeTimers();
    try {
      let finish!: (found: boolean) => void;
      vi.mocked(invoke).mockResolvedValueOnce(null)
        .mockReturnValueOnce(new Promise<boolean>((resolve) => { finish = resolve; }))
        .mockResolvedValueOnce(true);
      renderWithClient(<AboutSection />);
      const button = screen.getByRole<HTMLButtonElement>("button", { name: "Show in File Explorer" });
      fireEvent.click(button);
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(button.disabled).toBe(false);
      await act(async () => { fireEvent.click(button); });
      await act(async () => { finish(false); });
      expect(screen.queryByRole("alert")).toBeNull();
      expect(button.disabled).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("allows retry after a stalled launch and ignores its late result", async () => {
    vi.useFakeTimers();
    try {
      let finish!: (found: boolean) => void;
      vi.mocked(invoke).mockResolvedValueOnce(null).mockReturnValueOnce(new Promise<boolean>((resolve) => { finish = resolve; }));
      renderWithClient(<AboutSection />);
      const show = screen.getByRole<HTMLButtonElement>("button", { name: "Open log file" });
      fireEvent.click(show);
      expect(show.disabled).toBe(true);
      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
      expect(screen.getByRole("alert").textContent).toContain("too long to open");
      expect(show.disabled).toBe(false);
      vi.mocked(invoke).mockResolvedValueOnce(true);
      await act(async () => { fireEvent.click(show); });
      await act(async () => { finish(false); });
      expect(screen.queryByRole("alert")).toBeNull();
      expect(show.disabled).toBe(true);
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(show.disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the log location visible if the editor fails to launch", async () => {
    vi.mocked(invoke).mockResolvedValueOnce(null).mockRejectedValueOnce(new Error("unavailable"));
    renderWithClient(<AboutSection />);
    fireEvent.click(screen.getByRole("button", { name: "Open log file" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/live service log/);
    expect(screen.getByDisplayValue(/cos\.log/)).toBeTruthy();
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
        last_used: null, overridden: model !== local, source: model === local ? "build" : "override" }],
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
    expect(api.desktopAction).toHaveBeenLastCalledWith(
      "settings_open", expect.any(String), "ok", 0, "appearance",
    );
    expect(screen.queryByText(pkg.version)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "About" }));

    expect(screen.getByRole("button", { name: "About" }).getAttribute("aria-current")).toBe("page");
    expect(api.desktopAction).toHaveBeenLastCalledWith(
      "settings_section", expect.any(String), "ok", 0, "about",
    );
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
