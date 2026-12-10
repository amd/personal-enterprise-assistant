// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { UpdateControls, UpdateNotice, UpdateProvider } from "./Updates";

const { check, relaunch, native, invoke } = vi.hoisted(() => ({
  check: vi.fn(), relaunch: vi.fn(), native: vi.fn(), invoke: vi.fn(),
}));
vi.mock("@tauri-apps/api/core", async (original) => ({
  ...(await original<typeof import("@tauri-apps/api/core")>()), isTauri: native, invoke,
}));
vi.mock("@tauri-apps/plugin-updater", () => ({ check }));
vi.mock("@tauri-apps/plugin-process", () => ({ relaunch }));

beforeEach(() => { check.mockReset(); relaunch.mockReset(); invoke.mockReset(); native.mockReturnValue(false); });

function mount() {
  return render(
    <UpdateProvider enabled startupDelayMs={0}>
      <p>The app remains available</p>
      <UpdateControls />
      <UpdateNotice />
    </UpdateProvider>,
  );
}

describe("updates", () => {
  it("defers the notice while keeping installation available in Settings About", async () => {
    const downloadAndInstall = vi.fn().mockResolvedValue(undefined);
    check.mockResolvedValue({ version: "0.2.4", downloadAndInstall, close: vi.fn() });
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(screen.queryByRole("complementary", { name: "Application update" })).toBeNull();
    expect(screen.getByText("The app remains available")).toBeTruthy();
    expect(downloadAndInstall).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Install and restart" }));
    await waitFor(() => expect(downloadAndInstall).toHaveBeenCalledOnce());
  });

  it("reminds again at the six-hour check after Not now", async () => {
    const downloadAndInstall = vi.fn();
    check.mockResolvedValue({ version: "0.2.4", downloadAndInstall, close: vi.fn() });
    vi.useFakeTimers();
    let view: ReturnType<typeof mount> | undefined;
    try {
      view = mount();
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      fireEvent.click(screen.getByRole("button", { name: "Not now" }));
      await act(async () => { await vi.advanceTimersByTimeAsync(6 * 60 * 60 * 1000 - 1); });
      expect(screen.queryByRole("button", { name: "Not now" })).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(screen.getByRole("button", { name: "Not now" })).toBeTruthy();
      expect(downloadAndInstall).not.toHaveBeenCalled();
    } finally { view?.unmount(); vi.useRealTimers(); }
  });

  it("checks automatically but waits for the user before downloading", async () => {
    const downloadAndInstall = vi.fn().mockResolvedValue(undefined);
    check.mockResolvedValue({ version: "0.2.4", downloadAndInstall, close: vi.fn() });
    mount();
    expect((await screen.findAllByText("Version 0.2.4 is available.")).length).toBe(2);
    expect(downloadAndInstall).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole("button", { name: "Install and restart" })[0]);
    await waitFor(() => expect(relaunch).toHaveBeenCalledOnce());
    expect(downloadAndInstall).toHaveBeenCalledOnce();
    expect(downloadAndInstall).toHaveBeenCalledWith(expect.any(Function), { timeout: 1800000 });
  });

  it("keeps the app usable when the release host cannot be reached and allows retry", async () => {
    check.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(null);
    mount();
    expect(await screen.findByText(/Could not check for updates/)).toBeTruthy();
    expect(screen.getByText("The app remains available")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Check for updates" }));
    expect(await screen.findByText("You're up to date.")).toBeTruthy();
    expect(relaunch).not.toHaveBeenCalled();
  });

  it("does not restart when download or signature verification fails", async () => {
    check.mockResolvedValueOnce({
      version: "0.2.4", close: vi.fn(),
      downloadAndInstall: vi.fn().mockRejectedValue(new Error("signature mismatch")),
    }).mockResolvedValueOnce(null);
    mount();
    await screen.findAllByText("Version 0.2.4 is available.");
    fireEvent.click(screen.getAllByRole("button", { name: "Install and restart" })[0]);
    expect(await screen.findAllByText(/failed signature verification/)).toHaveLength(2);
    expect(screen.getAllByRole("link", { name: /Download the MSI/ })[0].getAttribute("href"))
      .toBe(import.meta.env.VITE_MSI_RELEASES_URL || "https://github.com/amd/chief-of-staff/releases");
    expect(relaunch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Check for updates" }));
    expect(await screen.findByText("You're up to date.")).toBeTruthy();
  });

  it("uses the native distribution's verified release page when a check fails", async () => {
    native.mockReturnValue(true);
    invoke.mockResolvedValue("https://example.test/org/repo/releases");
    check.mockRejectedValue(new Error("offline"));
    mount();
    const link = await screen.findByRole("link", { name: /Download the MSI/ });
    expect(link.getAttribute("href")).toBe("https://example.test/org/repo/releases");
    expect(invoke).toHaveBeenCalledWith("update_releases_page");
  });

  it("withholds the manual download link when the installed route is invalid", async () => {
    native.mockReturnValue(true);
    invoke.mockResolvedValue(null);
    check.mockRejectedValue(new Error("empty endpoints"));
    mount();
    expect(await screen.findByText("Ask your administrator for the signed MSI.")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Download the MSI/ })).toBeNull();
  });

  it("does not contact the updater in browser previews", async () => {
    render(<UpdateProvider enabled={false} startupDelayMs={0}><UpdateControls /></UpdateProvider>);
    expect(screen.getByText("Updates are available in the installed app.")).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(check).not.toHaveBeenCalled();
  });
});
