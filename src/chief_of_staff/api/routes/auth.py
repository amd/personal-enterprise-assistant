# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Signing in to each source, without a terminal.

Until this existed the only way to connect an account was to type a command,
so someone holding only the desktop app could connect nothing at all. These
routes are the missing half: one read that says which accounts are connected,
and one write per *credential* to connect them.

**Keyed on credentials, not on sources.** ``outlook_mail``,
``outlook_calendar`` and ``teams`` all sign in with ``graph.token``, so a flow
keyed on sources would ask for Microsoft three times and offer Teams a sign-in
it does not have. ``GET /auth/status`` still answers one row per source --
that is what the user's mental model is -- and each row names the credential
behind it, so the fan-out lives here rather than in a hardcoded map in the UI.

**No ``DELETE``.** ``allow_methods`` is enumerated and pinned by a test, and
widening it is prohibited, so a disconnect route would answer ``400 Disallowed
CORS method`` from the webview -- exactly the failure issue #11 fixed for
``PUT``. Nothing requires one; none is built.

**Every error body is the same shape**, ``{"reason", "message", "remedy"}``
under FastAPI's own ``detail`` wrapper, following ``routes/voice.py``. The
frontend's ``ApiError`` already parses ``reason``/``message`` from exactly
there; the obvious-looking alternative of raising
``HTTPException(400, {"detail": ..., "remedy": ...})`` double-nests and makes
the UI render "Bad Request" instead of the backend's message.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from ...auth.connect import (
    VerifyResult,
    forget_gateway_key,
    store_gateway_key,
    store_github,
    store_jira,
)
from ...auth.gmail_auth import GmailAuth
from ...auth.graph_auth import GraphAuth, poll_interval
from ...auth.secrets import SecretStore
from ...config import Provider
from ...connectors import build_all, safe_auth
from ...connectors.base import AuthState, AuthStatus
from ...errors import AuthError, CosError
from ...models.configured_gateways import recovery_target
from ...models.provider import (
    key_label,
    key_name,
    key_names,
    migrate_key_names,
    onboarding_providers,
    resolve_key,
)
from ...sidecar import build_supervisor
from ..deps import Config, Db, Graph
from ..schemas import (
    ConnectorAuth,
    CredentialStored,
    GatewayCredential,
    GatewayForget,
    GatewayHealth,
    GitHubCredential,
    GmailConnected,
    GmailCredential,
    GraphFinish,
    GraphHealth,
    GraphStart,
    GraphStartRequest,
    JiraCredential,
)

router = APIRouter(prefix="/auth", tags=["auth"])

# `safe_auth` builds this when a connector's `check_auth` throws, and four
# connectors build the same shape themselves. The message is upstream text,
# which is a leak path on a *read* endpoint: a connector whose failure quotes
# the credential puts it in the body. Only the type survives.
_TYPE_PREFIX = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]*): ")

# How long one sweep's answer is reused. `check_auth` makes a live network
# call for five of six connectors and `build_all()` is a list, so the loop is
# serial: GitHub alone is 4 attempts x 30s plus 1+2+4s of backoff = 127s worst
# case, before Graph, Jira and Teams add their own. A sync handler in
# anyio.to_thread is **not** cancelled when the client disconnects, so without
# this a dropped Wi-Fi and a few React Query refetches leave several
# abandoned sweeps pinning the default 40-thread pool for minutes -- and since
# every auth-relevant handler in this app is sync `def`, that stalls the whole
# API rather than just this route.
_STATUS_TTL_S = 30.0

# Guards the lazy creation of a per-app cache below. The cache itself hangs
# off `app.state` rather than a module global so that two apps in one process
# -- which is every test file -- cannot serve each other's rows.
_CACHE_INIT_LOCK = threading.Lock()


class _StatusCache:
    """One in-flight sweep at a time, and its answer for a short while after.

    Single-flight *and* TTL, because they solve different halves: the TTL stops
    a refetch loop from starting a new sweep every few seconds, and holding the
    lock across the sweep stops N concurrent callers from starting N of them.
    This wraps the existing implementation rather than replacing it -- the rows
    are still `safe_auth(c) for c in build_all()`, which is the CLI's own call.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at = 0.0
        self._rows: list[dict[str, Any]] = []

    def rows(self) -> list[dict[str, Any]]:
        with self._lock:
            now = time.monotonic()
            if self._rows and now - self._at < _STATUS_TTL_S:
                return self._rows
            self._rows = [_row(connector) for connector in build_all()]
            self._at = now
            return self._rows

    def invalidate(self) -> None:
        """Drop the cached answer, because something just changed it.

        Without this, a credential saved successfully is followed by up to
        30 seconds of the status endpoint still reporting the connector as
        unconnected -- so the screen the user just finished goes on saying
        they have not finished it. The TTL exists to stop a refetch loop from
        starting a sweep every few seconds, not to make a known-stale answer
        outlive the event that invalidated it.

        **Deliberately does not take the lock.** `rows()` holds it for the
        whole sweep, which is up to two minutes in the worst case, so a
        credential POST that waited for it would block for exactly as long as
        the slowest thing on the machine -- turning a cache into a stall. One
        float assignment is atomic under the GIL, and losing the race with a
        sweep that finishes immediately after costs one stale answer, which is
        the behaviour without this method at all.
        """
        self._at = 0.0


def _cache(request: Request) -> _StatusCache:
    with _CACHE_INIT_LOCK:
        cache = getattr(request.app.state, "auth_status_cache", None)
        if cache is None:
            cache = _StatusCache()
            request.app.state.auth_status_cache = cache
        return cache


# The health route's own budget, and it is four times the status sweep's
# because the two numbers mean different things. `_STATUS_TTL_S` throttles a
# refetch loop against a route nobody polls; this one is the *upstream call
# budget* for a route the desktop app polls every 60s forever. At 30s a single
# user would put 2,880 requests a day on AAD.
_HEALTH_TTL_S = 120.0


class _HealthCache:
    """One Graph probe at a time, and its answer for a couple of minutes.

    Same shape as ``_StatusCache`` deliberately -- lock held across the call,
    answer kept for a TTL, `invalidate()` for the event that changes it, and
    hung off ``app.state`` so two apps in one process cannot serve each
    other's answer. Two differences, both load-bearing:

    **The TTL is the real rate limit.** The poll cadence is a display
    decision; this is what actually reaches Microsoft.

    **``EXPIRED`` is sticky.** A failed refresh does not move ``expires_at``,
    so without this every poll re-POSTs the same dead refresh token -- around
    1,440 rejected authentications per user per day, into a tenant that very
    plausibly has smart lockout turned on. A dead session does not come back
    to life on its own; the thing that revives it is a sign-in, and that
    invalidates this cache explicitly.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at = 0.0
        self._state: AuthState | None = None
        # Bumped by every `invalidate()`. A probe records this before it
        # starts and stores its answer only if it still matches -- see
        # `state()`.
        self._epoch = 0

    def state(self, probe: Callable[[], AuthState]) -> AuthState:
        with self._lock:
            now = time.monotonic()
            if self._state is not None:
                if self._state is AuthState.EXPIRED:
                    return self._state
                if now - self._at < _HEALTH_TTL_S:
                    return self._state

            # Read before the call, compared after. A sign-in that completes
            # *while this probe is in flight* has already made the answer
            # obsolete, and the probe cannot know that -- it asked about the
            # old credential. Storing it anyway would pin the user who just
            # signed in at a sticky `EXPIRED` that is never re-probed, which
            # is the exact failure `invalidate()` exists to prevent.
            started = self._epoch
            found = probe()
            if self._epoch == started:
                self._state = found
                self._at = now
            # Returned either way. This caller's request began before the
            # sign-in did, so the answer was true when it was asked, and not
            # storing it means it cannot outlive the request: the next poll
            # finds an empty cache and re-probes.
            return found

    def invalidate(self) -> None:
        """Drop the answer, because a sign-in just changed it.

        Unlike ``_StatusCache.invalidate`` this must clear ``_state`` and not
        merely the timestamp, because ``EXPIRED`` ignores the timestamp. A
        user who has just finished signing in is the one case where the sticky
        answer is wrong, and leaving it in place would reopen the wizard they
        just completed.

        **Deliberately does not take the lock**, for the reason
        ``_StatusCache.invalidate`` gives: ``state()`` holds it across the
        probe, and a Graph call behind the client's retry stack can run for
        minutes, so a ``POST /auth/graph/finish`` that waited for it would
        block for exactly as long as the slowest thing on the machine.

        Clearing ``_state`` alone would not be enough without the lock, and
        that is what ``_epoch`` is for: an in-flight probe would otherwise
        write its stale answer over this one the moment it returned. Bumping
        the counter makes that write be discarded instead. The increment is a
        read-modify-write and therefore not atomic, but it does not need to
        be -- ``state()`` only asks whether the value *changed*, and two
        invalidations racing to the same number still differ from whatever a
        running probe recorded.
        """
        self._epoch += 1
        self._state = None
        self._at = 0.0


def _health_cache(request: Request) -> _HealthCache:
    with _CACHE_INIT_LOCK:
        cache = getattr(request.app.state, "graph_health_cache", None)
        if cache is None:
            cache = _HealthCache()
            request.app.state.graph_health_cache = cache
        return cache


# Same budget as `_HEALTH_TTL_S`, for the same reason: this is polled every
# 60s by the desktop app for as long as it runs, and the number here is the
# real rate limit on the probe below, not the poll cadence.
_GATEWAY_HEALTH_TTL_S = 120.0


class _GatewayHealthCache:
    """One reachability probe at a time, and its answer for a couple of minutes.

    Same shape as ``_HealthCache`` -- lock across the probe, TTL after,
    ``invalidate()`` for the POST that changes the answer. What it probes is
    deliberately cheap: ``find_existing()`` is a short-timeout GET against
    Lemonade's own health endpoint, never ``register_cloud_provider`` or
    ``available_models``, both of which are full round trips to the gateway
    itself and would turn a 60s poll into a standing load on APIM. That is
    also why ``models`` is always 0 here (see ``GatewayHealth``'s docstring) --
    reporting a real count needs exactly the call this route exists to avoid.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at = 0.0
        self._result: dict[str, Any] | None = None
        self._required: frozenset[str] = frozenset()

    def result(
        self, required: frozenset[str], probe: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if (
                self._result is not None and self._required == required
                and now - self._at < _GATEWAY_HEALTH_TTL_S
            ):
                return self._result
            self._result = probe()
            self._required = required
            self._at = now
            return self._result

    def invalidate(self) -> None:
        self._at = 0.0
        self._result = None


def _gateway_health_cache(request: Request) -> _GatewayHealthCache:
    with _CACHE_INIT_LOCK:
        cache = getattr(request.app.state, "gateway_health_cache", None)
        if cache is None:
            cache = _GatewayHealthCache()
            request.app.state.gateway_health_cache = cache
        return cache


def invalidate_connection_health(request: Request, kind: str) -> None:
    """Both sign-in APIs can replace the credential behind the startup check."""
    _cache(request).invalidate()
    if kind == "microsoft":
        _health_cache(request).invalidate()
    elif kind == "gateway":
        _gateway_health_cache(request).invalidate()


def _provider_row(provider: str, store: SecretStore) -> dict[str, Any]:
    """One provider's row, in strict ``env`` > ``stored`` > ``none`` precedence.

    **Resolution is delegated, never re-implemented.** ``resolve_key`` is the
    one function that decides which key a provider uses, and this route used
    to answer the same question with its own copy of env-then-vault. That copy
    was right about precedence and wrong about where a stored key lives, which
    is how the screen came to report a provider as unconfigured while the key
    it shares with its sibling sat in the vault. A screen that disagrees with
    the registration path about which key is in play is worse than no screen.

    ``env`` checks *our own* process environment, not Lemonade's -- lemond
    inherits whatever we spawned it with, so a house key set there (hard
    constraint, see ``models/provider.py``) is a real key and must win here
    even though it never touches our vault.
    """
    # The registry name, for every provider including the default. It used to
    # special-case `amdoai` to "LLM gateway", which was wrong twice: the
    # screen's own heading already says "LLM gateway", so the first block
    # repeated it verbatim while the second said `amdonprem` -- two blocks
    # labelled in two different vocabularies -- and the literal was a hardcoded
    # provider name in a module that otherwise derives the whole list from
    # config, so renaming the default in `ModelSettings` would have left this
    # silently mislabelling it. The registry name is also what Lemonade calls
    # it, so it is the name a user needs when the screen is not the surface
    # they end up using.
    resolved = resolve_key(provider, store)
    row: dict[str, Any] = {
        "provider": provider,
        "label": provider,
        "env_var": resolved.env_var,
        "key_name": key_name(provider),
        "source": resolved.source,
    }
    if resolved.source == "stored":
        row["length"] = len(resolved.key)
        row["sha256_12"] = hashlib.sha256(resolved.key.encode()).hexdigest()[:12]
    return row


def _gateway_health(settings: Any, required: frozenset[str]) -> dict[str, Any]:
    """The reachability probe ``_GatewayHealthCache`` wraps.

    One row per ``onboarding_providers(settings)``, each built by
    ``_provider_row`` with no network call at all, plus the same rows grouped
    under the key each provider uses -- the unit the onboarding screen draws a
    paste box for. Both views come from one pass so they cannot disagree about
    a provider's state.

    Only providers serving an assigned cloud job can trigger ``needs_key``.
    The full provider and key lists remain available to configure an optional
    gateway on a local-only installation. Otherwise ``state`` reports whether
    Lemonade is reachable.

    The migration runs here because this route is polled from the moment the
    app opens, and a key still stored under its old per-provider name is
    invisible to ``resolve_key`` -- the screen would report a configured
    install as needing a key.
    """
    store = SecretStore()
    migrate_key_names(store, settings)
    providers = [_provider_row(p, store) for p in onboarding_providers(settings)]

    keys: list[dict[str, Any]] = []
    for name in key_names(settings):
        rows = [row for row in providers if row["key_name"] == name]
        stored = store.get(f"cloud.{name}.key") or ""
        keys.append(
            {
                "name": name,
                "label": key_label(name),
                "source": "stored" if stored else "none",
                "length": len(stored),
                "sha256_12": (
                    hashlib.sha256(stored.encode()).hexdigest()[:12] if stored else ""
                ),
                "providers": rows,
            }
        )

    if any(row["provider"] in required and row["source"] == "none" for row in providers):
        return {"state": "needs_key", "providers": providers, "keys": keys}

    existing = build_supervisor(settings).find_existing()
    if existing is None or not existing.base_url:
        return {"state": "unreachable", "providers": providers, "keys": keys}
    return {"state": "ok", "providers": providers, "keys": keys}


#: States whose ``detail`` may have been built from an upstream message.
#: ``UNKNOWN`` is the state produced by catching an exception -- by
#: ``registry.safe_auth`` and by four connectors' own ``except`` arms -- so its
#: detail is whatever the failure happened to say. ``EXPIRED`` joined it when
#: the Jira client started classifying a transport 401 as ``AuthError``
#: (issue #37): before that, a Jira 401 landed in ``UNKNOWN`` and the scrub
#: covered it by accident. Narrowing the scrub to one state was only ever safe
#: because of where that failure happened to land, which is not a property to
#: depend on twice.
_SCRUBBED_STATES = frozenset({AuthState.UNKNOWN, AuthState.EXPIRED})


def _detail(status_row: AuthStatus) -> str:
    """A row's detail, with upstream exception text removed.

    What gets scrubbed is not ours to forward: the Jira client's own failure
    message can *be* the credential. Every other state's detail was written by
    us and is safe.

    The terminal still shows the full message: ``cos auth status`` calls
    ``safe_auth`` directly and does not come through here.
    """
    if status_row.state not in _SCRUBBED_STATES:
        return status_row.detail
    match = _TYPE_PREFIX.match(status_row.detail)
    kind = f" ({match.group(1)})" if match else ""
    if status_row.state is AuthState.EXPIRED:
        return f"That credential was refused{kind}. Run `cos auth status` for the full message."
    return f"The check call failed{kind}. Run `cos auth status` for the full message."


def _row(connector: Any) -> dict[str, Any]:
    found = safe_auth(connector)
    detail = _detail(found)
    return {
        "source": found.source,
        "state": found.state,
        # Empty is reported as null: a response model describes what the
        # server always sends, and "" and "no account" are not the same claim.
        "account": found.account or None,
        "detail": detail or None,
        "remedy": found.remedy or None,
        "credential": getattr(connector, "credential", "none"),
    }


def _refused(exc: AuthError) -> HTTPException:
    """``AuthError`` as the one error shape every ``/auth`` route uses.

    ``str(exc)`` is the message *alone* -- ``source`` and ``remedy`` are
    separate attributes -- so the remedy is read explicitly rather than hoped
    to be in the text.
    """
    return HTTPException(
        status.HTTP_400_BAD_REQUEST,
        {"reason": "rejected", "message": str(exc), "remedy": exc.remedy or None},
    )


#: Longest prose this route will put in front of a user. A sentence we wrote
#: is well under it; anything near it did not come from us.
_PROSE_CHARS = 300


def _safe_prose(text: str) -> str:
    """A message fit to render in the wizard, beside a credential field.

    Second lock, not the first. ``auth/connect.py`` already builds every
    ``detail`` and ``remedy`` from fixed sentences and never from an upstream
    message -- but ``_detail`` above had the same "written by us, therefore
    safe" argument and it was true only by accident of which state a Jira 401
    landed in. This route had no scrub at all, so a single future branch that
    forwarded a server's prose would reach the screen with nothing in the way.

    The residual risk is not XSS -- both render sites are React-escaped JSX
    text -- it is **phishing**: remote prose in trusted chrome next to the box
    the user is pasting a credential into. So control characters go (no
    newline-injected second "line" of UI) and the length is capped (no wall of
    text that pushes our own framing off the screen).
    """
    collapsed = " ".join(text.split())
    return collapsed[:_PROSE_CHARS]


def _saved(result: VerifyResult, *, url: str = "") -> dict[str, Any]:
    """A ``VerifyResult`` as a response body, or a 400 if it was refused.

    The whole handler-side logic of both credential routes, because
    ``auth/connect.py`` owns the semantics: resolve the input, call one domain
    function, map its verdict to a status code. The same function backs
    ``cos auth github`` and ``cos auth jira``, so the two surfaces cannot
    drift into disagreeing about what "stored" means.
    """
    if not result.stored:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            {
                "reason": "rejected",
                "message": _safe_prose(result.detail),
                "remedy": _safe_prose(result.remedy) or None,
            },
        )
    return {
        "credential": result.credential,
        "stored": True,
        "length": result.length,
        "sha256_12": result.sha256_12,
        "account": result.account or None,
        "url": url or None,
        "detail": _safe_prose(result.detail) or None,
    }


@router.get("/status", response_model=list[ConnectorAuth])
def auth_status(request: Request) -> list[dict[str, Any]]:
    """Which accounts are connected, one row per source.

    Exactly what ``cos auth status`` prints, as JSON. Deliberately the same
    call rather than a second implementation: a status the wizard believes and
    a status the terminal prints that disagree would be worse than either.
    """
    return _cache(request).rows()


@router.get("/graph/health", response_model=GraphHealth)
def graph_health(request: Request, auth: Graph, settings: Config) -> dict[str, Any]:
    """Whether the Microsoft session still works -- one question, cheaply.

    Exists so the desktop app can notice a revoked session instead of three
    sources quietly going dark. ``GET /auth/status`` cannot be that signal: it
    sweeps five of six connectors over the network, serially, and its Teams
    row rotates this credential's refresh token every time it runs. Neither
    can ``is_authenticated()``, which is a presence check and reads true for a
    revoked token forever.

    The semantics live on ``GraphAuth.session_health`` rather than here,
    following the convention ``_saved`` records: one domain function behind
    both surfaces, so the wizard and the terminal cannot drift into
    disagreeing about what "signed in" means.

    **The body is the state and nothing else.** No exception message ever
    reaches it -- ``_refresh()`` embeds AAD's raw ``response.text[:200]``, and
    this route is polled, so a leak here would be a leak on repeat.
    """
    if not settings.graph_health_probe:
        # The kill switch. `ok` rather than an error because the frontend
        # treats anything other than `expired` as "do not open", so reporting
        # health as fine is precisely what switching the feature off means.
        return {"state": AuthState.OK}
    return {"state": _health_cache(request).state(auth.session_health)}


@router.post("/graph/start", response_model=GraphStart, response_model_exclude_none=True)
def graph_start(body: GraphStartRequest | None = None) -> dict[str, Any]:
    """Begin, or re-show, a Microsoft device-code sign-in.

    Re-shows rather than re-mints, because ``GraphAuth.start`` overwrites a
    single global device-code blob with no flow id: entering this screen,
    leaving, and entering again would cache code B while code A was still on
    screen, and every poll would then poll B. The symptom is that the code the
    user carefully typed simply never does anything.

    ``force`` is what makes onboarding re-runnable. Without it, answering
    ``{"already": true}`` to an authenticated caller -- which is an acceptance
    criterion, and stays the default -- leaves a user who wants to switch
    account or repair a broken token with nowhere to go.

    **Forcing cannot cost you the session you already have.** It bypasses
    exactly one thing, the ``is_authenticated()`` short-circuit. ``start()``
    writes only ``DEVICE_CODE_NAME``, and ``CREDENTIAL_NAME`` is replaced only
    by ``_persist_token`` on a successful poll, so abandoning a forced
    re-connect leaves the previous token exactly where it was. That is
    verify-before-store again, in the one place where the thing being replaced
    is a live session rather than a pasted string.

    Note that ``force`` does **not** bypass the re-show guard above: a second
    forced click while a code is still live re-shows that code rather than
    minting a rival for it. A device code is not account-specific, so there is
    nothing to gain from a fresh one and a cross-wired flow to lose.
    """
    auth = GraphAuth()
    if auth.is_authenticated() and not (body and body.force):
        return {"already": True}

    if (live := auth.pending_code()) and live.get("user_code"):
        return {
            "already": False,
            "user_code": live["user_code"],
            "verification_url": live.get("verification_url", ""),
            "expires_in": max(0, int(live["expires_at"] - time.time())),
            "interval": poll_interval(live),
            "message": live.get("message", ""),
        }

    code = auth.start()
    return {
        "already": False,
        "user_code": code.user_code,
        "verification_url": code.verification_url,
        "expires_in": code.expires_in,
        "interval": code.interval,
        "message": code.message,
    }


@router.post("/graph/finish", response_model=GraphFinish)
def graph_finish(request: Request) -> dict[str, Any]:
    """Poll the pending sign-in **once**, and say which of the three it is.

    One request, one token-endpoint POST -- never a loop. A handler that
    blocked until the user finished would hold a threadpool worker for up to
    fifteen minutes, and the client cannot cancel it.

    409 rather than 200-with-a-flag because pending is not success, and it
    carries ``retry_after`` because the client is what sets the poll cadence:
    persisting the backed-off interval server-side is necessary but useless if
    nothing reads it back out.
    """
    auth = GraphAuth()
    try:
        identity = auth.poll_once()
    except AuthError as exc:
        raise _refused(exc) from exc

    if identity is None:
        cached = auth.pending_code() or {}
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "reason": "authorization_pending",
                "message": "Waiting for the code to be entered.",
                "remedy": None,
                "retry_after": int(poll_interval(cached)),
            },
        )

    # Three sources just became connected at once, so the cached sweep that
    # says otherwise has to go -- and so does the health answer, which is
    # stickily `expired` for exactly the user who has just fixed it. Without
    # this, the wizard they completed reopens behind them.
    invalidate_connection_health(request, "microsoft")
    return {"upn": identity.upn, "scopes": len(identity.scopes)}


@router.post("/gmail", response_model=GmailConnected)
def connect_gmail(body: GmailCredential, request: Request) -> GmailConnected:
    email = body.email.strip().lower()
    password = body.app_password.get_secret_value().replace(" ", "")
    if not re.fullmatch(r"[a-z0-9.]+@(?:gmail|googlemail)\.com", email):
        raise HTTPException(422, "Enter a personal Gmail address.")
    if not re.fullmatch(r"[A-Za-z0-9]{16}", password):
        raise HTTPException(422, "Enter the 16-character Google app password.")
    try:
        GmailAuth().connect(email, password)
    except AuthError:
        raise HTTPException(400, "Gmail rejected the address or app password.") from None
    except CosError:
        raise HTTPException(503, "Gmail is unavailable. Try again later.") from None
    except Exception:
        raise HTTPException(500, "Could not save the Gmail connection.") from None
    _cache(request).invalidate()
    return GmailConnected(ok=True)


@router.post("/github", response_model=CredentialStored)
def connect_github(body: GitHubCredential, request: Request) -> dict[str, Any]:
    """Check a pasted GitHub token, then store it only if it holds up."""
    saved = _saved(store_github(body.token))
    _cache(request).invalidate()
    return saved


@router.post("/jira", response_model=CredentialStored)
def connect_jira(body: JiraCredential, request: Request) -> dict[str, Any]:
    """Check a Jira credential, then store it only if the server accepts it.

    Either an Atlassian Cloud ``email`` + ``token``, which this side turns
    into HTTP Basic, or a whole ``Authorization`` header value for an on-prem
    server. ``store_jira`` owns which combinations are meaningful; the handler
    just forwards all three and maps the verdict, as the GitHub route does.
    """
    result = store_jira(body.value, body.url, email=body.email, token=body.token)
    saved = _saved(result, url=result.account)
    _cache(request).invalidate()
    return saved


@router.post("/gateway", response_model=CredentialStored)
def connect_gateway(body: GatewayCredential, request: Request, settings: Config) -> dict[str, Any]:
    """Store a gateway key, then register every provider that uses it.

    Unlike GitHub and Jira, this writes before anything is confirmed -- see
    ``store_gateway_key``'s docstring for why no bare verify call exists for
    this credential, and for how an empty ``body.name`` resolves to this
    install's first key. Both caches invalidate: the models panel reads the
    catalogue this key unlocks, and ``GET /auth/gateway/health`` is what the
    wizard polls to decide whether to stay open.
    """
    saved = _saved(store_gateway_key(body.key, name=body.name, settings=settings))
    invalidate_connection_health(request, "gateway")
    return saved


@router.post("/gateway/forget", response_model=CredentialStored)
def forget_gateway(body: GatewayForget, request: Request, settings: Config) -> dict[str, Any]:
    """Delete a stored gateway key from the vault, and from Lemonade.

    A ``POST``, never a ``DELETE`` -- ``allow_methods`` is enumerated and
    pinned by a test (see the module docstring), and widening it is
    prohibited. ``forget_gateway_key`` never rejects, so this never raises
    the 400 branch of ``_saved``; it exists here purely to share the one
    response shape every credential route already uses.

    Keyed on the key, so removing it reaches every provider it served. One
    provider left running on a credential the screen reports as gone is the
    vault-versus-Lemonade split this route already exists to avoid.
    """
    saved = _saved(forget_gateway_key(body.name, settings=settings))
    invalidate_connection_health(request, "gateway")
    return saved


@router.get("/gateway/health", response_model=GatewayHealth)
def gateway_health(request: Request, settings: Config, conn: Db) -> dict[str, Any]:
    """Whether every onboarded provider's key is in a state cloud calls can use.

    Deliberately does not register anything -- see ``GatewayHealth`` and
    ``_GatewayHealthCache`` for why this stays a presence-and-reachability
    check rather than the real registration call.
    """
    required = frozenset(
        spec.provider_name or settings.models.cloud_provider_name
        for spec in settings.models.assignments.values() if spec.provider is Provider.CLOUD
    )
    covered, target = recovery_target(conn, required)
    legacy_required = required - covered
    result = _gateway_health_cache(request).result(
        legacy_required, lambda: _gateway_health(settings, legacy_required)
    )
    return {
        **result,
        "state": "needs_key" if target else result["state"],
        "recovery_connection_id": target,
    }
