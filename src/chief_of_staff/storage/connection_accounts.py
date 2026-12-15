# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Account identities and credential bindings. SQLite holds only non-secret metadata."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import sqlite3
from dataclasses import dataclass, replace
from uuid import uuid4

from .. import config
from ..auth.graph_auth import GraphAuth
from ..auth.secrets import SecretStore
from ..deployment import ConnectionSpec, DeploymentProfile
from .db import transaction


def binding_for(spec: ConnectionSpec) -> str:
    fields: list[object] = [
        spec.type, spec.auth_method, str(spec.endpoint or ""), str(spec.tenant_id or "")
    ]
    if spec.routes:
        # Preserve the original binding byte-for-byte for connections without
        # routes. New endpoints require verification before an existing key
        # can be sent to them. Display location does not affect credentials.
        fields.append({name: route.endpoint for name, route in sorted(spec.routes.items())})
    return json.dumps(fields)


class ScopedStore(SecretStore):
    """Use an app-generated prefix in both Credential Manager and the DPAPI file vault."""

    def __init__(
        self, base: SecretStore, prefix: str, *, aliases: dict[str, str] | None = None
    ) -> None:
        super().__init__()
        self.base = base
        self.prefix = prefix
        self.aliases = aliases or {}

    def get(self, key: str) -> str | None:
        return self.base.get(self.aliases.get(key, self.prefix + key))

    def set(self, key: str, value: str) -> None:
        self.base.set(self.aliases.get(key, self.prefix + key), value)

    def delete(self, key: str) -> None:
        self.base.delete(self.aliases.get(key, self.prefix + key))


KEYS = {
    "microsoft": ("graph.token", "graph.devicecode", "teams.skypetoken"),
    "gmail": ("gmail.personal.imap",),
    "github": ("github.token",),
    "jira": ("jira.mcp_authorization", "jira.mcp_url"),
    "gateway": ("gateway.key",),
}


@dataclass(frozen=True)
class ConnectionAccount:
    id: str
    connection_id: str
    kind: str
    binding: str
    identity: str | None
    generation: str
    legacy: bool
    principal: str | None = None
    needs_reauth: bool = False

    def usable(self, spec: ConnectionSpec) -> bool:
        return (
            not self.needs_reauth
            and self.identity is not None
            and self.binding == binding_for(spec)
            and self.connection_id == spec.id
        )

    def status_for(self, spec: ConnectionSpec) -> str:
        if self.needs_reauth or self.binding != binding_for(spec):
            return "reauth_required"
        return "connected" if self.identity else "pending"

    def store(self, base: SecretStore | None = None) -> SecretStore:
        base = base if base is not None else SecretStore()
        if self.generation == "legacy":
            if self.kind == "gateway" and self.principal:
                return ScopedStore(base, "", aliases={"gateway.key": self.principal})
            return base
        # Only local account IDs and generation values determine vault names.
        return ScopedStore(base, f"conn.{self.id}.{self.generation}.")

    def staging(self, spec: ConnectionSpec, *, device_flow: bool = False) -> ConnectionAccount:
        salt = self.generation + binding_for(spec)
        generation = hashlib.sha256(salt.encode()).hexdigest() if device_flow else uuid4().hex
        return replace(self, binding=binding_for(spec), generation=generation)

    def pending_device(self) -> ConnectionAccount | None:
        generation = SecretStore().get(f"conn.{self.id}.pending_device")
        if not generation or generation == self.generation:
            return None
        return replace(self, generation=generation)

    def remember_device(self, stage: ConnectionAccount) -> None:
        self.forget_device()
        SecretStore().set(f"conn.{self.id}.pending_device", stage.generation)

    def forget_device(self) -> None:
        if pending := self.pending_device():
            pending.clear()
        SecretStore().delete(f"conn.{self.id}.pending_device")

    def clear(self) -> None:
        store = self.store()
        for key in KEYS[self.kind]:
            store.delete(key)


class AccountRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def accounts_for(self, connection_id: str) -> list[ConnectionAccount]:
        rows = self.conn.execute(
            "SELECT * FROM connection_accounts WHERE connection_id=? ORDER BY rowid",
            (connection_id,),
        )
        return [ConnectionAccount(**dict(row)) for row in rows]

    def account(self, connection_id: str, account_id: str) -> ConnectionAccount | None:
        row = self.conn.execute(
            "SELECT * FROM connection_accounts WHERE connection_id=? AND id=?",
            (connection_id, account_id),
        ).fetchone()
        return ConnectionAccount(**dict(row)) if row else None

    def _insert(self, account: ConnectionAccount) -> None:
        self.conn.execute(
            "INSERT INTO connection_accounts(id,connection_id,kind,binding,"
            "identity,principal,generation,legacy) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                account.id,
                account.connection_id,
                account.kind,
                account.binding,
                account.identity,
                account.principal,
                account.generation,
                account.legacy,
            ),
        )

    def create(self, spec: ConnectionSpec) -> ConnectionAccount:
        account = ConnectionAccount(
            uuid4().hex, spec.id, spec.type, binding_for(spec), None, uuid4().hex, False
        )
        self._insert(account)
        return account

    def activate(
        self,
        old: ConnectionAccount,
        new: ConnectionAccount,
        identity: str,
        principal: str | None = None,
    ) -> None:
        cursor = self.conn.execute(
            "UPDATE connection_accounts SET binding=?, needs_reauth=0, identity=?, principal=?, "
            "generation=?, legacy=? "
            "WHERE id=? AND generation=?",
            (
                new.binding,
                identity,
                principal,
                new.generation,
                old.legacy and old.binding == new.binding,
                old.id,
                old.generation,
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError("The connection changed. Reopen it and try again.")

    def mark_expired(self, account: ConnectionAccount) -> None:
        self.conn.execute(
            "UPDATE connection_accounts SET needs_reauth=1 WHERE id=? AND generation=?",
            (account.id, account.generation),
        )

    def remove(self, account: ConnectionAccount) -> None:
        self.conn.execute("DELETE FROM connection_accounts WHERE id=?", (account.id,))

    def migrate_legacy(self, profile: DeploymentProfile) -> None:
        """Adopt at most one pre-profile account per type and keep its historical item IDs."""
        store = SecretStore()
        for spec in profile.connections:
            if spec.type not in KEYS:
                continue
            if self.conn.execute(
                "SELECT 1 FROM adopted_connection_types WHERE kind=?", (spec.type,)
            ).fetchone():
                continue
            identity = self._legacy_identity(spec, store)
            if not identity:
                continue
            with transaction(self.conn):
                inserted = self.conn.execute(
                    "INSERT OR IGNORE INTO adopted_connection_types(kind) VALUES(?)", (spec.type,)
                )
                if inserted.rowcount:
                    self._insert(
                        ConnectionAccount(
                            uuid4().hex,
                            spec.id,
                            spec.type,
                            binding_for(spec),
                            identity,
                            "legacy",
                            True,
                            self._legacy_principal(spec, store),
                        )
                    )

    @staticmethod
    def _legacy_principal(spec: ConnectionSpec, store: SecretStore) -> str | None:
        if spec.type == "microsoft":
            return GraphAuth(store).principal()
        if spec.type == "gateway":
            from ..config import get_settings
            from ..models.provider import key_store_name

            return key_store_name(get_settings().models.cloud_provider_name)
        if spec.type == "jira" and spec.auth_method == "mcp-basic":
            header = store.get("jira.mcp_authorization") or ""
            scheme, _, encoded = header.partition(" ")
            if scheme.lower() == "basic":
                try:
                    user, sep, _ = base64.b64decode(encoded, validate=True).decode().partition(":")
                except (binascii.Error, UnicodeError):
                    return None
                return user.casefold() if sep and user else None
        return None

    @staticmethod
    def _legacy_identity(spec: ConnectionSpec, store: SecretStore) -> str | None:
        if (
            spec.type == "gateway"
            and spec.endpoint
            and spec.auth_method == "api-key"
            and not spec.routes
        ):
            # The old key had a fixed server, stored separately from its value.
            # A modified deployment must never inherit that credential.
            original_key = AccountRepo._legacy_principal(spec, store)
            if (
                hashlib.sha256(spec.endpoint.encode()).hexdigest()
                == config.LEGACY_GATEWAY_URL_SHA256
                and original_key
                and store.has(original_key)
            ):
                return spec.endpoint
        if spec.type == "gmail":
            record = store.get_json("gmail.personal.imap") or {}
            return (
                record["email"]
                if isinstance(record, dict) and isinstance(record.get("email"), str)
                else None
            )
        if spec.type == "microsoft":
            auth = GraphAuth(store)
            who = auth.identity()
            if (
                who
                and auth.is_authenticated()
                and (
                    not spec.tenant_id
                    or str(spec.tenant_id).lower()
                    in {"organizations", (who.tenant_id or "").lower()}
                )
            ):
                return who.upn
        if spec.type == "github" and store.has("github.token"):
            return "GitHub account"
        if spec.type == "jira":
            from ..integrations.jira.mcp_client import JiraMCPClient

            client = JiraMCPClient(store=store)
            expected_scheme = "basic" if spec.auth_method == "mcp-basic" else "token"
            scheme = client.authorization().partition(" ")[0].lower()
            if scheme == expected_scheme and str(spec.endpoint) == client.url():
                return AccountRepo._legacy_principal(spec, store) or client.url()
        return None
