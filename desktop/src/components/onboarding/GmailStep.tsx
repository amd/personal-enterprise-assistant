// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, type FormEvent } from "react";
import { openUrl } from "@tauri-apps/plugin-opener";
import { ApiError } from "../../lib/api";
import { Button } from "../ui/Button";

export function GmailStep({ onConnected, verify }: {
  onConnected: () => void;
  verify: (email: string, password: string) => Promise<unknown>;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  async function connect(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    const credential = password;
    setPassword("");
    try {
      await verify(email.trim(), credential);
      setSaved(true);
      onConnected();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : "Could not connect to Gmail. Check the email and app password, then try again.");
    } finally {
      setBusy(false);
    }
  }

  if (saved) return <p role="status">Gmail connected as {email.trim()}.</p>;
  return (
    <form className="space-y-3" onSubmit={(event) => void connect(event)}>
      <ol className="list-decimal space-y-1 pl-5">
        <li>Turn on <strong>2-Step Verification</strong> in your Google Account if it is off.</li>
        <li>Open Google app passwords below. Enter <strong>Chief of Staff</strong> as the app name and select <strong>Create</strong>.</li>
        <li>Copy the 16-character password Google shows. Enter your Gmail address and paste that password below, then select <strong>Connect Gmail</strong>.</li>
      </ol>
      <Button type="button" onClick={() => void openUrl("https://myaccount.google.com/apppasswords")}>Open Google app passwords</Button>
      <label className="block">Gmail address
        <input type="email" required autoComplete="email" value={email} disabled={busy}
          className="block w-full rounded border px-2 py-1" onChange={(event) => setEmail(event.target.value)} />
      </label>
      <label className="block">Google app password
        <input type="password" required autoComplete="off" value={password} disabled={busy}
          className="block w-full rounded border px-2 py-1" onChange={(event) => setPassword(event.target.value)} />
      </label>
      {error && <p role="alert">{error}</p>}
      <Button type="submit" variant="primary" disabled={busy || !email.trim() || !password.trim()}>
        {busy ? "Connecting…" : "Connect Gmail"}
      </Button>
    </form>
  );
}
