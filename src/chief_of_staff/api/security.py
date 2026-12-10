# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Who is allowed to talk to the local API.

This is the second security boundary in the product, and it exists because the
first one can be undone from here. ``calendar/gate.py`` makes sure a write
needs a human approval; ``POST /approvals/{id}/approve`` *is* that approval. An
HTTP server listening on this machine is reachable by every process on it and
by every web page the user opens, so without the checks below the gate reduces
to "any website can schedule a meeting in your Outlook".

Three defences, because each covers a case the others do not:

**A bearer token on every route but ``/health``.** This is the anti-CSRF
measure, and it works because the token is *not* a cookie. A browser attaches
cookies to cross-site requests automatically and will not attach an
``Authorization`` header, so a malicious page can send the request but cannot
authenticate it. The token lives in Windows Credential Manager and is handed to
the UI at launch; it is never in a URL, where it would end up in history and
logs.

**A ``Host`` header allowlist.** Binding to 127.0.0.1 is not the same as being
unreachable from the internet. In a DNS rebinding attack the attacker's own
domain is made to resolve to 127.0.0.1, so the browser treats the local server
as same-origin and its scripts can read our responses. What it cannot do is
change the ``Host`` header, which still says ``evil.example.com``. Checking it
is what makes "localhost only" actually true.

**Rejecting a cross-site ``Origin``.** Belt and braces for the case where a
token leaks. A same-origin app sends no ``Origin`` on same-origin requests or
sends its own; anything else is a browser telling us, truthfully, that another
site initiated this.

A fourth thing lives in ``app.py``, not here: a CORS layer, scoped to exactly
the origins above and nothing wider. That is not the same claim as "no CORS
middleware" -- it was, until running a real Tauri window against this API
proved that claim wrong. ``tauri dev`` does not load the webview from
``tauri://localhost``; it points the webview at the Vite dev server, so the
frontend's real origin differs from the API's own port even for our own app,
and the browser will not deliver a request carrying a custom ``Authorization``
header cross-origin without a preflight response granting it -- no server-side
Origin check, however strict, runs before that preflight succeeds. The CORS
layer's ``allow_origins`` is built from :func:`allowed_origins`, the same
list this module already enforces, so it cannot be more permissive than the
checks below; it is what makes them reachable at all.
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from ..auth.secrets import SecretStore

# Declared as a dependency rather than read off the raw request, which is how
# it used to work. The parsing was equivalent; what was missing is that
# FastAPI never learned a security scheme existed, so `openapi.json` declared
# none and Swagger's "Authorize" button had nothing to offer -- leaving the
# docs page unable to call any route it documents.
_bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="Local API token",
    description="Run `cos internal api-token` to print it.",
)

# The key the API token is stored under. Generated on first serve.
TOKEN_KEY = "api.token"  # noqa: S105 -- a keyring key name, not a secret

# Host values that mean "this machine". A DNS-rebound request carries the
# attacker's domain here instead, which is the whole point of checking.
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

# Routes reachable without a token. /health has to be, or the UI cannot tell
# "not started yet" from "wrong token" while waiting for the backend to come
# up. It returns nothing about the user.
PUBLIC_PATHS = frozenset({"/health", "/docs", "/openapi.json", "/redoc"})

# Origins a legitimate front end sends. Tauri's webview uses a scheme of its
# own rather than a loopback port, and which scheme depends on platform *and*
# version -- this app builds against Tauri 2.12.1 (desktop/src-tauri/Cargo.lock)
# and ships Windows-only today, but all three entries below are live for some
# real Tauri build, not legacy cruft:
#
#   tauri://localhost        The custom-protocol scheme on macOS and Linux, in
#                             both v1 and v2 -- unaffected by `useHttpsScheme`,
#                             which is Windows-only. This app doesn't ship on
#                             those platforms today, but the origin costs
#                             nothing to admit and saves re-deriving this the
#                             day it does.
#   https://tauri.localhost   Tauri v1's Windows scheme, and also v2's Windows
#                             scheme *if* `app.windows.useHttpsScheme` were set
#                             to `true` in tauri.conf.json. It is not -- this
#                             entry is for v1 builds and for the day someone
#                             flips that flag, not what today's build sends.
#   http://tauri.localhost    Tauri v2's actual Windows default. `useHttpsScheme`
#                             defaults to `false` and tauri.conf.json does not
#                             override it, so this is the origin the packaged
#                             app really sends. Confirmed live (2026-10-05):
#                             Origin: http://tauri.localhost  -> 403 (before fix)
#                             Origin: https://tauri.localhost -> 200
#                             Origin: tauri://localhost        -> 200
#
# Adding the http form is not the allowlist-widening AGENTS.md warns against --
# that invariant is about admitting origins that let the Origin check be
# bypassed. `tauri.localhost` is this app's own bundled-asset origin, which a
# remote page cannot forge regardless of scheme; this just corrects which
# scheme of our own origin a v2 build actually uses. See #41.
TAURI_ORIGINS = frozenset(
    {"tauri://localhost", "https://tauri.localhost", "http://tauri.localhost"}
)

# `tauri dev` does not load the webview from `tauri://localhost` at all -- it
# points the webview straight at the Vite dev server, so the page's real
# origin is this one. Harmless to leave in permanently -- a packaged build
# never runs a Vite dev server, so nothing ever listens on this port there.
#
# 1420 used to be a certainty rather than a default, because vite.config.ts
# pinned it with `strictPort: true`. It stopped being one when worktrees began
# running side by side: `scripts/instance.py` gives each instance its own Vite
# port, and a backend still admitting only 1420 rejects its own front end with
# `400 Disallowed CORS origin` on every call -- every panel reads "Failed to
# fetch" while the server is healthy and the token is fine.
#
# This is an override for the dev server's port, NOT a way to admit another
# host: the value is interpolated into loopback origins only, so the worst a
# wrong value can do is fail to admit our own UI. Widening `allowed_origins`
# to anything non-loopback is what gives away the Origin check -- see the
# AGENTS.md invariant.
_DEV_VITE_PORT = os.environ.get("COS_DEV_VITE_PORT", "1420")
DEV_ORIGINS = frozenset(
    {f"http://localhost:{_DEV_VITE_PORT}", f"http://127.0.0.1:{_DEV_VITE_PORT}"}
)


def ensure_token() -> str:
    """The API token, generated on first use and stable afterwards."""
    return SecretStore().ensure_random(TOKEN_KEY)


def current_token() -> str:
    """The stored token, or empty if the server has never been started."""
    return SecretStore().get(TOKEN_KEY) or ""


def _hostname(host_header: str) -> str:
    """The host without its port.

    The IPv6 cases are the reason this is not a ``split(":")``. A bracketed
    literal (``[::1]:8765``) ends at the bracket, and a bare one (``::1``,
    which RFC 7230 does not permit but clients send anyway) has no port at all
    -- splitting on the last colon turns it into ``:`` and the allowlist then
    rejects a request from this very machine.
    """
    host = host_header.strip().lower()
    if host.startswith("["):
        return host.partition("]")[0] + "]"
    if host.count(":") > 1:
        return host  # bare IPv6 literal; everything after the first colon is address
    return host.rsplit(":", 1)[0] if ":" in host else host


def allowed_origins(port: int) -> frozenset[str]:
    return TAURI_ORIGINS | DEV_ORIGINS | {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
    }


def _deny(detail: str, code: int = status.HTTP_403_FORBIDDEN) -> JSONResponse:
    # Deliberately terse. A precise reason tells a prober which of the three
    # checks it tripped, and the legitimate caller is our own UI, which is
    # never wrong about any of them.
    return JSONResponse({"detail": detail}, status_code=code)


class LocalOnlyMiddleware(BaseHTTPMiddleware):
    """Reject anything that did not come from this machine's own front end."""

    def __init__(self, app: object, *, port: int) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self._origins = allowed_origins(port)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = _hostname(request.headers.get("host", ""))
        if host not in LOCAL_HOSTS:
            return _deny("Not served to that host.")

        origin = request.headers.get("origin", "")
        if origin and origin not in self._origins:
            return _deny("Cross-site request refused.")

        return await call_next(request)


def require_token(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ] = None,
) -> None:
    """FastAPI dependency: a valid bearer token, compared in constant time."""
    if request.url.path in PUBLIC_PATHS:
        return

    # `auto_error=False` is doing real work: the default would 403 a missing
    # header before the checks below run, which would turn "the server has no
    # token configured" -- a setup failure this reports as a 503 with the
    # command to fix it -- into an indistinguishable auth rejection, and would
    # also reject the public paths above before they could be exempted.
    presented = credentials.credentials if credentials else ""
    expected = current_token()

    # No token stored means the server was started without one, which is a
    # configuration failure rather than a rejected caller -- and it must not
    # authenticate an empty header.
    if not expected:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The API has no token configured. Restart with `cos serve`.",
        )
    # `HTTPBearer` has already rejected a non-Bearer scheme by handing back
    # None, so an empty `presented` covers both "no header" and "wrong scheme".
    if not presented or not hmac.compare_digest(presented, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing token.")
