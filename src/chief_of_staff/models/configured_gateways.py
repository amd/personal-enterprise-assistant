# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Bind each verified gateway account to a distinct Lemonade cloud provider."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from typing import Literal

import httpx

from .. import config
from ..auth.secrets import SecretStore
from ..config import Settings
from ..deployment import ConnectionSpec, DeploymentProfile, ProfileError, load_deployment
from ..storage.connection_accounts import AccountRepo, ConnectionAccount, binding_for
from ..storage.db import get_connection, guard
from .provider import ProviderOutcome, ResolvedKey, _install, clear_cloud_key, resolve_key

# Pin the exact originally shipped registration for users' saved model assignments.
_reconcile_lock = threading.RLock()


def provider_name(account: ConnectionAccount, route: str | None = None) -> str:
    binding = account.binding
    route_endpoint = ""
    try:
        fields = json.loads(binding)
        if isinstance(fields, list) and len(fields) > 4:
            # Named routes extend the credential binding without renaming the
            # existing primary provider after the user verifies the account.
            binding = json.dumps(fields[:4])
            if route and isinstance(fields[4], dict):
                route_endpoint = str(fields[4].get(route, ""))
    except (ValueError, TypeError):
        pass
    if route:
        binding = json.dumps([binding, route, route_endpoint])
    suffix = hashlib.sha256(binding.encode()).hexdigest()[:20]
    return f"cos-{account.id}-{suffix}"


def account_route_endpoints(
    spec: ConnectionSpec, account: ConnectionAccount,
) -> dict[str, str]:
    """Declared endpoints for this account's provider registrations."""
    endpoints = {provider_name(account): spec.endpoint} if spec.endpoint else {}
    endpoints.update(
        (provider_name(account, name), route.endpoint) for name, route in spec.routes.items()
    )
    return endpoints


def primary_compatible(spec: ConnectionSpec) -> bool:
    return bool(
        spec.auth_method == "api-key"
        and spec.endpoint
        and hashlib.sha256(spec.endpoint.encode()).hexdigest() == config.LEGACY_GATEWAY_URL_SHA256
    )


def verified_accounts(
    conn: sqlite3.Connection,
    deployment: DeploymentProfile | None = None,
) -> list[tuple[ConnectionSpec, ConnectionAccount]]:
    try:
        profile = deployment or load_deployment()
        gateways = [s for s in profile.connections if s.type == "gateway"]
    except ProfileError:
        return []
    if not gateways:
        return []
    with guard(conn):
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='connection_accounts'"
        ).fetchone():
            return []
        repo = AccountRepo(conn)
        repo.migrate_legacy(profile.model_copy(update={"connections": gateways}))
        return [
            (spec, account)
            for spec in gateways
            for account in repo.accounts_for(spec.id)
            if account.usable(spec)
        ]


def routes(
    accounts: Iterable[tuple[ConnectionSpec, ConnectionAccount]],
    legacy_owner: str | None,
) -> Iterable[tuple[str, str, ConnectionSpec, ConnectionAccount]]:
    for spec, account in accounts:
        if not account.usable(spec) or spec.type != "gateway" or not spec.endpoint:
            continue
        endpoints = account_route_endpoints(spec, account)
        # The original provider aliases are attached only to the migrated or
        # first verified account for the stable default connection. A sibling
        # under a different connection must never acquire those names.
        if spec.id == "gateway" and primary_compatible(spec) and account.id == legacy_owner:
            yield "amdoai", endpoints.pop(provider_name(account)), spec, account
            yield "amdonprem", spec.endpoint.rsplit("/", 1)[0] + "/OnPrem", spec, account
        for name, endpoint in endpoints.items():
            yield name, endpoint, spec, account


def legacy_owner(
    db: sqlite3.Connection,
    accounts: list[tuple[ConnectionSpec, ConnectionAccount]],
) -> str | None:
    # Keep the original alias owner even after disconnect. Existing assignments
    # must never begin spending a sibling account's credential unexpectedly.
    with guard(db):
        for spec, account in sorted(accounts, key=lambda row: not row[1].legacy):
            if spec.id == "gateway" and primary_compatible(spec):
                db.execute(
                    "INSERT OR IGNORE INTO gateway_legacy_owner(slot,account_id) VALUES(1,?)",
                    (account.id,),
                )
                break
        row = db.execute("SELECT account_id FROM gateway_legacy_owner WHERE slot=1").fetchone()
    return str(row[0]) if row else None


def provider_locations(
    conn: sqlite3.Connection,
) -> dict[str, Literal["cloud", "onprem"]]:
    """Display locations attached to verified provider identities."""
    accounts = verified_accounts(conn)
    return route_locations(routes(accounts, legacy_owner(conn, accounts)))


def is_onprem(conn: sqlite3.Connection, provider: str) -> bool:
    """Whether a provider's declared location is on-prem, from stored accounts only.

    Usage is recorded inside a run's transaction, where ``provider_locations``
    cannot adopt a legacy account or read the vault. Unknown routes are not on-prem.
    """
    if provider == "amdonprem":
        return True
    try:
        gateways = [s for s in load_deployment().connections if s.type == "gateway"]
        with guard(conn):
            repo = AccountRepo(conn)
            accounts = [(spec, a) for spec in gateways for a in repo.accounts_for(spec.id)]
    except (ProfileError, sqlite3.Error):
        return False
    return route_locations(routes(accounts, None)).get(provider) == "onprem"


def route_locations(
    configured: Iterable[tuple[str, str, ConnectionSpec, ConnectionAccount]],
) -> dict[str, Literal["cloud", "onprem"]]:
    locations: dict[str, Literal["cloud", "onprem"]] = {}
    for name, _endpoint, spec, account in configured:
        location = spec.location
        if name == "amdonprem":
            location = "onprem"
        else:
            for route_id, route in spec.routes.items():
                if provider_name(account, route_id) == name:
                    location = route.location
                    break
        locations[name] = location
    return locations


def recovery_target(
    db: sqlite3.Connection, required: frozenset[str],
) -> tuple[frozenset[str], str | None]:
    """Find a repairable account for an assigned route using its original binding.

    Scoped credentials can also satisfy legacy aliases. Return those aliases so
    the global vault check does not report a missing key for a working route.
    """
    covered: set[str] = set()
    target = None
    if not required:
        return frozenset(), None
    try:
        profile = load_deployment()
        repo = AccountRepo(db)
        with guard(db):
            for spec in profile.connections:
                if spec.type != "gateway":
                    continue
                accounts = [a for a in repo.accounts_for(spec.id) if a.kind == "gateway"]
                binding = binding_for(spec)
                for account in accounts:
                    if (
                        not required.intersection(account_route_endpoints(spec, account))
                        or account.binding != binding
                    ):
                        continue
                    if not account.usable(spec) or not account.store().get("gateway.key"):
                        target = target or spec.id

                aliases = required.intersection({"amdoai", "amdonprem"})
                if not aliases or spec.id != "gateway" or not primary_compatible(spec):
                    continue
                row = db.execute(
                    "SELECT account_id FROM gateway_legacy_owner WHERE slot=1"
                ).fetchone()
                owner = next((a for a in accounts if row and a.id == row[0]), None)
                if owner and owner.usable(spec) and owner.store().get("gateway.key"):
                    covered.update(aliases)
                elif (not row or (owner and owner.binding == binding_for(spec))) and any(
                    not resolve_key(alias, SecretStore()).usable for alias in aliases
                ):
                    target = target or spec.id
    except (ProfileError, sqlite3.Error, OSError, RuntimeError):
        # An unreadable profile, DB or credential store cannot identify a safe target.
        return frozenset(), None
    return frozenset(covered), target


def reconcile(
    lemonade_url: str,
    settings: Settings,
    lemonade_key: str | None,
    timeout: float,
    *,
    only: Sequence[str] | None = None,
) -> list[ProviderOutcome]:
    """Reassert verified cloud routes, optionally only the named routes.

    A targeted repair never clears a route that is no longer configured.  If
    the account that owned an old alias has gone away, it is safer to leave
    that runtime state alone than to select another account or remove state
    that this request cannot identify as ours.
    """
    wanted = None if only is None else frozenset(only)
    with _reconcile_lock:
        return _reconcile(lemonade_url, settings, lemonade_key, timeout, wanted)


def _reconcile(
    lemonade_url: str,
    settings: Settings,
    lemonade_key: str | None,
    timeout: float,
    only: frozenset[str] | None = None,
) -> list[ProviderOutcome]:
    if not settings.db_path.is_file():
        return []
    db = get_connection(settings.db_path)
    with guard(db):
        available = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gateway_runtime_routes' AND type='table'"
        ).fetchone()
    if not available:
        return []
    accounts = verified_accounts(db)
    owner = legacy_owner(db, accounts)
    configured = [
        route for route in routes(accounts, owner) if only is None or route[0] in only
    ]
    names = {route[0] for route in configured}
    if only is None:
        with guard(db):
            previous = [row[0] for row in db.execute("SELECT provider FROM gateway_runtime_routes")]
        for name in previous:
            if name not in names:
                cleared = clear_cloud_key(
                    lemonade_url, name, lemonade_key=lemonade_key, timeout=timeout
                )
                if cleared.cleared or not cleared.detail:
                    with guard(db):
                        db.execute("DELETE FROM gateway_runtime_routes WHERE provider=?", (name,))
    outcomes = []
    for name, endpoint, spec, account in configured:
        key = account.store().get("gateway.key")
        if not key:
            continue
        with guard(db):
            db.execute("INSERT OR IGNORE INTO gateway_runtime_routes(provider) VALUES (?)", (name,))
        resolved = ResolvedKey(name, "", key, "stored")
        try:
            bearer = spec.auth_method == "bearer-key"
            registration = _install(
                lemonade_url,
                provider=name,
                base_url=endpoint,
                verified_account=(
                    (spec, account) if name in account_route_endpoints(spec, account) else None
                ),
                auth_header="Authorization" if bearer else "Ocp-Apim-Subscription-Key",
                auth_prefix="Bearer " if bearer else "",
                wire_format="openai",
                api_key=key,
                lemonade_key=lemonade_key,
                timeout=timeout,
            )
            outcomes.append(ProviderOutcome(name, resolved, registration=registration))
        except (OSError, ValueError, RuntimeError, httpx.HTTPError) as exc:
            outcomes.append(
                ProviderOutcome(
                    name,
                    resolved,
                    error="Gateway registration failed",
                    error_type=type(exc).__name__,
                )
            )
    return outcomes


def refresh_running(settings: Settings) -> None:
    """Apply a local account change immediately when the managed sidecar is available."""
    from ..sidecar import build_supervisor
    from .profile_routing import refresh_from_disk

    refresh_from_disk(settings)

    try:
        active = build_supervisor(settings).find_existing()
        if active and active.base_url:
            reconcile(active.base_url, settings, SecretStore().get("lemonade.api_key"), 5.0)
    except (OSError, ValueError, RuntimeError, httpx.HTTPError):
        # Reconcile again when the sidecar next starts. Verification/DB state
        # remains authoritative even after the local model runtime exits.
        return
