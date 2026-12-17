// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ON_PREM_PROVIDER } from "./tiers";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithClient } from "../../test/renderWithClient";
import { RoutingProfiles, WorkerEndpoints } from "./WorkerEndpoints";
import { modelLabel } from "../modelLabel";
import { useSyncState } from "../SyncListener";
import { api } from "../../lib/api";

const onPremModel = `${ON_PREM_PROVIDER}.summarizer`;

vi.mock("../../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      models: vi.fn(),
      usage: vi.fn(),
      assignModel: vi.fn(),
      resetModel: vi.fn(),
      selectRoutingProfile: vi.fn(),
      importRoutingProfiles: vi.fn(),
    },
  };
});

// `useSyncState` reads a context fed by the SSE stream, which this file has no
// business standing up. Mocked to an idle run by default, so only the tests
// that care about live traffic say anything about it.
vi.mock("../SyncListener", () => ({ useSyncState: vi.fn() }));

const models = vi.mocked(api.models);
const usage = vi.mocked(api.usage);
const assignModel = vi.mocked(api.assignModel);
const selectRoutingProfile = vi.mocked(api.selectRoutingProfile);
const syncState = vi.mocked(useSyncState);

const IDLE = { running: false, skipped: false, lastOutcome: "", live: null };

/** One in-flight stage, shaped as `stage_log.py` writes it: `duration_ms` is 0
 * until exit and `tag` is blank until completion, so the stage NAME is what
 * `runningTags` resolves it by (`tiers.ts: STAGE_TAG`). */
function liveStage(name: string) {
  return {
    kind: "sync",
    id: "run-1",
    started_at: "2026-10-14T07:00:00Z",
    duration_ms: 0,
    thread_id: "",
    stages: [
      {
        stage: name,
        tag: "",
        duration_ms: 0,
        outcome: "ok",
        model: "",
        placement: "",
        seq: 0,
        started_at: "2026-10-14T07:00:00Z",
        calls: 0,
        cached_input_tokens: 0,
        default_used: false,
        error: "",
        input_tokens: 0,
        items_in: 0,
        items_out: 0,
        output_tokens: 0,
      },
    ],
  };
}

/** An existing installation with personal assignments across three endpoints. */
const STATUS = {
  cloud_provider: "example",
  assignments: [
    { tag: "classify", target: "local-model", model: "local-model", placement: "local", last_used: null },
    { tag: "extract", target: "local-model", model: "local-model", placement: "local", last_used: null },
    { tag: "associate", target: "example.chat-model", model: "chat-model", placement: "cloud", last_used: null },
    { tag: "dictate", target: "whisper-base", model: "whisper-base", placement: "local", last_used: null },
    { tag: "summarize", target: onPremModel, model: "summarizer", placement: "cloud", last_used: null },
    { tag: "rank", target: "example.chat-model", model: "chat-model", placement: "cloud", last_used: null },
    { tag: "code_review", target: "example.chat-model", model: "chat-model", placement: "cloud", last_used: null },
    { tag: "chat", target: "example.chat-model", model: "chat-model", placement: "cloud", last_used: null },
  ],
  available: [
    { model: "local-model", placement: "local", downloaded: true, recipe: "llamacpp" },
    { model: onPremModel, placement: "cloud", downloaded: true, recipe: "cloud" },
    { model: "example.chat-model", placement: "cloud", downloaded: true, recipe: "cloud" },
  ],
};

function usageReport(byTag: unknown[]) {
  return { days: 7, by_tag: byTag, by_day: [], by_model: [], runs: [] };
}

beforeEach(() => {
  vi.clearAllMocks();
  const personal = Object.fromEntries(STATUS.assignments.map((row) => [row.tag, row.target]));
  const turbo = { ...personal, classify: "example.chat-model", extract: "example.chat-model", summarize: "example.chat-model" };
  localStorage.setItem("cos.routingProfiles.v1", JSON.stringify({
    selected: "balanced",
    overrides: {
      balanced: personal, turbo,
      private: { ...personal, associate: onPremModel, rank: "local-model",
        code_review: "local-model", chat: "local-model" },
    },
  }));
  models.mockResolvedValue(STATUS as never);
  usage.mockResolvedValue(usageReport([]) as never);
  syncState.mockReturnValue(IDLE as never);
});

describe("WorkerEndpoints", () => {
  it("activates a server-owned profile with one request", async () => {
    const managed = {
      ...STATUS,
      routing: {
        selected: "balanced",
        default_profile: "balanced",
        browser_imported: true,
      },
      assignments: STATUS.assignments
        .filter((row) => row.tag !== "dictate")
        .map((row) => ({ ...row, source: "deployment", overridden: false })),
    };
    const turbo = {
      ...managed,
      routing: { ...managed.routing, selected: "turbo" },
      assignments: managed.assignments.map((row) => ({
        ...row,
        target: "example.chat-model",
        model: "chat-model",
        placement: "cloud",
        source: "deployment",
      })),
    };
    models.mockResolvedValue(managed as never);
    selectRoutingProfile.mockResolvedValue(turbo as never);

    renderWithClient(<WorkerEndpoints />);
    fireEvent.click(await screen.findByRole("button", { name: "Turbo" }));

    await waitFor(() => expect(selectRoutingProfile).toHaveBeenCalledWith("turbo"));
    expect(selectRoutingProfile).toHaveBeenCalledTimes(1);
    expect(assignModel).not.toHaveBeenCalled();
    expect(api.resetModel).not.toHaveBeenCalled();
    expect(await screen.findByText("Balanced is the installation default.")).toBeTruthy();
  });

  it("shows the server's default source and unavailable assignment reason", async () => {
    models.mockResolvedValue({
      ...STATUS,
      routing: {
        selected: "balanced",
        default_profile: "balanced",
        browser_imported: true,
      },
      assignments: STATUS.assignments
        .filter((row) => row.tag !== "dictate")
        .map((row) => row.tag === "chat"
          ? { ...row, source: "override", available: false, error: "Reconnect the original gateway account." }
          : { ...row, source: "deployment", available: true }),
    } as never);

    renderWithClient(<WorkerEndpoints />);

    expect((await screen.findAllByText("Installation default")).length).toBeGreaterThan(0);
    expect(screen.getByText("Personal choice")).toBeTruthy();
    expect(screen.getByTitle("Reconnect the original gateway account.")).toBeTruthy();
  });

  it("shows a saved model waiting for validation without moving its live endpoint", async () => {
    const reason = "Reconnect the original gateway account to verify this saved choice.";
    models.mockResolvedValue({
      ...STATUS,
      routing: {
        selected: "balanced",
        default_profile: "balanced",
        browser_imported: true,
      },
      assignments: STATUS.assignments
        .filter((row) => row.tag !== "dictate")
        .map((row) => row.tag === "chat"
          ? {
            ...row,
            source: "override",
            pending_model: "legacy-gateway.model",
            error: reason,
          }
          : { ...row, source: "deployment" }),
    } as never);

    renderWithClient(<WorkerEndpoints />);

    const picker = await screen.findByRole("button", { name: "Model assigned to chat" });
    expect(within(picker).getByText(modelLabel("legacy-gateway.model"))).toBeTruthy();
    expect(screen.getByTitle(reason)).toBeTruthy();
    expect(screen.getAllByText("Cloud").length).toBeGreaterThan(0);
  });

  it("reassigns the inherited model when it clears a saved pending choice", async () => {
    const unresolved = {
      ...STATUS,
      routing: {
        selected: "balanced",
        default_profile: "balanced",
        browser_imported: true,
      },
      assignments: STATUS.assignments
        .filter((row) => row.tag !== "dictate")
        .map((row) => row.tag === "chat"
          ? { ...row, source: "override", pending_model: "legacy-gateway.model", error: "Reconnect the original gateway account." }
          : { ...row, source: "deployment" }),
    };
    const resolved = {
      ...unresolved,
      assignments: unresolved.assignments.map((row) => row.tag === "chat"
        ? { ...row, source: "deployment", pending_model: null, error: null }
        : row),
    };
    models.mockResolvedValue(unresolved as never);
    assignModel.mockResolvedValue(resolved as never);

    renderWithClient(<WorkerEndpoints />);

    fireEvent.click(await screen.findByRole("button", { name: "Model assigned to chat" }));
    fireEvent.click(await screen.findByRole("option", { name: /example\.chat-model/ }));

    await waitFor(() => expect(assignModel).toHaveBeenCalledWith("chat", "example.chat-model"));
  });

  it("puts each job under the machine its current model runs on", async () => {
    renderWithClient(<WorkerEndpoints />);

    const laptop = within(await screen.findByRole("group", { name: "This laptop" }));
    const onprem = within(await screen.findByRole("group", { name: "On-prem server" }));
    const cloud = within(await screen.findByRole("group", { name: "Cloud" }));

    // The columns no longer carry per-job rows -- just the load readout --
    // so "which machine" is checked on the JOBS section below, not here.
    expect(laptop.getByText("Active")).toBeTruthy();
    expect(onprem.getByText("Active")).toBeTruthy();
    expect(cloud.getByText("Active")).toBeTruthy();

    const jobs = screen.getByText("Jobs").closest("div")!.parentElement!;
    const jobsScope = within(jobs);
    expect(jobsScope.getByText("Data ingestion")).toBeTruthy();
    expect(jobsScope.getByText("Summarizing")).toBeTruthy();
    expect(jobsScope.getByText("Ranking sources")).toBeTruthy();
    expect(jobsScope.getByText("Chat")).toBeTruthy();
  });

  it("shows seven active jobs and hides the legacy cleanup assignment", async () => {
    renderWithClient(<WorkerEndpoints />);
    await screen.findByRole("group", { name: "This laptop" });

    expect(screen.queryByRole("button", { name: "Model assigned to dictate" })).toBeNull();
    expect(await screen.findByText(/7 jobs .* 3 endpoints/)).toBeTruthy();
    // The two tags with no entry in `ACTIVITY` fall back to sentence case
    // rather than announcing themselves as the unhandled case.
    expect(screen.getByText("Code review")).toBeTruthy();
    // The visible text puts the model suffix first and retains its provider
    // account, so duplicate model names from separate accounts stay distinct.
    expect(screen.getAllByText(modelLabel("example.chat-model", "cloud")).length).toBe(4);
    expect(screen.getByText(modelLabel(onPremModel, "cloud"))).toBeTruthy();
  });

  it("keeps an empty column instead of dropping it, and dims it", async () => {
    models.mockResolvedValue({
      ...STATUS,
      assignments: STATUS.assignments.filter((row) => !row.target.startsWith(ON_PREM_PROVIDER)),
    } as never);
    renderWithClient(<WorkerEndpoints />);

    const onprem = within(await screen.findByRole("group", { name: "On-prem server" }));
    expect(onprem.getByText("Ready")).toBeTruthy();
    expect(onprem.getByText("0 of 7 jobs · 0%")).toBeTruthy();
  });

  it("flickers only the column whose own job is executing", async () => {
    // The strip was dropped entirely when the JOBS table landed (#129) and is
    // back here. **It runs on live traffic, not on assignment:** `rank` runs
    // on the cloud model in `STATUS`, so the cloud strip is the one that
    // flickers while the laptop's -- equally "Active", with three jobs
    // assigned to it -- stays dark. Driving it from assignment instead left
    // every column flickering all day and was reported as such.
    //
    // Same `runningTags` set the JOBS squares read, which is the point: a
    // column's strip is lit exactly when one of its own job squares is.
    syncState.mockReturnValue({ ...IDLE, running: true, live: liveStage("rank") } as never);
    renderWithClient(<WorkerEndpoints />);

    const cloud = within(await screen.findByRole("group", { name: "Cloud" }));
    const laptop = within(screen.getByRole("group", { name: "This laptop" }));
    // The strip names its own state, so the word is the assertion rather than
    // a count of lit sockets -- which is a coin flip at any single instant
    // (`useFlicker`), and `ActivityLights.test.tsx` already pins the flicker.
    expect(cloud.getByRole("status").getAttribute("aria-label")).toBe("Working");
    expect(laptop.getByRole("status").getAttribute("aria-label")).toBe("Active");
  });

  it("leaves every strip dark while no job is running", async () => {
    renderWithClient(<WorkerEndpoints />);
    const column = await screen.findByRole("group", { name: "This laptop" });

    const strip = within(column).getByRole("status");
    expect(strip.getAttribute("aria-label")).toBe("Active");
    // Genuinely dark, not merely labelled so: `bg-amd-orange` is this tier's
    // lit-socket fill (`tiers.ts: TIER_FILL`). Scoped to the strip, because
    // the same class marks the column's own state dot, which IS lit here.
    expect(strip.querySelectorAll("span.bg-amd-orange").length).toBe(0);
  });

  it("names the silicon and nothing after a middot", async () => {
    // The clause after the middot ("Ryzen AI · runs offline") truncated
    // mid-word in a ~250px column and is gone; the strip sits in that space.
    renderWithClient(<WorkerEndpoints />);
    const laptop = within(await screen.findByRole("group", { name: "This laptop" }));
    const cloud = within(screen.getByRole("group", { name: "Cloud" }));

    expect(laptop.getByText("Ryzen AI")).toBeTruthy();
    expect(cloud.getByText("Cloud gateway")).toBeTruthy();
    expect(screen.queryByText(/runs offline|leaves the machine/)).toBeNull();
  });

  it("renders four columns, including Agent Hub", async () => {
    renderWithClient(<WorkerEndpoints />);
    expect(await screen.findByRole("group", { name: "This laptop" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Agent Hub" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "On-prem server" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Cloud" })).toBeTruthy();
  });

  it("shows local Searching on the laptop", async () => {
    renderWithClient(<WorkerEndpoints />);
    const searching = (await screen.findByText("Searching")).closest("li")!;
    expect(within(searching).getByText("This laptop")).toBeTruthy();
  });

  it("carries no token figure on the columns", async () => {
    // The count lives in the bar's hover card, where it comes with a share
    // of the window and the other jobs on the same machine beside it.
    usage.mockResolvedValue(
      usageReport([
        { tag: "chat", placement: "cloud", input_tokens: 4000, output_tokens: 0, calls: 1, units: 1, cached_input_tokens: 0, fell_through: 0 },
      ]) as never,
    );
    renderWithClient(<WorkerEndpoints />);

    await screen.findByRole("group", { name: "Cloud" });
    expect(screen.queryByText(/\(\s*(?:[\d.]+[KMB]?|--)\s*\)/)).toBeNull();
  });

  it("labels the usage window on the strip itself", async () => {
    renderWithClient(<WorkerEndpoints />);
    expect(await screen.findByText(/^Last \d+ days$/)).toBeTruthy();
  });

  describe("the profile row", () => {
    it("presses the saved Balanced profile", async () => {
      renderWithClient(<WorkerEndpoints />);
      const balanced = await screen.findByRole("button", { name: "Balanced" });
      expect(balanced.getAttribute("aria-pressed")).toBe("true");
      expect(screen.getByRole("button", { name: "Private" }).getAttribute("aria-pressed")).toBe(
        "false",
      );
      expect(screen.getByRole("button", { name: "Turbo" }).getAttribute("aria-pressed")).toBe(
        "false",
      );
    });

    it("shows the active profile's subtitle instead of the generic one", async () => {
      renderWithClient(<WorkerEndpoints />);
      expect(
        await screen.findByText("Balanced profile"),
      ).toBeTruthy();
    });

    it("applies a customized Private profile by reassigning every tag that differs, sequentially", async () => {
      // The real endpoint answers with the whole updated table, not a diff --
      // `useAssignModel`'s `onSuccess` writes that reply straight into the
      // cache (`useApi.ts`). A mock that patches a fresh copy of `STATUS` on
      // every call would make each response undo the ones before it, so this
      // carries the running table forward the same way the backend would.
      let current = STATUS.assignments;
      assignModel.mockImplementation((tag, model) => {
        current = current.map((row) => (row.tag === tag ? { ...row, target: model, model } : row));
        return Promise.resolve({ ...STATUS, assignments: current } as never);
      });
      renderWithClient(<WorkerEndpoints />);

      const button = await screen.findByRole("button", { name: "Private" });
      button.click();

      // Legacy cleanup assignments are never moved.
      await vi.waitFor(() => expect(assignModel).toHaveBeenCalledTimes(4));
      expect(assignModel).not.toHaveBeenCalledWith("dictate", expect.anything());
      expect(assignModel).toHaveBeenCalledWith("rank", "local-model");
      expect(assignModel).toHaveBeenCalledWith("code_review", "local-model");
      expect(assignModel).toHaveBeenCalledWith("chat", "local-model");
      expect(assignModel).toHaveBeenCalledWith("associate", onPremModel);
      expect(assignModel).not.toHaveBeenCalledWith("summarize", expect.anything());

      const button2 = await screen.findByRole("button", { name: "Private" });
      await vi.waitFor(() => expect(button2.getAttribute("aria-pressed")).toBe("true"));
    });

    it("starts on Balanced when there is no saved profile", async () => {
      localStorage.clear();
      models.mockResolvedValue({
        ...STATUS,
        assignments: STATUS.assignments.map((row) =>
          row.tag === "summarize"
            ? { ...row, target: "local-model", model: "local-model", placement: "local" }
            : row,
        ),
      } as never);
      renderWithClient(<WorkerEndpoints />);

      const balanced = await screen.findByRole("button", { name: "Balanced" });
      expect(balanced.getAttribute("aria-pressed")).toBe("true");
      for (const name of ["Private", "Turbo"]) {
        expect(screen.getByRole("button", { name }).getAttribute("aria-pressed")).toBe("false");
      }
    });

    it("grays the columns the new profile leaves idle before any PUT answers", async () => {
      // **The first thing a profile click must do.** `applyProfile` moves
      // seven tags one request at a time and a model that has to load first
      // makes a single one take seconds; until this, the columns were drawn
      // from the live assignments, which still match the profile being left
      // for the whole of that loop -- so clicking Turbo left the laptop,
      // Agent Hub and on-prem columns lit and the user watched nothing
      // happen. The first `PUT` is never resolved here, so what is asserted
      // is strictly what is on screen BEFORE any assignment has landed.
      let release!: (value: unknown) => void;
      assignModel.mockResolvedValue(STATUS as never).mockImplementationOnce(
        () => new Promise((resolve) => { release = resolve; }) as never,
      );
      renderWithClient(<WorkerEndpoints />);

      (await screen.findByRole("button", { name: "Turbo" })).click();

      // `grayscale` is `MachineArt`'s own dimming class, so this is the
      // artwork actually going grey rather than a label claiming it did.
      for (const name of ["Agent Hub", "On-prem server"]) {
        const column = await screen.findByRole("group", { name });
        await vi.waitFor(() => expect(column.querySelector(".grayscale")).toBeTruthy());
        expect(within(column).getByText("0 of 7 jobs · 0%")).toBeTruthy();
      }

      const cloud = await screen.findByRole("group", { name: "Cloud" });
      expect(cloud.querySelector(".grayscale")).toBeNull();
      expect(within(cloud).getByText("7 of 7 jobs · 100%")).toBeTruthy();
      expect(within(cloud).getByText("Active")).toBeTruthy();

      release(STATUS);
    });

    it("reverts the columns to the live assignments when a profile is refused", async () => {
      // The optimistic draw above is for the length of the loop only. Every
      // tag is refused here, so nothing moved -- and the columns must go back
      // to reporting where the jobs actually are rather than leave Turbo's
      // picture on screen. The warning beside the profile row is what says
      // the apply failed; the columns stay honest.
      assignModel.mockRejectedValue(new Error("This model cannot serve code_review."));
      renderWithClient(<WorkerEndpoints />);

      (await screen.findByRole("button", { name: "Turbo" })).click();
      await screen.findByTitle(/stayed where they were/);

      const laptop = await screen.findByRole("group", { name: "This laptop" });
      expect(laptop.querySelector(".grayscale")).toBeNull();
      expect(within(laptop).getByText("Active")).toBeTruthy();
    });

    it("shows the refusal reason once when an assignment is rejected", async () => {
      assignModel.mockRejectedValue(new Error("This model cannot serve code_review."));
      renderWithClient(<WorkerEndpoints />);

      const button = await screen.findByRole("button", { name: "Turbo" });
      button.click();

      // Named jobs, not a bare server sentence: Turbo moves the three eligible tags
      // that are not already on the cloud, all three are refused by the same
      // message, and the tooltip folds them into one sentence rather than
      // repeating it four times (`describeApplyFailures`).
      const warning = await screen.findByTitle(
        "Data ingestion, Searching and Summarizing stayed where they were: " +
          "This model cannot serve code_review.",
      );
      expect(warning).toBeTruthy();
    });
  });

  it("remembers separate job choices across demo, Settings and restart", async () => {
    localStorage.clear();
    const legacy = "example.chat-model";
    const alternate = "Gemma-3-4B-it-GGUF";
    const defaultModel = "local-model";
    const available = [...STATUS.available,
      { model: alternate, placement: "local", recipe: "llamacpp", downloaded: true },
    ];
    const rows = STATUS.assignments.map((row) => ({
      ...row,
      target: row.tag === "extract" ? defaultModel : row.tag === "summarize" ? legacy : row.target,
      placement: row.tag === "summarize" ? "cloud" : row.placement,
      overridden: row.tag === "summarize",
    }));
    function response() {
      return { ...STATUS, assignments: rows.map((row) => ({ ...row })), available } as never;
    }
    function change(tag: string, model: string, overridden: boolean) {
      const row = rows.find((item) => item.tag === tag)!;
      Object.assign(row, { target: model, model, overridden,
        placement: available.find((item) => item.model === model)?.placement ?? "local" });
      return response();
    }
    models.mockImplementation(async () => response());
    assignModel.mockImplementation(async (tag, model) => change(tag, model, true));
    vi.mocked(api.resetModel).mockImplementation(async (tag) => change(tag, defaultModel, false));

    const demo = renderWithClient(<WorkerEndpoints />);
    async function selectProfile(name: string) {
      const button = await screen.findByRole<HTMLButtonElement>("button", { name });
      fireEvent.click(button);
      await waitFor(() => {
        expect(button.getAttribute("aria-pressed")).toBe("true");
        expect(button.disabled).toBe(false);
      });
    }
    await selectProfile("Turbo");
    expect(rows.find((row) => row.tag === "summarize")!.target).toBe("local-model");
    fireEvent.click(screen.getByRole("button", { name: "Model assigned to extract" }));
    fireEvent.click(await screen.findByRole("option", { name: new RegExp(alternate) }));
    await waitFor(() => expect(rows.find((row) => row.tag === "extract")!.target).toBe(alternate));

    demo.unmount();
    renderWithClient(<RoutingProfiles />);
    expect((await screen.findByRole("button", { name: "Turbo" })).getAttribute("aria-pressed")).toBe("true");
    await selectProfile("Balanced");
    expect(rows.find((row) => row.tag === "summarize")!.target).toBe(legacy);
    expect(rows.find((row) => row.tag === "extract")!.target).toBe(defaultModel);
    // Reset a migrated override to Balanced's own recipe, then verify it stays cleared.
    vi.mocked(api.resetModel).mockClear();
    fireEvent.click(screen.getByRole("button", { name: /reset summarize/i }));
    expect(vi.mocked(api.resetModel)).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await waitFor(() => expect(rows.find((row) => row.tag === "summarize")!.target).toBe("local-model"));
    await selectProfile("Turbo");
    expect(rows.find((row) => row.tag === "extract")!.target).toBe(alternate);
    vi.mocked(api.resetModel).mockClear();
    fireEvent.click(screen.getByRole("button", { name: /reset extract/i }));
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await waitFor(() => expect(rows.find((row) => row.tag === "extract")!.target).toBe(defaultModel));
    await selectProfile("Balanced");
    expect(rows.find((row) => row.tag === "summarize")!.target).toBe("local-model");
    await selectProfile("Turbo");
    expect(rows.find((row) => row.tag === "extract")!.target).toBe(defaultModel);
  });

  it("identifies unapplied jobs after reopening Settings and retries only those jobs", async () => {
    let rows = STATUS.assignments;
    models.mockImplementation(async () => ({ ...STATUS, assignments: rows } as never));
    let refuse = true;
    assignModel.mockImplementation(async (tag, target) => {
      if (refuse && tag === "extract") throw new Error("Gateway unavailable");
      rows = rows.map((row) => tag === row.tag ? { ...row, model: target, target, placement: "cloud" } : row);
      return { ...STATUS, assignments: rows } as never;
    });
    const first = renderWithClient(<RoutingProfiles />);
    fireEvent.click(await screen.findByRole("button", { name: "Turbo" }));
    await screen.findByText(/Searching stayed where it was: Gateway unavailable/);
    first.unmount();
    renderWithClient(<RoutingProfiles />);
    expect(await screen.findByText("Assignments differ for Searching.")).toBeTruthy();
    assignModel.mockClear();
    refuse = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry Turbo" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Retry Turbo" })).toBeNull());
    expect(assignModel.mock.calls).toEqual([["extract", "example.chat-model"]]);
  });

  it("keeps a legacy browser override resettable when the service still reports its default", async () => {
    localStorage.setItem("cos.routingProfiles.v1", JSON.stringify({
      selected: "balanced",
      overrides: { balanced: { summarize: onPremModel } },
    }));
    models.mockResolvedValue({
      ...STATUS,
      assignments: STATUS.assignments.map((row) => row.tag === "summarize"
        ? { ...row, target: "local-model", model: "local-model", placement: "local", overridden: false }
        : { ...row, overridden: false }),
    } as never);
    renderWithClient(<RoutingProfiles />);

    fireEvent.click(await screen.findByRole("button", { name: "Reset summarize to profile default" }));

    expect(vi.mocked(api.resetModel)).not.toHaveBeenCalled();
    expect(screen.getAllByRole("button", { name: "Save" })[0].hasAttribute("disabled")).toBe(false);
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);

    await waitFor(() => expect(screen.queryByRole("button", { name: "Reset summarize to profile default" })).toBeNull());
    expect(vi.mocked(api.resetModel)).not.toHaveBeenCalled();
  });

  it("keeps progress in both Save buttons and locks the controls until saving finishes", async () => {
    let release!: (value: unknown) => void;
    assignModel.mockImplementationOnce(
      () => new Promise((resolve) => { release = resolve; }) as never,
    );
    renderWithClient(<RoutingProfiles />);
    const picker = await screen.findByRole("button", { name: "Model assigned to classify" });
    const actions = screen.getAllByRole<HTMLButtonElement>("button", { name: /^(Save|Discard)$/ });
    expect(actions.every((button) => button.disabled)).toBe(true);
    fireEvent.click(picker);
    fireEvent.click(screen.getByRole("option", { name: "example.chat-model" }));
    expect(actions.every((button) => !button.disabled)).toBe(true);
    const saves = screen.getAllByRole("button", { name: "Save" });
    fireEvent.click(saves[0]);
    await waitFor(() => expect(assignModel).toHaveBeenCalled());
    expect(actions.every((button) => button.disabled)).toBe(true);
    expect(picker.hasAttribute("disabled")).toBe(true);
    expect(saves.every((button) => button.querySelector(".animate-spin"))).toBe(true);
    expect(picker.parentElement?.querySelector(".animate-spin")).toBeNull();
    release(STATUS);
    await screen.findByText("No pending changes");
    expect(saves.every((button) => button.textContent === "Save")).toBe(true);
    expect(actions.every((button) => button.disabled)).toBe(true);
    expect(picker.hasAttribute("disabled")).toBe(false);
  });

  it("saves successful staged jobs and retries only a refused job", async () => {
    let current = {
      ...STATUS,
      routing: { selected: "balanced", default_profile: "balanced", browser_imported: true },
      assignments: STATUS.assignments.map((row) => ({ ...row, source: "deployment", overridden: false })),
    };
    let refuseRank = true;
    models.mockResolvedValue(current as never);
    assignModel.mockImplementation(async (tag, model) => {
      if (tag === "rank" && refuseRank) throw new Error("Gateway unavailable");
      const available = current.available.find((item) => item.model === model);
      current = {
        ...current,
        assignments: current.assignments.map((row) => row.tag === tag
          ? { ...row, target: model, model, placement: available?.placement ?? row.placement }
          : row),
      };
      return current as never;
    });
    renderWithClient(<RoutingProfiles />);

    for (const [tag, model] of [["classify", "example.chat-model"], ["rank", "local-model"]] as const) {
      fireEvent.click(await screen.findByRole("button", { name: `Model assigned to ${tag}` }));
      fireEvent.click(await screen.findByRole("option", { name: model }));
    }

    expect(assignModel).not.toHaveBeenCalled();
    expect(screen.getByText("2 pending changes")).toBeTruthy();
    const saveButtons = screen.getAllByRole("button", { name: "Save" });
    expect(saveButtons).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: "Discard" })).toHaveLength(2);
    fireEvent.click(saveButtons[1]);

    expect(await screen.findByText("Gateway unavailable")).toBeTruthy();
    expect(screen.getByText("1 pending change")).toBeTruthy();
    expect(assignModel.mock.calls).toEqual([
      ["classify", "example.chat-model"],
      ["rank", "local-model"],
    ]);

    assignModel.mockClear();
    refuseRank = false;
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await screen.findByText("No pending changes");
    expect(assignModel.mock.calls).toEqual([["rank", "local-model"]]);
  });

  describe("the per-job model picker", () => {
    it("spins the clicked profile's own icon and disables the whole bar", async () => {
      let release!: (value: unknown) => void;
      assignModel.mockResolvedValue(STATUS as never).mockImplementationOnce(
        () => new Promise((resolve) => { release = resolve; }) as never,
      );
      renderWithClient(<WorkerEndpoints />);

      const turbo = await screen.findByRole("button", { name: "Turbo" });
      turbo.click();

      // Every segment is unclickable for the length of the run -- a second
      // profile landing mid-apply would interleave two sets of writes.
      for (const name of ["Private", "Balanced", "Turbo"]) {
        const seg = await screen.findByRole("button", { name });
        expect(seg.hasAttribute("disabled")).toBe(true);
      }
      // And the spinner is on TURBO, the one clicked -- not on Balanced,
      // which is what the live assignments still match at this moment.
      expect(turbo.querySelector(".animate-spin")).toBeTruthy();
      const balanced = screen.getByRole("button", { name: "Balanced" });
      expect(balanced.querySelector(".animate-spin")).toBeNull();

      release(STATUS);
    });

    it("spins on the job being moved while its PUT is in flight", async () => {
      // A `PUT` that has to load a model before it answers takes seconds and
      // the profile loop is sequential, so without a per-job marker the panel
      // sits still for the length of up to seven of them. Resolved by hand so
      // the in-flight state is observable rather than a race.
      let release!: (value: unknown) => void;
      assignModel.mockResolvedValue(STATUS as never).mockImplementationOnce(
        () => new Promise((resolve) => { release = resolve; }) as never,
      );
      renderWithClient(<WorkerEndpoints />);

      (await screen.findByRole("button", { name: "Turbo" })).click();

      // `classify` sorts first in JOB_ORDER, so it is the tag being awaited.
      const spinner = await screen.findByTitle("Changing the model for Data ingestion...");
      expect(spinner).toBeTruthy();
      // And the picker for that row is disabled while it is in flight, so a
      // second choice cannot land on the first one's rollback.
      const picker = screen.getByRole("button", { name: "Model assigned to classify" });
      expect(picker.hasAttribute("disabled")).toBe(true);

      release(STATUS);
    });


    it("offers only the models in the live catalogue or assigned to a job", async () => {
      const current = "team.current";
      const offered = "team.alternative";
      const local = "local-model";
      models.mockResolvedValue({
        ...STATUS,
        assignments: STATUS.assignments.map((row) => row.tag === "summarize"
          ? { ...row, target: current, placement: "cloud" }
          : { ...row, target: local, placement: "local" }),
        available: [
          { model: local, placement: "local" },
          { model: offered, placement: "cloud" },
        ],
      } as never);
      renderWithClient(<WorkerEndpoints />);
      fireEvent.click(await screen.findByRole("button", { name: "Model assigned to summarize" }));

      const menu = within(await screen.findByRole("listbox", { name: "Model assigned to summarize" }));
      expect(menu.getAllByRole("option")).toHaveLength(3);
      for (const model of [current, offered, local]) {
        expect(menu.getByRole("option", { name: new RegExp(model) })).toBeTruthy();
      }
    });
  });
});
