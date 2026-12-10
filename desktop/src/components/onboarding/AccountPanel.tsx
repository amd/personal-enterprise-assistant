// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useMemo, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { connectionsApi, connectionsKey, type DeploymentConnection, type ConnectionAccount } from "../../lib/connections";
import { keys } from "../../hooks/useApi";
import { Button } from "../ui/Button";
import { GmailStep } from "./GmailStep";
import { GraphStep } from "./GraphStep";
import { ProfileInstructions, ProfileLink } from "./ProfileInstructions";

function message(error: unknown) {
  return error instanceof Error ? error.message : "The request did not complete.";
}

function CredentialForm({ connection, account, onConnected }: {
  connection: DeploymentConnection; account: ConnectionAccount; onConnected: () => void;
}) {
  const [email, setEmail] = useState(connection.authMethod === "cloud-api-token" ? account.identity ?? "" : "");
  const [siteUrl, setSiteUrl] = useState(account.site_url ?? "");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const jiraCloud = connection.type === "jira" && connection.authMethod === "cloud-api-token";
  const needEmail = jiraCloud || connection.authMethod === "mcp-basic";
  const secretLabel = connection.type === "gateway" ? "API key" : "API token";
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

  if (connection.type === "microsoft") return <GraphStep onConnected={onConnected} accountAuth={graph} />;
  if (connection.type === "gmail") return <GmailStep onConnected={onConnected}
    verify={(address, password) => connectionsApi.verify(connection, account.id, password, address)} />;

  return (
    <form className="space-y-3" onSubmit={(event) => void submit(event)}>
      {jiraCloud && <label className="block">Jira Cloud site URL
        <input type="url" required autoComplete="url" disabled={busy} readOnly={Boolean(account.site_url)}
          placeholder="https://your-site.atlassian.net" value={siteUrl}
          className="mt-1 block w-full rounded border px-2 py-1" onChange={(event) => setSiteUrl(event.target.value)} />
      </label>}
      {needEmail && <label className="block">Account email
        <input type="email" required autoComplete="email" disabled={busy} value={email}
          className="mt-1 block w-full rounded border px-2 py-1" onChange={(event) => setEmail(event.target.value)} />
      </label>}
      <label className="block">{secretLabel}
        <input type="password" required autoComplete="off" disabled={busy} value={secret}
          className="mt-1 block w-full rounded border px-2 py-1" onChange={(event) => setSecret(event.target.value)} />
      </label>
      {error && <p role="alert">{error}</p>}
      <Button type="submit" variant="primary" disabled={busy || !secret.trim() || (needEmail && !email.trim()) || (jiraCloud && !siteUrl.trim())}>
        {busy ? "Verifying…" : "Verify and connect"}
      </Button>
    </form>
  );
}

const statusText: Record<ConnectionAccount["status"], string> = {
  pending: "Awaiting sign-in", connected: "Connected", reauth_required: "Sign in again",
};

export function AccountPanel({ connection }: { connection: DeploymentConnection }) {
  const [editing, setEditing] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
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
  const onConnected = useCallback(() => { setEditing(null); void refresh(); }, [refresh]);

  async function act(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setResult("");
    setError("");
    try { await fn(); } catch (cause) { setError(message(cause)); }
    finally { setBusy(false); }
  }

  return (
    <section className="space-y-4" aria-label={`${connection.label} accounts`}>
      {connection.endpoint && <p className="break-all text-sm">Endpoint: {connection.endpoint}</p>}
      {connection.tenantId && <p className="break-all text-sm">Microsoft tenant: {connection.tenantId}</p>}
      {connection.instructionsMarkdown && <ProfileInstructions source={connection.instructionsMarkdown} />}
      {connection.keyRequestUrl && <ProfileLink href={connection.keyRequestUrl}>Get a credential for {connection.label}</ProfileLink>}
      {connection.type === "hackernews" ? <p>No sign-in required.</p> : (
        <>
          {connection.accounts.map((account) => (
            <div key={account.id} className="space-y-3 border-t border-zinc-200 pt-3 dark:border-separator">
              <p><strong>{account.identity || "Account"}</strong> · {statusText[account.status]}</p>
              {account.site_url && <p className="break-all text-sm">{account.site_url}</p>}
              {editing === account.id ? (
                <>
                  <CredentialForm connection={connection} account={account} onConnected={onConnected} />
                  <Button variant="ghost" onClick={() => setEditing(null)}>Cancel sign-in</Button>
                </>
              ) : (
                <div className="flex flex-wrap gap-2">
                  <Button disabled={busy} onClick={() => {
                    setConfirm(null); setError(""); setResult(""); setEditing(account.id);
                  }}>{account.status === "pending" ? "Connect" : "Reconnect"}</Button>
                  {account.status === "connected" && connection.type !== "gateway" &&
                    <Button disabled={busy} onClick={() => void act(async () => {
                      const summary = await connectionsApi.sync(connection.id, account.id);
                      const failures = summary.failed.length ? ` Failed sources: ${summary.failed.join(", ")}.` : "";
                      setResult(`${account.identity || connection.label}: ${summary.items} items synced.${failures}`);
                      await refresh();
                    })}>Sync</Button>}
                  <Button disabled={busy} variant="ghost" onClick={() => setConfirm(account.id)}>Disconnect</Button>
                </div>
              )}
              {confirm === account.id && <div className="space-y-2">
                <p>Disconnect {account.identity || "this account"} from {connection.label}?</p>
                <Button disabled={busy} onClick={() => void act(async () => {
                  await connectionsApi.remove(connection.id, account.id);
                  setConfirm(null);
                  await refresh();
                })}>Confirm disconnect</Button>
                <Button variant="ghost" disabled={busy} onClick={() => setConfirm(null)}>Cancel</Button>
              </div>}
            </div>
          ))}
          <Button disabled={busy || editing !== null} onClick={() => void act(async () => {
            setConfirm(null);
            const account = await connectionsApi.add(connection.id);
            await refresh();
            setEditing(account.id);
          })}>{connection.accounts.length ? "Add another account" : "Add account"}</Button>
          {busy && <p role="status">Working…</p>}
          {result && <p role="status">{result}</p>}
          {error && <p role="alert">{error}</p>}
        </>
      )}
    </section>
  );
}
