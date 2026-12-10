# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Read-only Jira MCP transport. Check an actual allowed tool to verify credentials.
A server can accept a handshake or list tools without authenticating the presented identity.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from ...auth.secrets import SecretStore
from ...errors import AuthError, ConfigError, JiraToolError, UpstreamError
from ...net.tls import ssl_context

SERVICE = "jira"
CREDENTIAL_NAME = "jira.mcp_authorization"
URL_NAME = "jira.mcp_url"

# Before profiles, a missing URL meant exactly one shipped endpoint. Match its
# digest locally so a new or edited profile cannot redirect a legacy credential.
_LEGACY_TARGET_SHA256 = "9f546b58901b3d278a3781de0b7879174a3017254e71e3e8a45b44752560645e"


def legacy_default_url() -> str:
    from ...deployment import load_deployment

    for spec in load_deployment().connections:
        if (
            spec.type == "jira"
            and spec.auth_method == "mcp-basic"
            and spec.endpoint
            and hashlib.sha256(spec.endpoint.encode()).hexdigest() == _LEGACY_TARGET_SHA256
        ):
            return spec.endpoint
    return ""


# Every tool this application may ever call. Read-only by construction: adding
# a name here is a deliberate act, and `test_jira_allowlist` fails on anything
# whose name looks like a mutation.
READ_TOOLS = frozenset(
    {
        "jira_search",
        "jira_get_issue",
        "jira_get_issue_clean",
        "jira_get_issue_dates",
        "jira_get_project_issues",
        "jira_get_all_projects",
        "jira_get_project_versions",
        "jira_get_project_components",
        "jira_get_worklog",
        # jira_get_transitions is deliberately absent. It only reads, but the
        # only reason to ask what transitions exist is to perform one, and we
        # never do. The tripwire in test_jira flagged it; the right answer was
        # to drop it rather than to loosen the test.
        "jira_get_link_types",
        "jira_get_user_profile",
        "jira_search_fields",
        "jira_search_projects",
        "jira_batch_get_changelogs",
        "jira_get_issue_watchers",
        "jira_get_issue_development_info",
    }
)

TIMEOUT_S = 60.0


class JiraMCPClient:
    def __init__(self, store: SecretStore | None = None) -> None:
        self._store = store or SecretStore()

    # -- credentials ------------------------------------------------------

    def authorization(self) -> str:
        return self._store.get(CREDENTIAL_NAME) or ""

    def url(self) -> str:
        return self._store.get(URL_NAME) or legacy_default_url()

    def is_configured(self) -> bool:
        return bool(self.authorization() and self.url())

    # -- calling ----------------------------------------------------------

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Call one allowlisted tool and return its decoded payload."""
        if name not in READ_TOOLS:
            raise ConfigError(
                f"Tool {name!r} is not in the read-only allowlist. "
                "This application never writes to Jira."
            )
        if not self.is_configured():
            raise AuthError(
                SERVICE,
                "No Jira MCP credential stored.",
                remedy="cos auth jira",
            )
        return _run_sync(self._call(name, arguments or {}))

    async def _call(self, name: str, arguments: dict[str, Any]) -> Any:
        headers = {"Authorization": self.authorization()}
        try:
            async with streamablehttp_client(
                self.url(),
                headers=headers,
                timeout=TIMEOUT_S,
                httpx_client_factory=_client_factory,
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
        except (AuthError, ConfigError):
            raise
        except Exception as exc:
            status = _transport_status(exc)
            if status in (401, 403):
                raise AuthError(
                    SERVICE,
                    f"The Jira endpoint refused the stored credential (HTTP {status}).",
                    remedy="cos auth jira",
                ) from exc
            raise UpstreamError(SERVICE, status or 0, f"{type(exc).__name__}: {exc}") from exc

        if result.isError:
            # HTTP 200: the call reached Jira and Jira declined to do the work.
            # A different failure in kind from anything above, hence a
            # different type -- see `errors.JiraToolError`.
            raise JiraToolError(SERVICE, 200, _text_of(result))
        return _decode(_text_of(result))


def _transport_status(exc: BaseException, seen: set[int] | None = None) -> int | None:
    """The HTTP status of the first transport failure inside *exc*, if any.

    Three reasons this cannot be done by looking at the exception directly, all
    measured rather than assumed. The SDK runs the stream in an anyio task
    group, so a transport failure arrives wrapped in a ``BaseExceptionGroup``:
    ``isinstance(exc, httpx.HTTPStatusError)`` is **False**, and ``str(exc)``
    contains neither the status code nor the word "Unauthorized" -- so neither
    a type check nor a string match on the outer exception can see it. The
    group may also be reached through ``__cause__``/``__context__`` rather than
    being the outermost object, which is why both are walked.

    String-sniffing was the obvious shortcut and is the wrong answer: "401" is
    a substring of plenty of prose, including Jira's own ``isError`` text,
    which would make the two failure arms indistinguishable again by exactly
    the route that hid them the first time.

    *seen* guards the walk against an exception graph that cycles.
    """
    seen = seen if seen is not None else set()
    if id(exc) in seen:
        return None
    seen.add(id(exc))

    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if (found := _transport_status(sub, seen)) is not None:
                return found
    for nested in (exc.__cause__, exc.__context__):
        if nested is not None and (found := _transport_status(nested, seen)) is not None:
            return found
    return None


def _client_factory(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
) -> httpx.AsyncClient:
    """The SDK's client, but trusting the OS store.

    Without this the corporate proxy's internal CA is unknown to certifi and
    every call fails with an unhelpful certificate error.
    """
    return httpx.AsyncClient(
        headers=headers,
        timeout=timeout if timeout is not None else httpx.Timeout(TIMEOUT_S),
        auth=auth,
        verify=ssl_context(),
        follow_redirects=False,
    )


def _text_of(result: Any) -> str:
    """Concatenate the text blocks of a tool result."""
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(str(text))
    return "\n".join(parts)


def _decode(text: str) -> Any:
    """Unwrap the server's payload.

    It answers with JSON whose ``result`` is itself a JSON *string*, so a
    single parse yields a string rather than the object the caller expects.
    Both shapes are tolerated: a server that stops double-encoding should not
    break the connector.
    """
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}

    if isinstance(payload, dict) and isinstance(payload.get("result"), str):
        try:
            return json.loads(payload["result"])
        except json.JSONDecodeError:
            return {"text": payload["result"]}
    return payload


def _run_sync(coro: Any) -> Any:
    """Run a coroutine from sync code, with or without a running loop.

    ``asyncio.run`` raises "cannot be called from a running event loop", which
    is precisely where a briefing node runs. Offloading to a thread with its
    own loop keeps the connector callable from both worlds.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()
