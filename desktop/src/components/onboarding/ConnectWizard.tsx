// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from "react";
import { GithubLogo, GoogleLogo, Kanban, Key, Newspaper, WindowsLogo } from "@phosphor-icons/react";
import { reportSettingsAction } from "../../lib/api";
import { useGraphHealth } from "../../hooks/useApi";
import { canReadLegacyHealth, microsoftPromptConnection, useConnections, type DeploymentConnection } from "../../lib/connections";
import { StartFirstSync, useFirstSyncPending } from "../StartFirstSync";
import { OverlayPane } from "../ui/OverlayPane";
import { Button } from "../ui/Button";
import { AccountPanel } from "./AccountPanel";

const icons = {
  outlook: WindowsLogo, microsoft: WindowsLogo, gmail: GoogleLogo, jira: Kanban, gateway: Key, github: GithubLogo, hackernews: Newspaper,
};

function useLegacyStatus(connections: DeploymentConnection[], step?: DeploymentConnection) {
  // App owns the probes. Observe its cached readings without polling again.
  const health = useGraphHealth(false);
  if (!step || step.type !== "microsoft" || !canReadLegacyHealth(step) ||
      microsoftPromptConnection(connections) !== step) return;
  const state = health.data?.state;
  if (health.isError || state === "unreachable") return "unavailable";
  if (state === "expired" || state === "needs_sign_in") return "reauth_required";
}

export function ConnectWizard({ onClose, initialConnectionId, inline = false }: {
  onClose?: () => void; initialConnectionId?: string; inline?: boolean;
}) {
  const profile = useConnections();
  const firstSyncPending = useFirstSyncPending();
  const [selected, setSelected] = useState(initialConnectionId);
  const connections = profile.data?.connections ?? [];
  const index = Math.max(0, connections.findIndex((connection) => connection.id === selected));
  const step = connections[index];
  const legacyStatus = useLegacyStatus(connections, step);
  const reported = useRef("");
  const outcome = profile.isError ? "failed" : step ? "ok" : profile.isLoading ? null : "empty";
  useEffect(() => {
    if (!outcome || reported.current === outcome) return;
    reported.current = outcome;
    void reportSettingsAction("onboarding", outcome);
  }, [outcome]);
  const last = index === connections.length - 1;
  const advance = () => setSelected(connections[index + 1].id);

  let header;
  let content;
  if (profile.isError) {
    content = <div role="alert" className="space-y-2">
      <p>Could not load onboarding connections. {profile.error.message}</p>
      <Button onClick={() => void profile.refetch()}>Retry</Button>
    </div>;
  } else if (!step) {
    content = <p role="status">{profile.isLoading ? "Loading connections…" : "No connections configured."}</p>;
  } else {
    const Icon = icons[step.type];
    const needsSetup = step.type !== "outlook" && step.type !== "hackernews" &&
      (legacyStatus === "reauth_required" || step.accounts.some((account) => account.status === "reauth_required") ||
        !step.accounts.some((account) => account.status === "connected"));
    header = (
      <nav aria-label="Onboarding" className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-zinc-200 pb-3 dark:border-separator">
        <h2 className="flex min-w-0 items-center gap-2 text-xl font-semibold tracking-tight">
          <Icon size={22} aria-hidden="true" className="shrink-0" />
          <span className="break-words">{step.label}</span>
        </h2>
        <span aria-live="polite" className="text-sm font-medium tabular-nums text-zinc-600 dark:text-ink-secondary">Screen {index + 1} of {connections.length}</span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {index > 0 && <Button variant="ghost" onClick={() => setSelected(connections[index - 1].id)}>Back</Button>}
          {last && <StartFirstSync onStarted={onClose} />}
          {!last && <Button variant={needsSetup ? "outline" : "primary"} onClick={advance}>Next</Button>}
          {last && onClose && <Button variant={firstSyncPending ? "outline" : "primary"} onClick={onClose}>Done</Button>}
        </div>
      </nav>
    );
    content = (
      <div key={JSON.stringify([step.id, step.type, step.authMethod, step.endpoint, step.tenantId])}
        className="min-h-0 flex-1 overflow-y-auto py-5">
        {step.type === "outlook"
          ? <p className="text-sm text-zinc-600 dark:text-ink-secondary">Personal Outlook.com sign-in is not available yet.</p>
          : <AccountPanel connection={step} legacyStatus={legacyStatus} />}
      </div>
    );
  }
  if (inline) return <div className="mx-auto flex h-full max-w-xl flex-col">{header}{content}</div>;
  return <OverlayPane title="Onboarding" header={header} onClose={() => onClose?.()} width={616}>
    <div className="flex h-[min(520px,calc(100dvh-220px))] flex-col">
      {content}
      {step && !profile.isError && <p className="border-t border-zinc-200 py-3 text-sm text-zinc-600 dark:border-separator dark:text-ink-secondary">
        You can finish setup later in Settings → Onboarding.
      </p>}
    </div>
  </OverlayPane>;
}
