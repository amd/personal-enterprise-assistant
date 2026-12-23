// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useId, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { CaretDown, CheckCircle, WarningCircle, XCircle } from "@phosphor-icons/react";
import { useQueryClient } from "@tanstack/react-query";
import { APP_NAME } from "../../lib/app";
import { connectionsApi, connectionsKey, type DeploymentConnection, type ConnectionAccount } from "../../lib/connections";
import { keys } from "../../hooks/useApi";
import { Button } from "../ui/Button";
import { GmailStep } from "./GmailStep";
import { GraphStep } from "./GraphStep";
import { ProfileInstructions, ProfileLink } from "./ProfileInstructions";

function message(error: unknown) {
  return error instanceof Error ? error.message : "The request did not complete.";
}

function CredentialForm({ connection, account, onConnected, onCancel }: {
  connection: DeploymentConnection; account: ConnectionAccount; onConnected: () => void; onCancel: () => void;
}) {
  const [email, setEmail] = useState(connection.authMethod === "cloud-api-token" ? account.identity ?? "" : "");
  const [siteUrl, setSiteUrl] = useState(account.site_url ?? "");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const jiraCloud = connection.type === "jira" && connection.authMethod === "cloud-api-token";
  const needEmail = jiraCloud || connection.authMethod === "mcp-basic";
  const secretLabel = connection.type === "gateway" ? "API key" : "API token";
  const replacingKey = connection.type === "gateway" && account.status === "connected";
  const graph = useMemo(() => ({
    graphStart: () => connectionsApi.start(connection, account.id),
    graphFinish: () => connectionsApi.finish(connection.id, account.id),
  }), [connection, account]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    setSecret("");
    try {
      await connectionsApi.verify(connection, account.id, secret, needEmail ? email.trim() : undefined,
        jiraCloud ? siteUrl.trim() : undefined);
      onConnected();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  const cancel = <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>Cancel</Button>;
  if (connection.type === "microsoft") {
    return <><GraphStep onConnected={onConnected} accountAuth={graph} />{cancel}</>;
  }
  if (connection.type === "gmail") {
    return <GmailStep onConnected={onConnected} onCancel={onCancel} address={account.identity}
      verify={(address, password) => connectionsApi.verify(connection, account.id, password, address)} />;
  }

  return (
    <form className="space-y-3" onSubmit={(event) => void submit(event)}>
      {jiraCloud && <label className="block">Jira Cloud site URL
        <input type="url" required autoFocus={!account.site_url} autoComplete="url" disabled={busy} readOnly={Boolean(account.site_url)}
          placeholder="https://your-site.atlassian.net" value={siteUrl}
          className="mt-1 block w-full rounded-md border border-zinc-500 bg-white px-3 py-2 dark:border-control dark:bg-surface-reading" onChange={(event) => setSiteUrl(event.target.value)} />
      </label>}
      {needEmail && <label className="block">Account email
        <input type="email" required autoFocus={!jiraCloud} autoComplete="email" disabled={busy} value={email}
          className="mt-1 block w-full rounded-md border border-zinc-500 bg-white px-3 py-2 dark:border-control dark:bg-surface-reading" onChange={(event) => setEmail(event.target.value)} />
      </label>}
      <label className="block">{secretLabel}
        <input type="password" required autoFocus={!needEmail || Boolean(account.site_url)} autoComplete="off" disabled={busy} value={secret}
          className="mt-1 block w-full rounded-md border border-zinc-500 bg-white px-3 py-2 dark:border-control dark:bg-surface-reading" onChange={(event) => setSecret(event.target.value)} />
      </label>
      {error && <p role="alert" className="text-disconnected">{error}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="primary" disabled={busy || !secret.trim() || (needEmail && !email.trim()) || (jiraCloud && !siteUrl.trim())}>
          {busy ? "Verifying…" : replacingKey ? "Verify and replace" : "Verify and connect"}
        </Button>
        {cancel}
      </div>
    </form>
  );
}

const accountStates = {
  connected: { label: "Connected", icon: CheckCircle, color: "text-task-done" },
  pending: { label: "Disconnected", icon: XCircle, color: "text-disconnected" },
  reauth_required: { label: "Reconnect required", icon: WarningCircle, color: "text-disconnected" },
  unavailable: { label: "Status unavailable", icon: WarningCircle, color: "text-ink-secondary" },
};

function AccountSummary({ status, detail, site, children }: {
  status: keyof typeof accountStates;
  detail?: string | null;
  site?: string | null;
  children?: ReactNode;
}) {
  const { label, icon: Icon, color } = accountStates[status];
  return (
    <div className="flex flex-wrap items-center gap-4 bg-surface-recessed px-4 py-4">
      <div className="min-w-0 flex-1 basis-48">
        <p role="status" className={`flex items-center gap-2 text-lg font-semibold ${color}`}>
          <Icon size={24} weight="fill" className="shrink-0" aria-hidden="true" />
          {label}
        </p>
        {detail && <p className="mt-1 pl-8 text-ink-primary">{detail}</p>}
        {site && <p className="pl-8 text-ink-secondary">{site}</p>}
      </div>
      {children}
    </div>
  );
}

function ManagementAction({ label, hint, disabled, onClick }: {
  label: string;
  hint: string;
  disabled: boolean;
  onClick: () => void;
}) {
  const description = useId();
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 px-4 py-3">
      <p id={description} className="flex-1 basis-52 text-ink-secondary">{hint}</p>
      <Button className="min-w-44" aria-describedby={description} disabled={disabled} onClick={onClick}>{label}</Button>
    </div>
  );
}

function SetupHelp({ connection }: { connection: DeploymentConnection }) {
  if (!connection.instructionsMarkdown && !connection.keyRequestUrl) return null;
  return (
    <div className="space-y-2">
      {connection.instructionsMarkdown && <ProfileInstructions source={connection.instructionsMarkdown} />}
      {connection.keyRequestUrl && <p className="font-medium">
        <ProfileLink href={connection.keyRequestUrl}>
          {connection.type === "gateway" ? "Get an API key" : `Get a credential for ${connection.label}`}
        </ProfileLink>
      </p>}
    </div>
  );
}

type PanelAction = { id: string; mode: "manage" | "edit" | "confirm" };

export function AccountPanel({ connection, legacyStatus }: {
  connection: DeploymentConnection;
  legacyStatus?: "reauth_required" | "unavailable";
}) {
  const [action, setAction] = useState<PanelAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const client = useQueryClient();
  const refresh = useCallback(async () => {
    await client.invalidateQueries({ queryKey: connectionsKey });
    void client.invalidateQueries({ queryKey: keys.authStatus });
    void client.invalidateQueries({ queryKey: keys.graphHealth });
    void client.invalidateQueries({ queryKey: keys.gatewayHealth });
  }, [client]);
  const onConnected = useCallback(() => {
    setAction(null);
    void refresh();
  }, [refresh]);

  function show(next: PanelAction | null) {
    setError("");
    setResult("");
    setAction(next);
  }

  async function act(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setResult("");
    setError("");
    try {
      await fn();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  const gateway = connection.type === "gateway";
  const connectLabel = gateway ? "Add API key" : "Connect";
  const { accounts, endpoint, tenantId } = connection;
  const multiple = accounts.length > 1;
  const pending = accounts.find((account) => account.status === "pending");
  const active = accounts.find((account) => account.id === action?.id);
  const locked = busy || (!!active && action?.mode !== "manage");

  function add() {
    // A cancelled setup already has an empty slot. Resume it instead of
    // accumulating a new disconnected account on every attempt.
    if (pending) {
      show({ id: pending.id, mode: "edit" });
      return;
    }
    void act(async () => {
      const account = await connectionsApi.add(connection.id);
      await refresh();
      show({ id: account.id, mode: "edit" });
    });
  }

  function sync(account: ConnectionAccount) {
    void act(async () => {
      const summary = await connectionsApi.sync(connection.id, account.id);
      const failures = summary.failed.length ? ` Failed sources: ${summary.failed.join(", ")}.` : "";
      setResult(`${account.identity || connection.label}: ${summary.items} items synced.${failures}`);
      await refresh();
    });
  }

  if (connection.type === "hackernews") {
    return <div className="space-y-3 text-sm"><p>No sign-in required.</p><SetupHelp connection={connection} /></div>;
  }

  return (
    <section className="space-y-4 text-sm leading-5 [overflow-wrap:anywhere]" aria-label={`${connection.label} accounts`}>
      {endpoint && (!gateway || multiple) && <p className="text-ink-secondary">Endpoint: {endpoint}</p>}
      {tenantId && <p className="text-ink-secondary">Microsoft tenant: {tenantId}</p>}
      {accounts.length === 0 && (
        <div className="rounded-lg border border-separator overflow-hidden">
          <AccountSummary status="pending" detail={gateway ? endpoint : undefined}>
            <Button variant="primary" disabled={busy} onClick={add}>{connectLabel}</Button>
          </AccountSummary>
        </div>
      )}
      {accounts.map((account, index) => {
        const mode = action?.id === account.id ? action.mode : null;
        const status = account.legacy && account.status === "connected" && legacyStatus ? legacyStatus : account.status;
        const connected = status === "connected";
        const isPending = status === "pending";
        const keyName = multiple ? `Gateway key ${index + 1}` : "Gateway key";
        const name = gateway ? keyName : account.identity || `Account ${index + 1}`;
        const identity = multiple ? name : gateway ? endpoint : account.identity;
        const edit = () => show({ id: account.id, mode: "edit" });
        const confirm = () => show({ id: account.id, mode: "confirm" });
        return (
          <div key={account.id} role="group" aria-label={name} className="overflow-hidden rounded-lg border border-separator">
            <AccountSummary status={status} detail={identity} site={mode === "edit" ? null : account.site_url}>
              {mode !== "edit" && mode !== "confirm" && <>
                {(isPending || status === "reauth_required") && <Button variant="primary" disabled={locked} onClick={edit}>
                  {isPending ? connectLabel : "Reconnect"}
                </Button>}
                {(!isPending || multiple) && <Button
                  className="inline-flex items-center gap-2 border-control"
                  aria-expanded={mode === "manage"} disabled={locked}
                  onClick={() => show(mode === "manage" ? null : { id: account.id, mode: "manage" })}>
                  Manage
                  <CaretDown size={14} weight="bold" aria-hidden="true" className={mode === "manage" ? "rotate-180" : ""} />
                </Button>}
              </>}
            </AccountSummary>
            {mode === "manage" && (
              <div className="divide-y divide-separator border-t border-separator">
                {connected && !gateway && <ManagementAction label="Sync" hint="Fetch the latest items from this account."
                  disabled={busy} onClick={() => sync(account)} />}
                {(connected || status === "unavailable") && <ManagementAction label={gateway ? "Replace key" : "Reconnect"}
                  hint={gateway ? "Update the key used by this connection." : "Sign in again with this account."}
                  disabled={busy} onClick={edit} />}
                {!isPending && <ManagementAction label={gateway ? "Add another key" : "Add another account"}
                  hint={gateway ? "Keep this key and set up a separate connection." : "Connect a different account alongside this one."}
                  disabled={busy} onClick={add} />}
                <ManagementAction label={isPending ? "Discard" : "Disconnect"}
                  hint={isPending ? "Remove this unfinished setup." : `Remove this ${gateway ? "key" : "account"} from ${APP_NAME}.`}
                  disabled={busy} onClick={confirm} />
              </div>
            )}
            {mode === "edit" && (
              <div className="space-y-4 border-t border-separator p-4">
                {gateway && connected && <p>Your current key stays connected until the new key is verified.</p>}
                <SetupHelp connection={connection} />
                <CredentialForm connection={connection} account={account} onConnected={onConnected}
                  onCancel={() => show(null)} />
              </div>
            )}
            {mode === "confirm" && <div className="space-y-3 border-t border-separator p-4">
              <p>{isPending ? `Discard setup for ${name}?` : `Disconnect ${name} from ${connection.label}?`}</p>
              <div className="flex flex-wrap gap-3">
                <Button disabled={busy} onClick={() => void act(async () => {
                  await connectionsApi.remove(connection.id, account.id);
                  show(null);
                  await refresh();
                })}>{isPending ? "Confirm discard" : "Confirm disconnect"}</Button>
                <Button variant="ghost" disabled={busy} onClick={() => show(null)}>Cancel</Button>
              </div>
            </div>}
          </div>
        );
      })}
      {(!accounts.length || (pending && !multiple && !active)) && <SetupHelp connection={connection} />}
      {busy && <p role="status">Working…</p>}
      {result && <p role="status">{result}</p>}
      {error && <p role="alert" className="text-disconnected">{error}</p>}
    </section>
  );
}
