# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Microsoft Graph device-code authentication.

Ported from the slai-email skill, with three deliberate changes:

* **Tokens live in the OS keychain**, not ``~/.config/microsoft-graph/token.json``.
  That file is shared with Claude Code's skills; depending on it is what made
  the prototype unportable.
* **Failures raise**, rather than printing to stderr and calling ``sys.exit(1)``.
  A scheduled 7am briefing cannot have a library exit the process.
* **httpx over the OS trust store**, because this network's proxy re-signs some
  hosts with an internal CA that certifi does not carry.

.. warning::

   ``SCOPES`` below is exact and must not be "tidied". The app registration
   pre-authorizes precisely this set; requesting anything else -- including
   scopes the issued token demonstrably carries -- fails at the user's sign-in
   page with ``AADSTS65002`` and there is no remedy available to us.

   The issued token nonetheless carries ``Mail.ReadWrite``, ``Mail.Send``,
   ``Calendars.ReadWrite``, ``User.ReadBasic.All``, ``People.Read`` and more,
   inherited from the registration. Verified by decoding the ``scp`` claim, and
   by calling ``/me/manager`` and ``/users/{id}/manager`` successfully.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import httpx

from ..errors import AuthError
from ..events import emit
from ..net.tls import ssl_context
from .secrets import SecretStore

if TYPE_CHECKING:
    from ..connectors.base import AuthState

# The AMD-internal pre-authorized public client. Not a secret.
CLIENT_ID = "1fec8e78-bce4-4aaf-ab1b-5451cc387264"

# EXACT. See the module warning. Do not add scopes, even obviously-needed ones.
SCOPES = "Files.ReadWrite.All Sites.ReadWrite.All offline_access"

AUTHORITY = "https://login.microsoftonline.com"
DEFAULT_TENANT = "organizations"
PERSONAL_SCOPES = "User.Read Mail.Read Calendars.Read offline_access"

# Keychain entry names, not secrets -- the values behind them are.
CREDENTIAL_NAME = "graph.token"
DEVICE_CODE_NAME = "graph.devicecode"

# Where ``poll_once`` records its backed-off cadence, and the one field in the
# device-code blob that ``finish()`` must never read.
#
# The two pollers share one blob but not one clock. ``poll_once`` is
# per-request and stateless between calls, so it has nowhere but the store to
# keep a ``slow_down`` bump; ``finish()`` loops in one stack frame and keeps
# the bump in a local. Writing the bump to ``"interval"`` made it shared
# state: a wizard session that tripped ``slow_down`` ratcheted 5 -> 10 -> 15
# into the blob, and the next `cos auth graph --finish` inherited an interval
# it never chose, slept that long, and tripped its own deadline check early
# into "Timed out waiting for sign-in." That command is the *recovery* path
# for a misbehaving wizard, so the wizard must not be able to degrade it.
#
# A key inside the same blob rather than a second store entry: deleting the
# device code then disposes of the bump with it, in all three places that
# delete it, and a stale cadence can never outlive the flow it describes.
POLL_INTERVAL_KEY = "poll_interval"


def poll_interval(cached: Mapping[str, Any]) -> float:
    """The cadence a *per-request* poller should use for this flow.

    ``poll_once``'s backed-off value once it has written one, otherwise the
    interval the server handed back at ``start()``. Everything that paces the
    wizard -- the 409's ``retry_after`` and the re-shown ``/auth/graph/start``
    -- reads through here, because persisting the bump is useless if nothing
    reads it back out.
    """
    if (bumped := cached.get(POLL_INTERVAL_KEY)) is not None:
        return float(bumped)
    return float(cached.get("interval", 5))

# Refresh this far before actual expiry, so a long briefing never fails midway.
EXPIRY_SKEW_S = 300.0

# Serializes every read-modify-write of the stored token blob within this
# process. ``foci_token`` and ``_refresh`` both rewrite it, and AAD refresh
# tokens are single-use: interleaved, foci's save reverts ``access_token`` and
# ``expires_at`` to its own pre-refresh snapshot while the rotated refresh
# token is already burned, and sign-in dies with no error at the next call.
# Reachable on demand now that ``GET /auth/status`` runs the Teams row --
# ``connectors/teams.py`` -> ``skype_client`` -> ``foci_token`` -- on every
# press of a button the user can press repeatedly.
_TOKEN_LOCK = threading.RLock()


class _Outcome(StrEnum):
    """How one token-endpoint POST came back."""

    OK = "ok"
    PENDING = "pending"
    SLOW_DOWN = "slow_down"
    FATAL = "fatal"


@dataclass(frozen=True, slots=True)
class DeviceCode:
    """What the user must do to sign in."""

    user_code: str
    verification_url: str
    device_code: str
    interval: float
    expires_in: int
    message: str


@dataclass(frozen=True, slots=True)
class GraphIdentity:
    upn: str | None
    tenant_id: str | None
    scopes: tuple[str, ...]


def _decode_claims(access_token: str) -> dict[str, Any]:
    """Best-effort JWT payload decode. Never raises -- claims are informational."""
    try:
        payload = access_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return dict(json.loads(base64.urlsafe_b64decode(payload)))
    except Exception:
        return {}


class GraphAuth:
    """Device-code sign-in and token lifecycle, backed by the OS keychain."""

    def __init__(
        self,
        store: SecretStore | None = None,
        *,
        tenant: str = DEFAULT_TENANT,
        personal_client_id: str | None = None,
    ) -> None:
        self._store = store or SecretStore()
        self._tenant = "consumers" if personal_client_id else tenant
        self._personal_client_id = personal_client_id

    # -- state ------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        return self._store.get_json(CREDENTIAL_NAME) or {}

    def _save(self, token: dict[str, Any]) -> None:
        self._store.set_json(CREDENTIAL_NAME, token)

    def sign_out(self) -> None:
        self._store.delete(CREDENTIAL_NAME)
        self._store.delete(DEVICE_CODE_NAME)

    def is_authenticated(self) -> bool:
        """Whether a token exists that is valid or refreshable. No network call."""
        token = self._load()
        if not token:
            return False
        return bool(token.get("refresh_token")) or token.get("expires_at", 0) > time.time()

    def is_personal_account(self) -> bool:
        return bool(self._load().get("personal_client_id"))

    def identity(self) -> GraphIdentity | None:
        token = self._load()
        if not token:
            return None
        claims = _decode_claims(token.get("access_token", ""))
        return GraphIdentity(
            upn=claims.get("upn") or claims.get("preferred_username"),
            tenant_id=claims.get("tid"),
            scopes=tuple(sorted((claims.get("scp") or token.get("scope", "")).split())),
        )

    # -- sign-in ----------------------------------------------------------

    def start(self) -> DeviceCode:
        """Begin a device-code sign-in. The user completes it on their own device."""
        response = httpx.post(
            f"{AUTHORITY}/{self._tenant}/oauth2/v2.0/devicecode",
            data={
                "client_id": self._personal_client_id or CLIENT_ID,
                "scope": PERSONAL_SCOPES if self._personal_client_id else SCOPES,
            },
            verify=ssl_context(),
            timeout=30,
        )
        if response.status_code >= 400:
            raise AuthError("graph", f"Could not start sign-in: {response.text[:300]}")

        body = response.json()
        code = DeviceCode(
            user_code=body["user_code"],
            verification_url=body["verification_uri"],
            device_code=body["device_code"],
            interval=float(body.get("interval", 5)),
            expires_in=int(body.get("expires_in", 900)),
            message=body.get("message", ""),
        )
        # Cached so `cos auth graph --finish` needs no argument: a user pasting
        # a 100-character opaque string between two commands is the step that
        # fails in practice.
        self._store.set_json(
            DEVICE_CODE_NAME,
            {
                "device_code": code.device_code,
                "tenant": self._tenant,
                "personal_client_id": self._personal_client_id,
                "expires_at": time.time() + code.expires_in,
                "interval": code.interval,
                # The user-visible half, so a caller can re-show a live flow
                # instead of minting a second one over the top of it -- there
                # is one global blob and no flow id, so re-minting while the
                # first code is still displayed makes every poll poll the
                # wrong code. None of these three is bearer-equivalent; the
                # user is meant to read `user_code` off a screen and type it.
                "user_code": code.user_code,
                "verification_url": code.verification_url,
                "message": code.message,
            },
        )
        emit("auth.graph.started", expires_in=code.expires_in)
        return code

    def pending_code(self) -> dict[str, Any] | None:
        """An in-flight device code that has not expired."""
        cached = self._store.get_json(DEVICE_CODE_NAME)
        if not cached or cached.get("expires_at", 0) <= time.time():
            return None
        return dict(cached)

    def _poll(
        self, device_code: str, tenant: str, personal_client_id: str | None
    ) -> tuple[_Outcome, dict[str, Any], str]:
        """One token-endpoint POST, classified. Touches no stored state.

        The seam exists because ``authorization_pending`` used to be a local
        variable that never escaped: pending and fatal both left ``finish()``
        as ``AuthError``, separable only by matching the literal text of an
        error message. A per-request caller has to tell them apart to choose
        between HTTP 409 and 400, and choosing a status code by matching prose
        breaks silently the first time someone rewords it.

        Deliberately side-effect-free. ``finish()`` and ``poll_once()`` want
        *different* persistence -- a looping caller keeps the backed-off
        interval in its own stack frame and must not inherit a
        delete-on-fatal, while a per-request caller needs both -- so the only
        thing they share is the request itself. That keeps ``finish()``, and
        therefore ``cos auth graph --finish``, byte-for-byte unchanged in
        behaviour: it is the recovery path when the wizard is broken, and a
        recovery path must not be a code path this change touched.
        """
        response = httpx.post(
            f"{AUTHORITY}/{tenant}/oauth2/v2.0/token",
            data={
                "client_id": personal_client_id or CLIENT_ID,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
            },
            verify=ssl_context(),
            timeout=30,
        )
        if response.status_code < 400:
            return _Outcome.OK, dict(response.json()), ""

        error = ""
        try:
            body = response.json()
            error = body.get("error", "")
            description = body.get("error_description", "")
        except ValueError:
            description = response.text[:200]

        if error == "authorization_pending":
            return _Outcome.PENDING, {}, ""
        if error == "slow_down":
            return _Outcome.SLOW_DOWN, {}, ""
        return _Outcome.FATAL, {}, f"Sign-in failed: {error}: {description[:200]}"

    def poll_once(self) -> GraphIdentity | None:
        """One poll against the cached flow. ``None`` means "not finished yet".

        The stateful half of the split, because a per-request caller needs
        exactly the two things a looping one does not:

        * **The backed-off interval is persisted**, under ``POLL_INTERVAL_KEY``.
          ``pending_code()`` re-reads the cached interval on every request, so
          without writing the ``slow_down`` bump back the endpoint re-trips
          ``slow_down`` forever *by construction*. ``finish()`` never noticed
          because it keeps the bump in a local -- and for the same reason must
          never read this one back; see ``POLL_INTERVAL_KEY``.
        * **A fatal error deletes the cached code.** Otherwise
          ``pending_code()`` goes on reporting a live flow until clock expiry,
          and any status built on it says "waiting for the user" about a
          sign-in the user already refused. Harmless in the CLI, where the
          remedy is to re-run ``cos auth graph`` and ``start()`` overwrites the
          cache anyway -- which is why it is not fixed in ``finish()`` too.

        The ``is_authenticated()`` check before raising covers the flow being
        singleton and global: there is one ``graph.devicecode`` blob and no
        flow id, so a success in *any* poller deletes it and every other
        poller would otherwise report a failure for a sign-in that worked --
        ``cos auth graph --finish`` at a terminal while the wizard is open, or
        simply two React Query observers. The stated limitation is that
        without a flow id a valid token from an older, unrelated sign-in is
        indistinguishable from this flow's own, so this answers 200 in a case
        that is ambiguous in principle. That is preferable to a confidently
        wrong 404.
        """
        cached = self.pending_code()
        if cached is None:
            if self.is_authenticated():
                return self.identity()
            raise AuthError(
                "graph",
                "No sign-in in progress, or the code expired.",
                remedy="Run `cos auth graph` to start one.",
            )

        outcome, token, message = self._poll(
            cached["device_code"],
            cached.get("tenant", self._tenant),
            cached.get("personal_client_id"),
        )

        if outcome is _Outcome.OK:
            self._persist_token(token, cached.get("personal_client_id"))
            self._store.delete(DEVICE_CODE_NAME)
            identity = self.identity()
            emit("auth.graph.completed", upn=identity.upn if identity else None)
            return identity
        if outcome is _Outcome.SLOW_DOWN:
            # Under `POLL_INTERVAL_KEY`, never over `"interval"`: see that
            # constant for why `finish()` must not inherit this.
            cached[POLL_INTERVAL_KEY] = poll_interval(cached) + 5
            self._store.set_json(DEVICE_CODE_NAME, cached)
            return None
        if outcome is _Outcome.PENDING:
            return None

        self._store.delete(DEVICE_CODE_NAME)
        raise AuthError("graph", message)

    def finish(self, *, timeout: float | None = None) -> GraphIdentity:
        """Poll until the user completes sign-in.

        ``authorization_pending`` is the normal case while waiting; ``slow_down``
        means the same thing plus back off. Treating either as fatal aborts a
        sign-in that is still perfectly live.
        """
        cached = self.pending_code()
        if cached is None:
            raise AuthError(
                "graph",
                "No sign-in in progress, or the code expired.",
                remedy="Run `cos auth graph` to start one.",
            )

        device_code = cached["device_code"]
        tenant = cached.get("tenant", self._tenant)
        # `"interval"` as `start()` wrote it -- deliberately *not*
        # `poll_interval()`, which would hand this loop a cadence a wizard
        # session chose for itself. See `POLL_INTERVAL_KEY`.
        interval = float(cached.get("interval", 5))
        deadline = time.time() + (
            timeout if timeout is not None else max(30.0, cached["expires_at"] - time.time())
        )

        while True:
            # Only the HTTP block moved out, into `_poll`. The loop, the
            # in-memory `interval`, and the store behaviour below are
            # unchanged -- including *not* deleting the cached device code on
            # a fatal error, which `poll_once` does and this deliberately does
            # not. See `poll_once`'s docstring for why the two differ.
            outcome, token, message = self._poll(
                device_code, tenant, cached.get("personal_client_id")
            )
            if outcome is _Outcome.OK:
                self._persist_token(token, cached.get("personal_client_id"))
                self._store.delete(DEVICE_CODE_NAME)
                identity = self.identity()
                emit("auth.graph.completed", upn=identity.upn if identity else None)
                return identity  # type: ignore[return-value]

            if outcome is _Outcome.FATAL:
                raise AuthError("graph", message)
            if outcome is _Outcome.SLOW_DOWN:
                interval += 5

            if time.time() + interval >= deadline:
                raise AuthError(
                    "graph",
                    "Timed out waiting for sign-in.",
                    remedy="Run `cos auth graph --finish` once you have entered the code.",
                )
            time.sleep(interval)

    # -- tokens -----------------------------------------------------------

    def _persist_token(self, body: dict[str, Any], personal_client_id: str | None = None) -> None:
        access = body.get("access_token")
        if not access:
            raise AuthError("graph", "Token response contained no access_token.")
        claims = _decode_claims(access)
        with _TOKEN_LOCK:
            self._save(
                {
                    "access_token": access,
                    "refresh_token": body.get("refresh_token", ""),
                    "expires_at": time.time() + int(body.get("expires_in", 3600)),
                    "tenant": "consumers"
                    if personal_client_id
                    else claims.get("tid") or self._tenant,
                    "personal_client_id": personal_client_id,
                    "scope": body.get("scope", ""),
                }
            )

    def _refresh(self, token: dict[str, Any]) -> str:
        refresh_token = token.get("refresh_token")
        if not refresh_token:
            raise AuthError(
                "graph", "Session expired.", remedy="Run `cos auth graph` to sign in again."
            )

        tenant = token.get("tenant") or self._tenant
        personal_client_id = token.get("personal_client_id")
        try:
            response = httpx.post(
                f"{AUTHORITY}/{tenant}/oauth2/v2.0/token",
                data={
                    "client_id": personal_client_id or CLIENT_ID,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "scope": PERSONAL_SCOPES if personal_client_id else SCOPES,
                },
                verify=ssl_context(),
                timeout=30,
            )
        except httpx.HTTPError as exc:
            raise AuthError("graph", f"Could not reach the sign-in service: {exc}") from exc

        if response.status_code >= 400:
            raise AuthError(
                "graph",
                f"Refresh rejected: {response.text[:200]}",
                remedy="Run `cos auth graph` to sign in again.",
            )

        # Refresh tokens rotate. Persisting the new one is what keeps a
        # long-lived install from silently expiring.
        body = response.json()
        body.setdefault("refresh_token", refresh_token)
        self._persist_token(body, personal_client_id)
        emit("auth.graph.refreshed")
        return str(self._load()["access_token"])

    def foci_token(self, scope: str) -> str:
        """Swap the refresh token for an access token against another resource.

        This is the FOCI ("family of client IDs") behaviour that lets one
        sign-in cover Teams as well as mail: the same refresh token is
        redeemable for a token whose audience is ``api.spaces.skype.com``.

        Deliberately does **not** store the returned access token. It has a
        different audience from the Graph one, and writing it to the same slot
        would leave every Graph call presenting a token meant for Skype -- an
        authentication failure that reads like a permissions problem. Only the
        rotated *refresh* token is persisted, because dropping that is how a
        long-lived install silently expires.
        """
        token = self._load()
        if token.get("personal_client_id"):
            raise AuthError("teams", "Teams requires a work or school Microsoft account.")
        refresh_token = token.get("refresh_token")
        if not refresh_token:
            raise AuthError(
                "graph", "No refresh token.", remedy="Run `cos auth graph` to sign in again."
            )

        tenant = token.get("tenant") or self._tenant
        try:
            response = httpx.post(
                f"{AUTHORITY}/{tenant}/oauth2/v2.0/token",
                data={
                    "client_id": CLIENT_ID,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "scope": scope,
                },
                verify=ssl_context(),
                timeout=30,
            )
        except httpx.HTTPError as exc:
            raise AuthError("graph", f"Could not reach the sign-in service: {exc}") from exc

        if response.status_code >= 400:
            raise AuthError(
                "graph",
                f"Token swap for {scope!r} rejected: {response.text[:200]}",
                remedy="The tenant may not permit this resource.",
            )

        body = response.json()
        rotated = body.get("refresh_token")
        if rotated and rotated != refresh_token:
            # Re-read under the lock and merge only `refresh_token`. Saving
            # the `token` dict loaded at the top of this method would write
            # back its whole stale snapshot -- reverting `access_token` and
            # `expires_at` over a `_refresh` that landed in between, in the
            # same process. AAD refresh tokens are single-use, so the rotated
            # one is already spent and the reverted one may be too: sign-in
            # then dies with no error at the next call. `GET /auth/status`
            # reaches this on every press via the Teams row.
            with _TOKEN_LOCK:
                current = self._load()
                # A concurrent refresh that already rotated past us owns the
                # newer value; ours is stale and must not overwrite it.
                if current.get("refresh_token") in (refresh_token, "", None):
                    current["refresh_token"] = rotated
                    self._save(current)
                    emit("auth.graph.refresh_token_rotated", via="foci")
        return str(body["access_token"])

    def session_health(self, probe: Callable[[], object] | None = None) -> AuthState:
        """Whether this Microsoft session still works, as cheaply as is honest.

        Exists because the two obvious answers are both wrong.
        ``is_authenticated()`` is a *presence* check -- ``:165``'s ``or``
        short-circuits the expiry test, so a **revoked** refresh token reads
        true forever, which is exactly the case a session-expiry prompt is
        for. And ``GET /auth/status`` answers the question for all six
        connectors over the network, serially, at up to ~127s, while its Teams
        row rotates this very refresh token on every call.

        So: one lightweight Graph call, and only when there is something to
        check. A purely-local check was the tempting third option and it is
        the one that cannot work: ``access_token()`` returns the cached token
        with zero network while ``expires_at - EXPIRY_SKEW_S > now``, and
        ``_persist_token`` sets ``expires_at`` an hour out -- so revocation
        stays invisible to it for up to 55 minutes. The caller is expected to
        cache this; the round-trip budget belongs there, not here.

        ``probe`` is injectable so the branch mapping below can be tested
        without a network or a credential store. It defaults to ``/me``
        through the ordinary client, deliberately reusing the connectors' own
        path rather than reimplementing a request.

        **Never raises.** The caller is an endpoint the UI polls, and a route
        the UI polls must not have a 500 path. Anything unrecognised is
        reported as ``UNREACHABLE`` -- the state that asserts the least.
        """
        # Imported here rather than at module scope, and so is `GraphClient`
        # below: `connectors/__init__` registers every connector on import,
        # one of which reaches `integrations.graph.client`, which imports
        # *this* module -- so a top-level `from ..connectors.base import
        # AuthState` is a cycle that fails only when this module is imported
        # first.
        from ..connectors.base import AuthState

        # First, and offline: an empty blob is the one state a live call
        # cannot report distinguishably, because `access_token()` raises the
        # same AuthError type for "never signed in" as for "refresh is dead".
        if self.identity() is None:
            return AuthState.NEEDS_SIGN_IN

        if probe is None:
            # Imported here, not at module scope: `GraphClient` imports this
            # module for `GraphAuth`, so a top-level import is a cycle.
            from ..integrations.graph.client import GraphClient

            probe = GraphClient(self).me

        try:
            probe()
        except AuthError as exc:
            # The only discriminator that holds. `remedy == ""` was the
            # obvious one and it is refuted: `errors.py` defaults `remedy` to
            # "" and `_persist_token`'s "no access_token" raise omits the
            # kwarg while being reachable from here -- so a captive-portal
            # interstitial would classify as transport and the prompt would
            # never open, which is this feature's own bug inverted. Of the 14
            # `raise AuthError` sites in this module exactly two chain a
            # cause (`:430`, `:480`), and both chain an `httpx.HTTPError`, so
            # this partitions transport from auth exactly -- and stays correct
            # for any future site that forgets a remedy.
            if isinstance(exc.__cause__, httpx.HTTPError):
                return AuthState.UNREACHABLE
            return AuthState.EXPIRED
        except Exception:
            # Everything else: `UpstreamError` and `RateLimited` from the
            # client, and `JSONDecodeError` from `_persist_token`'s unguarded
            # `response.json()` on a 2xx that is really an HTML interstitial.
            # None of them is evidence that the credential is dead, and
            # treating them as such is what makes a flaky network look like a
            # revoked session.
            return AuthState.UNREACHABLE
        return AuthState.OK

    def access_token(self) -> str:
        """A usable token, refreshing if needed. Raises AuthError if impossible."""
        token = self._load()
        if not token:
            raise AuthError(
                "graph", "Not signed in.", remedy="Run `cos auth graph` to sign in."
            )
        if token.get("expires_at", 0) - EXPIRY_SKEW_S > time.time():
            return str(token["access_token"])
        return self._refresh(token)
