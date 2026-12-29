// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { OpenServiceLog } from "../OpenServiceLog";
import { SectionBrowser } from "../ui/SectionBrowser";
import React, { useState } from "react";
import { Moon, Plus, Sun, Trash, X } from "@phosphor-icons/react";
import { invoke } from "@tauri-apps/api/core";
import { useQuery } from "@tanstack/react-query";
import { useDemoMode } from "../../hooks/useDemoMode";
import { useTheme } from "../../hooks/useTheme";
import { TEXT_SCALE_OPTIONS, useTextScale } from "../../hooks/useTextScale";
import {
  useAddScope,
  useRemoveScope,
  useScopes,
  useServiceStatus,
  useSetVoiceConfig,
  useToggleScope,
  useVoiceAsrModels,
  useVoiceConfig,
} from "../../hooks/useApi";
import { open } from "@tauri-apps/plugin-dialog";
import pkg from "../../../package.json";
import { reportSettingsAction } from "../../lib/api";
import { APP_NAME } from "../../lib/app";
import { boundAccelerator } from "../../lib/dictation";
import { ConnectWizard } from "../onboarding/ConnectWizard";
import { RoutingProfiles } from "../hero/WorkerEndpoints";
import { useProfileApplying } from "../../hooks/useProfileApply";
import { CatchUpSync } from "../settings/CatchUpSync";
import { ProjectsSection } from "../settings/ProjectsSection";
import { UpdateControls } from "../updates/Updates";
import { EmptyState } from "../ui/EmptyState";
import { SkeletonLines } from "../ui/Skeleton";
import { ErrorBanner } from "../ui/ErrorBanner";
import type { ScopeKind, ScopeRow, ScopeSource, VoiceConfig } from "../../lib/types";

/**
 * Three sections, not six -- matched to what each connector actually reads.
 * Verified against the connector source (`ctx.of_kind`, `ctx.one_of_kind`),
 * not the schema: Teams, mail and calendar take no scope at all, so there is
 * nothing honest to configure for them here.
 */
export const SETTINGS_SUBTITLE = "What each source watches, and how much weight it carries.";

/** Body only -- the title and subtitle are the modal's, so they are not
 * repeated here. */
export function SettingsView({ onClose }: { onClose?: () => void }) {
  const profileApplying = useProfileApplying();
  const previousSection = React.useRef<string | null>(null);
  const sections: { id: string; label: string; render: () => React.ReactNode }[] = [
    // Alphabetical by label.
    { id: "about", label: "About", render: () => <AboutSection /> },
    { id: "appearance", label: "Appearance", render: () => <AppearanceSection /> },
    { id: "files", label: "Files", render: () => <FilesSection /> },
    { id: "general", label: "General", render: () => <GeneralSection /> },
    { id: "github", label: "GitHub", render: () => <GitHubSection /> },
    { id: "hackernews", label: "Hacker News", render: () => <HackerNewsSection /> },
    { id: "jira", label: "Jira", render: () => <JiraSection /> },
    { id: "models", label: "Models", render: () => (
      <div>
        <SectionHeading title="Routing profile" detail="Model choices are saved for each profile on this device." />
        <RoutingProfiles />
      </div>
    ) },
    { id: "onboarding", label: "Onboarding", render: () => <ConnectWizard inline onClose={onClose} /> },
    { id: "projects", label: "Projects", render: () => <ProjectsSection /> },
    { id: "sync", label: "Sync", render: () => (
      <div>
        <SectionHeading title="Sync" detail="Catch up after time away." />
        <SettingRow label="Sync further back">
          <CatchUpSync />
        </SettingRow>
      </div>
    ) },
    { id: "voice", label: "Voice", render: () => <VoiceSection /> },
  ];
  // Opens on Appearance, not the first entry: About configures nothing.
  const [selected, setSelected] = useState("appearance");
  React.useEffect(() => {
    if (previousSection.current === selected) return;
    void reportSettingsAction(previousSection.current ? "settings_section" : "settings_open", "ok", selected);
    previousSection.current = selected;
  }, [selected]);
  const current = sections.find((s) => s.id === selected) ?? sections[0];

  return (
    <SectionBrowser label="Settings sections" sections={sections} current={current} onSelect={setSelected} navigationDisabled={profileApplying}>
      {current.render()}
    </SectionBrowser>
  );
}

/**
 * Build information, updates and support.
 *
 * The number is `package.json`'s, inlined by Vite at build time rather than
 * written out here: the release bumps `__version__`, `pyproject.toml`,
 * `Cargo.toml`, `tauri.conf.json` and `package.json` together, and a literal
 * in this file would be the one nobody remembers to bump -- it would then
 * report a version this install is demonstrably not running.
 *
 * The complete installer now upgrades the shell and backend together. Update
 * controls share the provider mounted at app startup, so opening About does
 * not create another polling loop or lose an in-progress download.
 */
export function AboutSection() {
  const account = useServiceStatus().data?.running_as;
  return (
    <div>
      <SectionHeading title="About" />
      <p className="text-xs text-zinc-500 dark:text-ink-secondary">
        {APP_NAME} <span className="text-sm">{pkg.version}</span>
      </p>
      <p className="mt-1 text-sm">
        {account ? <>{APP_NAME} is running for {account}</> : "Account unavailable"}
      </p>
      <UpdateControls />
      <SupportLogs />
    </div>
  );
}

function SupportLogs() {
  const [path, setPath] = useState("%LOCALAPPDATA%\\ChiefOfStaff\\logs\\cos.log");
  React.useEffect(() => {
    let current = true;
    void Promise.resolve(invoke<string | null>("service_log_path")).then((value) => {
      if (current && value) setPath(value);
    }).catch(() => { /* Keep the standard location if the native bridge is unavailable. */ });
    return () => { current = false; };
  }, []);

  return (
    <div className="mt-6 space-y-3 border-t border-zinc-200 pt-4 text-xs dark:border-separator">
      <h3 className="font-semibold">Support log</h3>
      <p className="text-zinc-600 dark:text-ink-secondary">
        The log keeps up to 24 hours of activity and errors. Review it before sharing.
      </p>
      <label className="block">
        Click the path to select it, then copy it into the File name field when attaching the log.
        <input
          aria-label="Support log path"
          readOnly
          value={path}
          onFocus={(event) => event.currentTarget.select()}
          onClick={(event) => event.currentTarget.select()}
          className="mt-2 block w-full rounded-md border border-zinc-500 bg-transparent px-2 py-1.5 font-mono dark:border-control"
        />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <OpenServiceLog />
        <OpenServiceLog reveal />
      </div>
    </div>
  );
}

/** The theme toggle used to sit in the left pane, one click from every
 * screen. It is a preference set once, not a thing you reach for -- so it
 * belongs with the other preferences rather than in permanent view. */
function AppearanceSection() {
  const { theme, toggle } = useTheme();
  const { percent, setPercent } = useTextScale();
  return (
    <div>
      <SectionHeading title="Appearance" />
      <div className="space-y-3">
        <SettingRow label="Theme">
          <button
            onClick={() => { toggle(); void reportSettingsAction("theme_changed"); }}
            className="flex items-center gap-1.5 text-left hover:text-accent-ink transition-colors"
          >
            {theme === "dark" ? <Moon size={14} /> : <Sun size={14} />}
            {theme === "dark" ? "Dark" : "Light"}
          </button>
        </SettingRow>
        <SettingRow label="Zoom">
          <select
            aria-label="Zoom"
            value={percent}
            onChange={(e) => {
              setPercent(Number(e.target.value));
              void reportSettingsAction("zoom_changed");
            }}
            className="bg-transparent border border-zinc-300 dark:border-control rounded px-2 py-1 text-sm"
          >
            {TEXT_SCALE_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option === 100 ? "100% (Windows setting)" : `${option}%`}
              </option>
            ))}
          </select>
          <p className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
            Ctrl + and Ctrl - change it from anywhere in the app; Ctrl 0 resets.
          </p>
        </SettingRow>
      </div>
      <DemoSection />
    </div>
  );
}

type BackendControls = {
  running: boolean;
  stopOnClose: boolean;
  development: boolean;
};

function GeneralSection() {
  const controls = useQuery({
    queryKey: ["desktop-backend-controls"],
    queryFn: () => invoke<BackendControls>("backend_controls"),
    refetchInterval: 2000,
    retry: false,
  });
  const [action, setAction] = useState<"save" | "stop" | null>(null);
  const [error, setError] = useState("");
  const data = controls.data;

  async function update(next: "save" | "stop", enabled?: boolean) {
    setAction(next);
    setError("");
    try {
      if (next === "save") {
        await invoke("set_stop_backend_on_close", { enabled });
      } else {
        await invoke("stop_backend");
      }
    } catch (cause) {
      setError(String(cause));
    } finally {
      await controls.refetch();
      setAction(null);
    }
  }

  return (
    <div>
      <SectionHeading title="General" />
      <div className="space-y-4">
        <SettingRow label="When the app closes">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              className="accent-accent"
              checked={data?.stopOnClose ?? false}
              disabled={!data || action !== null}
              aria-describedby="stop-backend-on-close-description"
              onChange={(event) => void update("save", event.target.checked)}
            />
            <span>Stop backend when the app closes</span>
          </label>
          <p id="stop-backend-on-close-description" className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
            {data?.development
              ? "On by default in development. Turn it off to keep the backend running after you close the app."
              : "Turn this on before switching builds. Leave it off to keep scheduled syncs and briefings running in the background."}
          </p>
        </SettingRow>
        <SettingRow label="Backend">
          <div className="flex flex-wrap items-center gap-3">
            <span role="status">
              {action === "stop" ? "Stoppingâ€¦" : controls.isError ? "Unavailable" : data ? (
                data.running ? "Running" : "Stopped"
              ) : "Checkingâ€¦"}
            </span>
            <button
              type="button"
              disabled={!data?.running || controls.isError || action !== null}
              onClick={() => void update("stop")}
              className="rounded border border-zinc-300 px-2 py-1 text-xs hover:text-accent-ink disabled:opacity-50 dark:border-control"
            >
              Stop backend
            </button>
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
            Stopping pauses chat and syncs until the backend starts again. Reopen the app to start it.
          </p>
          {(error || controls.isError) && (
            <p role="alert" className="mt-1 text-xs text-rose-700 dark:text-rose-400">
              {error || "Could not read the local backend status."}
            </p>
          )}
        </SettingRow>
      </div>
    </div>
  );
}

function SectionHeading({ title, detail }: { title: string; detail?: string }) {
  return (
    <div className="mb-3">
      <h2 className="text-sm font-medium">{title}</h2>
      {detail && <p className="text-xs text-zinc-500 dark:text-ink-secondary mt-0.5">{detail}</p>}
    </div>
  );
}

/**
 * Dictation: the hotkey, the speech model, and whether it is on at all.
 *
 * Two things here are not ordinary settings fields and are the reason the
 * section is this long.
 *
 * Saving the hotkey is two operations, not one. `PUT /voice/config` writes a
 * row and mutates a Python object; Windows has heard of neither, so until
 * `rebind_hotkey` runs the stored accelerator is a value this page displays
 * and nothing obeys. The criterion is explicit that the new binding is live
 * without a restart, and a failed rebind is reported here rather than
 * swallowed -- the Rust side puts the old binding back, so the key that
 * works is no longer the one shown.
 *
 * And the speech model can be *absent*. `Whisper-Base` is not installed by
 * default, so on a fresh machine the first dictation is the one that
 * discovers it. Report that state here as well as in global activity.
 */
function VoiceSection() {
  const { data: config, isLoading, error } = useVoiceConfig();
  if (isLoading) return <SectionSkeleton title="Voice" />;
  if (error) return <SectionError title="Voice" error={error} />;
  if (!config) return null;

  return (
    <div>
      <SectionHeading
        title="Voice"
        detail="The chat microphone and global shortcut dictate into the current chat draft, without sending."
      />
      <div className="space-y-3">
        <EnabledToggle config={config} />
        <HotkeyField config={config} />
        <AsrModelField config={config} />
        <AsrBackendField config={config} />
      </div>
      <div className="mt-4 space-y-1.5 text-xs text-zinc-500 dark:text-ink-secondary">
        <p>
          Recording starts as soon as the microphone opens. The speech model loads
          while you speak. Stop recording to insert the transcript directly into your draft.
        </p>
        <p>
          Check model preparation at the top right. The selected
          speech backend is explicit so it does not silently take over another
          feature's NPU slot.
        </p>
      </div>
    </div>
  );
}

/** One labelled settings row, so fields line up across sections. */
function SettingRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-3 text-sm">
      <span className="text-zinc-500 dark:text-ink-secondary w-56 shrink-0 pt-0.5">{label}</span>
      <div className="flex-1 min-w-0">{children}</div>
    </div>
  );
}

function EnabledToggle({ config }: { config: VoiceConfig }) {
  const save = useSetVoiceConfig();
  const [failure, setFailure] = useState("");

  // Persisted settings and the native shortcut must change together.
  async function toggle(enabled: boolean): Promise<void> {
    setFailure("");
    const updated = await save.mutateAsync({ enabled });
    try {
      await invoke("rebind_hotkey", { accelerator: boundAccelerator(updated) });
    } catch (cause) {
      setFailure(String(cause));
    }
  }

  return (
    <SettingRow label="Dictation">
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={config.enabled}
          disabled={save.isPending}
          onChange={(e) => void toggle(e.target.checked)}
          className="accent-accent"
        />
        <span>{config.enabled ? "On" : "Off"}</span>
      </label>
      {failure && <p className="mt-1 text-xs text-rose-500 dark:text-rose-400">{failure}</p>}
    </SettingRow>
  );
}

function HotkeyField({ config }: { config: VoiceConfig }) {
  const [value, setValue] = useState(config.hotkey);
  const [editing, setEditing] = useState(false);
  const [rebindError, setRebindError] = useState("");
  const save = useSetVoiceConfig();

  async function commit(): Promise<void> {
    const next = value.trim();
    setEditing(false);
    if (!next || next === config.hotkey) return;
    setRebindError("");
    const updated = await save.mutateAsync({ hotkey: next });
    try {
      // The stored value is now the server's, not what was typed -- so this
      // binds what was actually saved.
      await invoke("rebind_hotkey", { accelerator: boundAccelerator(updated) });
    } catch (cause) {
      // Windows refuses an accelerator another process already owns, which
      // is a property of the whole machine rather than of the string. Rust
      // restores the previous binding, so without this message the page
      // would show an accelerator that nothing obeys.
      setRebindError(String(cause));
    }
  }

  return (
    <SettingRow label="Hotkey">
      {editing ? (
        <div className="flex items-center gap-2">
          <input
            autoFocus
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void commit();
              if (e.key === "Escape") {
                setValue(config.hotkey);
                setEditing(false);
              }
            }}
            className="flex-1 bg-transparent border-b border-accent-ink outline-none text-sm font-mono"
          />
          <button onClick={() => void commit()} disabled={save.isPending} className="text-xs text-accent-ink">
            Save
          </button>
        </div>
      ) : (
        <button onClick={() => setEditing(true)} className="text-left font-mono hover:text-accent-ink">
          {config.hotkey}
        </button>
      )}
      {rebindError && <p className="mt-1 text-xs text-rose-500 dark:text-rose-400">{rebindError}</p>}
    </SettingRow>
  );
}

function AsrModelField({ config }: { config: VoiceConfig }) {
  const { data, isLoading, error } = useVoiceAsrModels();
  const save = useSetVoiceConfig();

  // The configured model is always offered, even when it is not installed --
  // dropping it from its own picker would silently re-point the tag at
  // whatever happened to be first.
  const options = data
    ? Array.from(new Set([config.asr_model, ...data.installed]))
    : [config.asr_model];

  return (
    <SettingRow label="Speech model">
      <select
        value={config.asr_model}
        disabled={save.isPending || isLoading}
        onChange={(e) => save.mutate({ asr_model: e.target.value })}
        className="bg-transparent border border-zinc-300 dark:border-control rounded px-2 py-1 text-sm font-mono disabled:opacity-50"
      >
        {options.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </select>

      {error && (
        // A missing column is honest; a guess is not. "Could not ask" is not
        // the same answer as "it is not installed", and only one of them
        // means download something.
        <p className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
          Could not ask Lemonade which speech models it has, so whether this one is
          installed is unknown. Start Lemonade to find out.
        </p>
      )}

      {data?.state === "absent" && (
        <p className="mt-1 text-xs text-warn">
          {config.asr_model} is not installed. Activate the chat microphone or dictation
          shortcut to prepare it and show progress in global activity
          {data.installed.length > 0 && ", or choose one of the models above"}.
        </p>
      )}

      {/* The state that is not "missing" and not "fine", and the reason this
          field used to be wrong: a model can be installed, listed, and still
          refuse to start. Telling someone to pull a model already on their
          disk is the worst of the three answers, so the real reason is
          printed instead -- in Lemonade's words, which are the only ones
          that name the actual cause. */}
      {data?.state === "unloadable" && (
        <p className="mt-1 text-xs text-rose-600 dark:text-rose-400">
          {config.asr_model} is installed but would not start on the{" "}
          {data.backend} backend: <span className="font-mono">{data.detail}</span>
        </p>
      )}
    </SettingRow>
  );
}

/**
 * Which `whispercpp` backend the speech model is loaded on.
 *
 * A setting rather than a constant because the working value is
 * machine-dependent -- the ROCm build is `gfx1151`-specific -- and a setting
 * rather than an omission because Lemonade's own default is `npu`, which on
 * this hardware loads nothing. An option we do not name is one the server
 * picks for us.
 *
 * **`npu` is absent from this list and cannot be typed in.** It is filtered
 * server-side, so there is nothing here to filter: the API never offers it
 * and `VoiceSettings` refuses it. Measured, not assumed -- the NPU reports
 * available, its runtime is missing an export, and it has no CPU fallback.
 */
function AsrBackendField({ config }: { config: VoiceConfig }) {
  const { data } = useVoiceAsrModels();
  const save = useSetVoiceConfig();

  // The configured backend is always offered, for the same reason the model
  // is: dropping it from its own picker silently re-points the setting.
  const options = Array.from(
    new Set([config.whispercpp_backend, ...Object.keys(data?.backends ?? {})]),
  );
  const notInstalled = data?.backends?.[config.whispercpp_backend] === "installable";

  return (
    <SettingRow label="Speech backend">
      <select
        value={config.whispercpp_backend}
        disabled={save.isPending}
        onChange={(e) => save.mutate({ whispercpp_backend: e.target.value })}
        className="bg-transparent border border-zinc-300 dark:border-control rounded px-2 py-1 text-sm font-mono disabled:opacity-50"
      >
        {options.map((name) => (
          <option key={name} value={name}>
            {name}
            {data?.backends?.[name] === "installable" ? " (not installed)" : ""}
          </option>
        ))}
      </select>

      {notInstalled && (
        <p className="mt-1 text-xs text-warn">
          The {config.whispercpp_backend} backend is not installed. Run{" "}
          <code className="font-mono">
            lemonade backends install whispercpp:{config.whispercpp_backend}
          </code>
          .
        </p>
      )}
    </SettingRow>
  );
}

function GitHubSection() {
  const { data, isLoading, error } = useScopes("github");
  if (isLoading) return <SectionSkeleton title="GitHub" />;
  if (error) return <SectionError title="GitHub" error={error} />;

  const rows = data ?? [];
  const login = rows.find((r) => r.kind === "login") ?? null;
  const repos = rows.filter((r) => r.kind === "repo");

  return (
    <div>
      <SectionHeading title="GitHub" />
      <LoginField source="github" current={login} label="Whose activity counts as yours" />
      <div className="mt-4">
        <ScopeList
          source="github"
          kind="repo"
          rows={repos}
          showWeight={false}
          addPlaceholder="owner/repo"
          emptyMessage="Not watching any repositories."
        />
      </div>
    </div>
  );
}

function FilesSection() {
  const folders = useScopes("files");
  const shared = useScopes("shared");
  const add = useAddScope();
  const toggle = useToggleScope();
  const [pickerError, setPickerError] = useState("");

  if (folders.isLoading || shared.isLoading) return <SectionSkeleton title="Files" />;
  if (folders.error || shared.error) return <SectionError title="Files" error={folders.error ?? shared.error} />;

  const scope = { source: "shared", kind: "collection", value: "sharedWithMe" } as const;
  const row = shared.data?.find(r => r.kind === scope.kind && r.value === scope.value);
  async function chooseFolder() {
    setPickerError("");
    try {
      const path = await open({ directory: true, title: "Choose a folder to index" });
      if (path) add.mutate({ source: "files", kind: "folder", value: path });
    } catch (error) {
      setPickerError(String(error));
    }
  }

  return (
    <div>
      <SectionHeading title="Local folders" detail="Choose folders on this PC to index, including synced OneDrive folders." />
      <ScopeList source="files" kind="folder" rows={folders.data ?? []} showWeight={false}
        addPlaceholder="" emptyMessage="No folders selected" />
      <button type="button" onClick={chooseFolder} disabled={add.isPending}
        className="mt-2 rounded-md border border-zinc-300 dark:border-control px-3 py-1.5 text-sm">
        Choose folder...
      </button>
      <section className="mt-6 border-t border-zinc-200 dark:border-separator pt-5">
        <SectionHeading title="Microsoft 365 shared files" />
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={row?.enabled ?? false} aria-describedby="shared-files-detail"
            disabled={add.isPending || toggle.isPending}
            onChange={e => row ? toggle.mutate({ ...scope, enabled: e.target.checked }) : add.mutate(scope)} />
          Index files shared with me
        </label>
        <p id="shared-files-detail" className="mt-1 text-xs text-zinc-500 dark:text-ink-secondary">
          Include documents others have shared with your Microsoft 365 account, even when there is no copy on this PC.
        </p>
      </section>
      {(pickerError || add.error || toggle.error) && <p role="alert">{pickerError || (add.error ?? toggle.error)?.message}</p>}
    </div>
  );
}

function HackerNewsSection() {
  const { data, isLoading, error } = useScopes("hackernews");
  if (isLoading) return <SectionSkeleton title="Hacker News" />;
  if (error) return <SectionError title="Hacker News" error={error} />;

  return (
    <div>
      <SectionHeading title="Hacker News" />
      <ScopeList
        source="hackernews"
        kind="topic"
        rows={data ?? []}
        showWeight
        addPlaceholder="a search topic, e.g. AMD"
        emptyMessage="Not watching any topics -- nothing will surface as industry news."
      />
    </div>
  );
}

function JiraSection() {
  const { data, isLoading, error } = useScopes("jira");
  if (isLoading) return <SectionSkeleton title="Jira" />;
  if (error) return <SectionError title="Jira" error={error} />;

  return (
    <div>
      <SectionHeading
        title="Jira"
        detail="Leave this empty and every project your account can see is fetched. Add one to narrow it."
      />
      <ScopeList
        source="jira"
        kind="project"
        rows={data ?? []}
        showWeight={false}
        addPlaceholder="a project key, e.g. ORCH"
        emptyMessage="Unfiltered -- fetching every project you have access to."
      />
    </div>
  );
}

/**
 * A subsection of Appearance, since this only controls what is on screen.
 *
 * Purely a view preference -- it decides which panels are on screen, and
 * nothing on the Python side reads it -- so it lives in `localStorage`
 * alongside the theme and the zoom, not in the `settings` table behind
 * `PUT /voice/config`. A backend row would make it survive a reinstall, which
 * is the wrong expectation to set for a switch whose whole point is temporary.
 *
 * **"Demo" names a preview of a new design, not sample data.** The panel shows
 * the real assignments and real token counts, and its controls write back, so
 * the copy below has to say so: calling it a sample would tell someone their
 * own spend figures are made up, which is the worse error by a wide margin.
 */
function DemoSection() {
  const { enabled, setEnabled } = useDemoMode();
  return (
    <section
      aria-labelledby="demo-heading"
      className="mt-6 border-t border-zinc-200 dark:border-separator pt-4"
    >
      <h3 id="demo-heading" className="text-sm font-medium">Demo</h3>
      <p id="demo-description" className="mt-0.5 mb-3 text-xs text-zinc-500 dark:text-ink-secondary">
        Adds a panel across the top of the window showing where each job runs and what it has spent -- live, so changing a model there really reassigns it.
      </p>
      <SettingRow label="Demo">
        <label className="inline-flex min-h-11 min-w-22 cursor-pointer items-center gap-3 rounded-md px-3 hover:bg-zinc-200/60 dark:hover:bg-surface-hover">
          <input
            type="checkbox"
            aria-labelledby="demo-heading"
            aria-describedby="demo-description"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
            className="size-6 shrink-0 cursor-pointer accent-accent"
          />
          <span>{enabled ? "On" : "Off"}</span>
        </label>
      </SettingRow>
    </section>
  );
}

function SectionSkeleton({ title }: { title: string }) {
  return (
    <div>
      <SectionHeading title={title} />
      <SkeletonLines count={2} />
    </div>
  );
}

function SectionError({ title, error }: { title: string; error: unknown }) {
  return (
    <div>
      <SectionHeading title={title} />
      <ErrorBanner error={error} />
    </div>
  );
}

/** The one required, singular scope GitHub reads (`ctx.one_of_kind("login")`) --
 * a field, not a list, because there is never more than one. */
function LoginField({
  source,
  current,
  label,
}: {
  source: ScopeSource;
  current: ScopeRow | null;
  label: string;
}) {
  const [value, setValue] = useState(current?.value ?? "");
  const [editing, setEditing] = useState(false);
  const add = useAddScope();
  const remove = useRemoveScope();

  async function save(): Promise<void> {
    const next = value.trim();
    if (!next || next === current?.value) {
      setEditing(false);
      return;
    }
    // A login scope is identified by its value, so changing it is a
    // different key entirely -- remove the old row, add the new one, rather
    // than something the backend could upsert in place.
    if (current) {
      await remove.mutateAsync({ source, kind: "login", value: current.value });
    }
    await add.mutateAsync({ source, kind: "login", value: next });
    setEditing(false);
  }

  return (
    <div className="flex items-center gap-3 text-sm">
      <span className="text-zinc-500 dark:text-ink-secondary w-56 shrink-0">{label}</span>
      {editing ? (
        <div className="flex items-center gap-2 flex-1">
          <input
            autoFocus
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void save();
              if (e.key === "Escape") {
                setValue(current?.value ?? "");
                setEditing(false);
              }
            }}
            className="flex-1 bg-transparent border-b border-accent-ink outline-none text-sm"
          />
          <button
            onClick={() => void save()}
            disabled={add.isPending || remove.isPending}
            className="text-xs text-accent-ink"
          >
            Save
          </button>
        </div>
      ) : (
        <button
          onClick={() => setEditing(true)}
          className="flex-1 text-left hover:text-accent-ink"
        >
          {current?.value || <span className="text-zinc-400 dark:text-ink-secondary">not set</span>}
        </button>
      )}
    </div>
  );
}

function ScopeList({
  source,
  kind,
  rows,
  showWeight,
  addPlaceholder,
  emptyMessage,
}: {
  source: ScopeSource;
  kind: ScopeKind;
  rows: ScopeRow[];
  showWeight: boolean;
  addPlaceholder: string;
  emptyMessage: string;
}) {
  const add = useAddScope();
  const remove = useRemoveScope();
  const toggle = useToggleScope();
  const [value, setValue] = useState("");

  function submit(): void {
    const trimmed = value.trim();
    if (!trimmed) return;
    add.mutate({ source, kind, value: trimmed });
    setValue("");
  }

  return (
    <div>
      {rows.length === 0 ? (
        <div className="border border-dashed border-zinc-200 dark:border-separator rounded-md">
          <EmptyState icon={Plus} title={emptyMessage} />
        </div>
      ) : (
        <div className="divide-y divide-zinc-200 dark:divide-separator border-y border-zinc-200 dark:border-separator">
          {rows.map((row) => (
            <div
              key={row.value}
              className={`flex items-center gap-3 py-2 text-sm ${row.enabled ? "" : "opacity-50"}`}
            >
              <input
                type="checkbox"
                checked={row.enabled}
                onChange={(e) =>
                  toggle.mutate({ source, kind, value: row.value, enabled: e.target.checked })
                }
                className="accent-accent"
                aria-label={row.enabled ? "Enabled" : "Disabled"}
              />
              <span className="flex-1 truncate font-mono text-[13px]">{row.value}</span>
              {row.label && (
                <span className="text-xs text-zinc-500 dark:text-ink-secondary truncate max-w-[140px]">
                  {row.label}
                </span>
              )}
              {showWeight && (
                <input
                  type="number"
                  step="0.5"
                  min="0"
                  value={row.weight}
                  onChange={(e) => {
                    const weight = Number(e.target.value);
                    if (!Number.isNaN(weight)) {
                      add.mutate({ source, kind, value: row.value, label: row.label, weight });
                    }
                  }}
                  className="w-14 bg-transparent border border-zinc-300 dark:border-control rounded px-1 py-0.5 text-xs font-mono"
                  aria-label="Weight"
                />
              )}
              <button
                onClick={() => remove.mutate({ source, kind, value: row.value })}
                className="text-zinc-400 dark:text-ink-secondary hover:text-rose-500 dark:hover:text-rose-400"
                aria-label={`Remove ${row.value}`}
              >
                <Trash size={14} />
              </button>
            </div>
          ))}
        </div>
      )}

      {addPlaceholder && <div className="flex items-center gap-2 mt-2">
        <input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") submit();
            if (e.key === "Escape") setValue("");
          }}
          placeholder={addPlaceholder}
          className="flex-1 text-sm bg-transparent border border-zinc-300 dark:border-control rounded-md px-2.5 py-1.5 outline-none focus:border-accent-ink placeholder:text-zinc-400 dark:placeholder:text-ink-secondary"
        />
        {value && (
          <button onClick={() => setValue("")} className="text-zinc-400 dark:text-ink-secondary" aria-label="Clear">
            <X size={14} />
          </button>
        )}
        <button
          onClick={submit}
          disabled={!value.trim() || add.isPending}
          className="flex items-center gap-1 text-xs text-accent-ink disabled:opacity-40 disabled:pointer-events-none"
        >
          <Plus size={14} /> Add
        </button>
      </div>}
    </div>
  );
}
