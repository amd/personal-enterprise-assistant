# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""List deployment connections and manage the user's accounts within each connection."""

from __future__ import annotations

import hmac
import re
import threading
import time
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr

from ...auth.connect import Verdict, basic_header, store_github, store_jira
from ...auth.gmail_auth import GmailAuth
from ...auth.graph_auth import GraphAuth, poll_interval
from ...connectors.jira import PROBE_JQL
from ...deployment import ConnectionSpec, DeploymentProfile, ProfileError, load_deployment
from ...diagnostics import failure, record
from ...errors import AuthError, ConfigError, CosError, JiraToolError
from ...integrations.graph.client import GraphClient
from ...integrations.jira import cloud
from ...net.tls import ssl_context
from ...storage.connection_accounts import KEYS, AccountRepo, ConnectionAccount, binding_for
from ..deps import Db
from ..schemas import GraphFinish, GraphStart
from .auth import invalidate_connection_health

router = APIRouter(prefix="/connections", tags=["connections"])
# Serializes credential activation and deletion, including changes spanning SQLite
# and the OS vault. Network verification for unrelated accounts runs independently.
_write_lock = threading.RLock()


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_endpoint: str | None = None
    expected_tenant_id: str | None = None


class Credential(Target):
    site_url: str | None = None
    email: str = ""
    credential: SecretStr


class AccountView(BaseModel):
    id: str
    identity: str | None
    status: str
    legacy: bool
    site_url: str | None = None


class ConnectionView(ConnectionSpec):
    accounts: list[AccountView]


class ConnectionList(BaseModel):
    schemaVersion: int
    connections: list[ConnectionView]


def _profile() -> DeploymentProfile:
    try:
        return load_deployment()
    except ProfileError as exc:
        raise HTTPException(422, str(exc)) from None


def current_connection(connection_id: str) -> ConnectionSpec:
    spec = next((s for s in _profile().connections if s.id == connection_id), None)
    if spec is None:
        raise HTTPException(404, "Connection is no longer present in the deployment profile.")
    return spec


def _target(spec: ConnectionSpec, body: Target) -> None:
    if body.expected_endpoint != spec.endpoint or body.expected_tenant_id != spec.tenant_id:
        raise HTTPException(
            409, "The connection target changed. Review the new endpoint before reconnecting."
        )


def _get(conn: Db, connection_id: str, account_id: str) -> tuple[ConnectionSpec, ConnectionAccount]:
    spec = current_connection(connection_id)
    account = AccountRepo(conn).account(connection_id, account_id)
    if account is None:
        raise HTTPException(404, "Account is no longer available.")
    if account.kind != spec.type:
        raise HTTPException(
            409,
            "Use the original connection type, or give the replacement connection a new ID.",
        )
    return spec, account


def _view(account: ConnectionAccount, spec: ConnectionSpec) -> AccountView:
    status = account.status_for(spec)
    # Gateway recovery names a connection, but each saved key has its own account.
    if spec.type == "gateway" and status == "connected" and not account.store().get("gateway.key"):
        status = "reauth_required"
    return AccountView(
        id=account.id,
        identity=account.identity,
        status=status,
        legacy=account.legacy,
        site_url=(
            "https://" + account.principal.removeprefix("https://").partition("/")[0]
            if spec.auth_method == "cloud-api-token"
            and account.principal
            and account.principal.startswith("https://")
            else None
        ),
    )


@router.get("", response_model=ConnectionList)
def connections(conn: Db) -> ConnectionList:
    profile = _profile()
    repo = AccountRepo(conn)
    with _write_lock:
        repo.migrate_legacy(profile)
    return ConnectionList(
        schemaVersion=1,
        connections=[
            ConnectionView(
                **spec.model_dump(by_alias=True),
                accounts=[_view(a, spec) for a in repo.accounts_for(spec.id)],
            )
            for spec in profile.connections
        ],
    )


@router.post("/{connection_id}/accounts", response_model=AccountView, status_code=201)
def add_account(connection_id: str, conn: Db) -> AccountView:
    spec = current_connection(connection_id)
    if spec.type not in KEYS:
        raise HTTPException(400, "This connection does not use accounts.")
    return _view(AccountRepo(conn).create(spec), spec)


def _activate(
    conn: Db,
    account: ConnectionAccount,
    stage: ConnectionAccount,
    identity: str,
    principal: str | None = None,
) -> None:
    with _write_lock:
        current = current_connection(account.connection_id)
        if stage.binding != binding_for(current):
            raise HTTPException(409, "The connection target changed during verification.")
        repo = AccountRepo(conn)
        fresh = repo.account(account.connection_id, account.id)
        if fresh != account:
            raise HTTPException(409, "The account changed during verification. Try again.")
        if current.type == "github" or current.auth_method == "mcp-basic":
            principal = identity.casefold()
            if account.legacy and account.identity and not account.principal:
                # Older installations did not retain a verified subject for these
                # tokens. Only the same credential can bind that historical data.
                name = KEYS[account.kind][0]
                before = account.store().get(name) or ""
                after = stage.store().get(name) or ""
                if not hmac.compare_digest(before.encode(), after.encode()):
                    raise HTTPException(
                        409, "Add a separate account for the replacement credential."
                    )
        if (
            account.identity
            and account.kind in {"gmail", "microsoft", "github", "jira"}
            and (account.kind != "jira" or current.auth_method == "mcp-basic")
            and not (
                account.legacy and account.kind in {"jira", "github"} and account.principal is None
            )
            and identity.casefold() != account.identity.casefold()
        ):
            raise HTTPException(409, "Sign in with the original account or add a separate account.")
        if account.principal and principal and account.principal != principal:
            raise HTTPException(
                409, "This identity differs from the linked account. Add a separate account."
            )
        if (
            account.identity
            and current.auth_method == "mcp-pat"
            and account.binding == stage.binding
        ):
            # This MCP service does not return a verified subject for a PAT.
            # A replacement could be another user. Give it a separate account.
            old_header = account.store().get("jira.mcp_authorization") or ""
            new_header = stage.store().get("jira.mcp_authorization") or ""
            if not hmac.compare_digest(old_header.encode(), new_header.encode()):
                raise HTTPException(409, "Add a separate account for the replacement Jira PAT.")
        # Legacy callers (including calendar approval) continue to use their original
        # vault keys on reconnect to the original service.
        if account.generation == "legacy" and account.binding == stage.binding:
            old, new = account.store(), stage.store()
            for key in KEYS[account.kind]:
                value = new.get(key)
                if value is None:
                    old.delete(key)
                else:
                    old.set(key, value)
            repo.activate(account, account, identity, principal or account.principal)
            stage.clear()
        else:
            repo.activate(account, stage, identity, principal)
            account.clear()


def _verify_gateway(spec: ConnectionSpec, key: str, stage: ConnectionAccount) -> str:
    assert spec.endpoint
    url = spec.endpoint.rstrip("/") + "/models"
    headers = (
        {"Authorization": "Bearer " + key}
        if spec.auth_method == "bearer-key"
        else {"Ocp-Apim-Subscription-Key": key}
    )
    with httpx.Client(verify=ssl_context(), timeout=15, follow_redirects=False) as client:
        if client.get(url).status_code not in {401, 403}:
            raise HTTPException(400, "The gateway must require a credential to list models.")
        reply = client.get(url, headers=headers)
        payload = reply.json() if reply.status_code == 200 else None
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise HTTPException(400, "The gateway did not verify this key.")
    stage.store().set("gateway.key", key)
    return spec.endpoint


@router.post("/{connection_id}/accounts/{account_id}/verify", response_model=AccountView)
def verify(
    connection_id: str, account_id: str, body: Credential, conn: Db, request: Request
) -> AccountView:
    spec, account = _get(conn, connection_id, account_id)
    _target(spec, body)
    record("connection.attempt", provider=spec.type, mode="verify")
    key = body.credential.get_secret_value()
    if not key.strip() or any(not c.isprintable() for c in key):
        raise HTTPException(422, "Enter a valid credential.")
    email = body.email.strip().lower()
    stage = account.staging(spec)
    principal = None
    try:
        if spec.type == "gmail":
            password = key.replace(" ", "")
            if not re.fullmatch(r"[a-z0-9.]+@(?:gmail|googlemail)\.com", email) or not re.fullmatch(
                r"[A-Za-z0-9]{16}", password
            ):
                raise HTTPException(
                    422, "Enter a personal Gmail address and 16-character app password."
                )
            GmailAuth(stage.store()).connect(email, password)
            identity = email
        elif spec.type == "jira" and spec.auth_method == "cloud-api-token":
            if not email or ":" in email or not email.isprintable():
                raise HTTPException(422, "Enter the email address associated with the API token.")
            try:
                site = cloud.cloud_site(body.site_url or "")
            except ConfigError:
                raise HTTPException(
                    422, "Enter a Jira Cloud site such as https://example.atlassian.net."
                ) from None
            if account.identity and not (account.principal or "").startswith(site + "/"):
                raise HTTPException(409, "Add a separate account for a different Jira site.")
            authorization = basic_header(email, key)
            principal, _ = cloud.search(site, authorization, {"jql": PROBE_JQL, "limit": 1})
            if account.principal and account.principal != principal:
                raise HTTPException(409, "Add a separate account for a different Jira user.")
            stage.store().set("jira.mcp_url", site)
            stage.store().set("jira.mcp_authorization", authorization)
            identity = email
        elif spec.type in {"github", "jira"}:
            if spec.type == "github":
                result = store_github(key, store=stage.store(), require_verified=True)
            else:
                if spec.auth_method == "mcp-basic" and not email:
                    raise HTTPException(
                        422, "Enter the email address associated with the API token."
                    )
                assert spec.endpoint
                result = store_jira(
                    "",
                    spec.endpoint,
                    stage.store(),
                    email=email if spec.auth_method == "mcp-basic" else "",
                    token=key,
                    require_verified=True,
                )
            if result.verdict != Verdict.VERIFIED:
                raise HTTPException(400, "The service could not verify this credential.")
            identity = (
                email if spec.type == "jira" and spec.auth_method == "mcp-basic" else result.account
            )
        elif spec.type == "gateway":
            identity = _verify_gateway(spec, key, stage)
        else:
            raise HTTPException(
                400, "Use the authentication method configured for this connection."
            )
        _activate(conn, account, stage, identity, principal)
    except HTTPException as exc:
        failure("connection.verify_failed", exc, provider=spec.type)
        stage.clear()
        raise
    except (AuthError, CosError, ValueError, httpx.HTTPError, RuntimeError) as exc:
        failure("connection.verify_failed", exc, provider=spec.type)
        stage.clear()
        detail = "Could not verify the credential with the configured service."
        if spec.type == "jira" and spec.auth_method == "cloud-api-token":
            if isinstance(exc, AuthError):
                detail = (
                    "Jira Cloud refused the credential. Reconnect using the email and classic API "
                    "token for this site."
                )
            elif isinstance(exc, JiraToolError) and exc.status == 403:
                detail = (
                    "Jira Cloud denied access. Ask your Jira administrator to check "
                    "site access and the Browse Projects permission."
                )
        raise HTTPException(400, detail) from None
    if account.legacy:
        invalidate_connection_health(request, account.kind)
    if spec.type == "gateway":
        from ...config import get_settings
        from ...models.configured_gateways import refresh_running

        refresh_running(get_settings())
    record("connection.connected", provider=spec.type)
    return _view(_get(conn, connection_id, account_id)[1], spec)


@router.post(
    "/{connection_id}/accounts/{account_id}/start",
    response_model=GraphStart,
    response_model_exclude_none=True,
)
def start(connection_id: str, account_id: str, body: Target, conn: Db) -> dict[str, Any]:
    spec, account = _get(conn, connection_id, account_id)
    _target(spec, body)
    record("connection.attempt", provider=spec.type, mode="device")
    if spec.type != "microsoft":
        raise HTTPException(400, "Device sign-in is available for Microsoft connections.")
    stage = account.staging(spec, device_flow=True)
    auth = GraphAuth(stage.store(), tenant=spec.tenant_id or "organizations")
    with _write_lock:
        if AccountRepo(conn).account(connection_id, account_id) != account:
            raise HTTPException(409, "The account changed. Reopen it and try again.")
        if cached := auth.pending_code():
            return {
                "already": False,
                "user_code": cached["user_code"],
                "verification_url": cached["verification_url"],
                "expires_in": max(0, int(cached["expires_at"] - time.time())),
                "interval": poll_interval(cached),
                "message": cached.get("message", ""),
            }
        account.remember_device(stage)
        try:
            code = auth.start()
        except (CosError, httpx.HTTPError) as exc:
            failure("connection.start_failed", exc, provider=spec.type)
            account.forget_device()
            raise HTTPException(400, "Microsoft could not start sign-in.") from None
    return {
        "already": False,
        "user_code": code.user_code,
        "verification_url": code.verification_url,
        "expires_in": code.expires_in,
        "interval": code.interval,
        "message": code.message,
    }


@router.post("/{connection_id}/accounts/{account_id}/finish", response_model=GraphFinish)
def finish(connection_id: str, account_id: str, conn: Db, request: Request) -> GraphFinish:
    spec, account = _get(conn, connection_id, account_id)
    if spec.type != "microsoft":
        raise HTTPException(400, "Device sign-in is available for Microsoft connections.")
    stage = account.staging(spec, device_flow=True)
    auth = GraphAuth(stage.store(), tenant=spec.tenant_id or "organizations")
    with _write_lock:
        if AccountRepo(conn).account(connection_id, account_id) != account:
            raise HTTPException(409, "The account changed. Reopen it and try again.")
        try:
            who = auth.poll_once()
            if who is None:
                raise HTTPException(
                    409,
                    {
                        "reason": "authorization_pending",
                        "retry_after": poll_interval(auth.pending_code() or {}),
                    },
                )
            if spec.tenant_id and (who.tenant_id or "").lower() != spec.tenant_id.lower():
                raise HTTPException(400, "Sign in with an account from the configured tenant.")
            me = GraphClient(auth).me()
            identity = me.get("userPrincipalName") or who.upn
            if not isinstance(identity, str) or not identity or not me.get("id"):
                raise HTTPException(400, "Microsoft could not verify the account identity.")
            if not who.tenant_id:
                raise HTTPException(400, "Microsoft could not verify the organizational tenant.")
            principal = who.tenant_id.lower() + "/" + str(me["id"]).lower()
            _activate(conn, account, stage, identity, principal)
            # Once promoted, the staged token is the active credential.
            fresh = AccountRepo(conn).account(connection_id, account_id)
            assert fresh is not None
            fresh.forget_device()
        except HTTPException as exc:
            failure("connection.finish_failed", exc, provider=spec.type)
            if exc.status_code != 409 or not auth.pending_code():
                stage.clear()
            raise
        except (CosError, httpx.HTTPError, ValueError) as exc:
            failure("connection.finish_failed", exc, provider=spec.type)
            stage.clear()
            raise HTTPException(400, "Microsoft could not verify this sign-in.") from None
    if account.legacy:
        invalidate_connection_health(request, account.kind)
    record("connection.connected", provider=spec.type)
    return GraphFinish(upn=identity, scopes=len(who.scopes))


@router.delete("/{connection_id}/accounts/{account_id}", status_code=204)
def disconnect(connection_id: str, account_id: str, conn: Db, request: Request) -> Response:
    with _write_lock:
        spec, account = _get(conn, connection_id, account_id)
        if account.kind == "microsoft":
            account.forget_device()
        account.clear()
        AccountRepo(conn).remove(account)
    if account.legacy:
        invalidate_connection_health(request, account.kind)
    if spec.type == "gateway":
        from ...config import get_settings
        from ...models.configured_gateways import refresh_running

        refresh_running(get_settings())
    return Response(status_code=204)
