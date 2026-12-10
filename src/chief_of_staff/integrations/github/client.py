# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Public GitHub REST client.

Ported from the prototype with two changes that matter for a scheduled service.

**The token is read per request, not captured at import.** The prototype bound
``GITHUB_TOKEN`` into a module global at import time, so a token added during
onboarding did nothing until the process restarted -- invisible, and it presents
as a mysterious rate limit hours later.

**A spent quota is a distinct outcome, not a generic 403.** GitHub returns 403
for both "you may not read this" and "you have used your 60 requests this hour".
Conflating them tells the user to fix permissions when they need to wait, or the
reverse. ``X-RateLimit-Remaining`` is the only thing that separates the two.
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx

from ...auth.secrets import SecretStore
from ...errors import AuthError, RateLimited, UpstreamError
from ...net.tls import ssl_context

API = "https://api.github.com"
SERVICE = "github"
CREDENTIAL_NAME = "github.token"

RETRY_STATUS = {500, 502, 503, 504}
MAX_ATTEMPTS = 4
TIMEOUT_S = 30.0

# Unauthenticated callers get 60 requests/hour. A fine-grained PAT with no
# scopes at all still raises that to 5000 for public reads, which is why the
# token is worth having even though nothing here needs permissions.
ANON_HOURLY = 60


class GitHubClient:
    def __init__(self, store: SecretStore | None = None, *, allow_environment: bool = True) -> None:
        self._store = store or SecretStore()
        self._allow_environment = allow_environment

    # -- credentials ------------------------------------------------------

    def token(self) -> str:
        """Read at call time, never cached.

        Environment first so a developer can override without touching the
        credential store, then the store that onboarding writes to.
        """
        env = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if self._allow_environment and env:
            return env
        return self._store.get(CREDENTIAL_NAME) or ""

    def is_authenticated(self) -> bool:
        return bool(self.token())

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "chief-of-staff",
        }
        if token := self.token():
            headers["Authorization"] = f"Bearer {token}"
        return headers

    # -- requests ---------------------------------------------------------

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = httpx.get(
                    f"{API}{path}",
                    headers=self._headers(),
                    params=params,
                    verify=ssl_context(),
                    timeout=TIMEOUT_S,
                )
            except httpx.HTTPError as exc:
                last = UpstreamError(SERVICE, 0, str(exc))
                if attempt == MAX_ATTEMPTS - 1:
                    raise last from exc
                time.sleep(2.0**attempt)
                continue

            if response.status_code < 400:
                return response.json()

            if quota_spent(response):
                raise RateLimited(
                    SERVICE,
                    retry_after=reset_seconds(response),
                    body=response.text[:200],
                )

            if response.status_code in (401, 403):
                raise AuthError(
                    SERVICE,
                    f"GitHub {response.status_code}: {response.text[:200]}",
                    remedy="Check the GitHub token, or remove it to read public repos anonymously.",
                )

            last = UpstreamError(SERVICE, response.status_code, response.text[:200])
            if response.status_code not in RETRY_STATUS or attempt == MAX_ATTEMPTS - 1:
                raise last
            time.sleep(2.0**attempt)

        raise last or UpstreamError(SERVICE, 0, "request failed")


def quota_spent(response: httpx.Response) -> bool:
    """Whether this response means "quota exhausted" rather than "forbidden".

    GitHub uses 403 for both. The header is the only discriminator, and getting
    it wrong sends the user to fix a permission that was never the problem.
    """
    if response.status_code not in (403, 429):
        return False
    return bool(response.headers.get("X-RateLimit-Remaining") == "0")


def reset_seconds(response: httpx.Response) -> float | None:
    """Seconds until the quota window resets, if GitHub said."""
    raw = response.headers.get("X-RateLimit-Reset")
    if not raw:
        return None
    try:
        return max(0.0, float(int(raw) - int(time.time())))
    except ValueError:
        return None
