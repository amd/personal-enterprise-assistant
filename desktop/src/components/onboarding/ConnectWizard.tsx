// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { GithubLogo, GoogleLogo, Kanban, Key, Newspaper, WindowsLogo } from "@phosphor-icons/react";
import { useConnections, type DeploymentConnection } from "../../lib/connections";
import { StartFirstSync, useFirstSyncPending } from "../StartFirstSync";
import { OverlayPane } from "../ui/OverlayPane";
import { Button } from "../ui/Button";
import { AccountPanel } from "./AccountPanel";

const icons = {
  microsoft: WindowsLogo, gmail: GoogleLogo, jira: Kanban, gateway: Key, github: GithubLogo, hackernews: Newspaper,
};

function ConnectionScreen({ connection }: { connection: DeploymentConnection }) {
  const [personalOutlook, setPersonalOutlook] = useState(false);
  const Icon = icons[connection.type];
  return (
    <div className="flex-1 min-h-0 overflow-y-auto space-y-4 pb-3">
      <div className="flex items-center gap-3 border-b border-zinc-200 dark:border-separator pb-3">
        <Icon size={22} aria-hidden="true" />
        <h3 className="text-xl font-semibold">{connection.label}</h3>
      </div>
      {connection.type === "microsoft" && (
        <fieldset className="flex flex-wrap gap-2">
          <legend className="sr-only">Microsoft account type</legend>
          <Button aria-pressed={!personalOutlook} variant={personalOutlook ? "outline" : "primary"}
            onClick={() => setPersonalOutlook(false)}>Work or school account</Button>
          <Button aria-pressed={personalOutlook} variant={personalOutlook ? "primary" : "outline"}
            onClick={() => setPersonalOutlook(true)}>Personal Outlook.com account</Button>
        </fieldset>
      )}
      {personalOutlook ? <p>Not supported at this time</p> : <AccountPanel connection={connection} />}
    </div>
  );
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
  const last = index === connections.length - 1;
  const advance = () => setSelected(connections[index + 1].id);

  let content;
  if (profile.isError) {
    content = <div role="alert" className="space-y-2">
      <p>Could not load onboarding connections. {profile.error.message}</p>
      <Button onClick={() => void profile.refetch()}>Retry</Button>
    </div>;
  } else if (!step) {
    content = <p role="status">{profile.isLoading ? "Loading connections…" : "No connections configured."}</p>;
  } else {
    content = (
      <>
        <nav aria-label="Onboarding" className="flex flex-wrap items-center justify-between gap-3 mb-5">
          <span className="text-sm">Screen {index + 1} of {connections.length}</span>
          <div className="flex flex-wrap items-center gap-2">
            {index > 0 && <Button variant="ghost" onClick={() => setSelected(connections[index - 1].id)}>Back</Button>}
            {!last && !inline && <Button variant="ghost" onClick={advance}>Skip</Button>}
            {last && <StartFirstSync onStarted={inline ? undefined : onClose} />}
            {!last && <Button variant="primary" onClick={advance}>Next</Button>}
            {last && !inline && <Button variant={firstSyncPending ? "outline" : "primary"} onClick={onClose}>Done</Button>}
          </div>
        </nav>
        <div className="flex flex-col" style={inline ? undefined : { maxHeight: "min(620px, calc(100vh - 300px))" }}>
          <ConnectionScreen key={JSON.stringify([step.id, step.type, step.authMethod, step.endpoint, step.tenantId])} connection={step} />
        </div>
      </>
    );
  }
  if (inline) return <div>{content}</div>;
  return <OverlayPane title="Onboarding" onClose={() => onClose?.()} width={560}>{content}</OverlayPane>;
}
