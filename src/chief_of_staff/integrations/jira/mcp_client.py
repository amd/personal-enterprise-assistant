# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Jira access through AMD's hosted cloud-atlassian MCP server.

The server is a remote HTTP endpoint, not a subprocess, which is why this is a
reasonable thing to ship: there is nothing to install alongside the app, and
the credential is a single header value.

**There are two endpoints, and which one you want depends on where your issues
live.** An earlier version of this docstring said ``cloud_atlassian`` was "the
only Atlassian this app supports"; that was measured false and is retracted
rather than quietly deleted, because the next reader would otherwise re-derive
it -- and the claim cost real time, by sending somebody whose Jira is
on-prem through a Cloud sign-in that could never have worked.

``cloud_atlassian`` is AMD Cloud Atlassian (``amd.atlassian.net``). It takes an
Atlassian Cloud account email plus an API token minted at
``id.atlassian.com/manage-profile/security/api-tokens``, sent as HTTP Basic.

``xilinx_atlassian`` (``ONPREM_URL``) is Xilinx Jira (``jira.xilinx.com``),
on the same MCP platform. It takes a Personal Access Token minted at
``jira.xilinx.com/secure/ViewProfile.jspa``, sent as ``Token <pat>``.

**Both are confirmed working** by driving ``call_tool("jira_search", ...)``
against them and getting real issues back (verified 2026-10-06).

The *scheme* for the on-prem endpoint is ``Token``, not ``Bearer``, and that is
not a guess: ``Bearer`` with a valid PAT answers HTTP 401 at the endpoint,
before Jira sees it. Jira Server/DC PATs are conventionally ``Bearer``
elsewhere, so this is exactly the kind of detail a reader would reasonably get
wrong from prior knowledge.

How to tell a real endpoint from a typo: the platform answers ``404 {"error":
"Server not found"}`` for a server it does not host and ``401 {"error":
"Unauthorized"}`` for one it does. That distinction is how ``xilinx_atlassian``
was found, and it costs no credential to repeat.

**But the kind of token matters, and the failure mode is misleading.** That mint
page offers both *"Create API token"* and *"Create API token with scopes"*. A
**scoped** token minted without Jira scopes authenticates to the site, works for
Confluence, and is refused by Jira -- so the same credential answers 200 on
``/wiki/rest/api/user/current`` and 401 on every Jira REST path, and every
``cloud_atlassian`` tool call comes back ``isError`` carrying Jira's own
``Unable to get current user account ID: Unauthorized (401)``. A **classic**
(unscoped) token works for both. The two are distinguishable in Atlassian's UI
only by a "View scopes" link on the scoped one. See issue #60.

That split reads exactly like a missing product entitlement and was once
diagnosed as one here -- wrongly. The account has Jira; the token did not. When a
tool call fails this way the connector reports ``AuthState.FORBIDDEN``, because
it is not a credential the user mistyped, but the remedy is theirs: mint the
other kind of token.

One claim that used to stand here was measured false and is retracted rather than
quietly deleted, because the next reader would otherwise re-derive it: it said
``tools/list`` answering 200 with a real token and 401 with a bogus one proved the
endpoint authenticates. It does not -- the gateway's Basic check is a
**token-length heuristic**. A well-formed *fake* 192-character token answers 200;
a 16-character one answers "API token appears too short". No probe that stops
before a real tool call evidences anything about a credential.

Three things here are not incidental.

**The read-only allowlist is enforced here, not by convention.** The server
advertises write tools -- create, update, transition, delete. The PRD allows
writes to exactly one place, the Outlook calendar, and every other source is
read-only. ``call_tool`` refuses anything outside ``READ_TOOLS``, so a future
agent that hallucinates ``jira_delete_issue`` gets an exception rather than a
deleted issue.

**The TLS context is ours.** The MCP SDK builds its own httpx client by
default, which would use certifi and fail behind the corporate proxy that
re-signs traffic with an internal CA. The factory hook injects the truststore
context the rest of the app uses.

**The sync wrapper survives an existing event loop.** The MCP handshake is
async and ``fetch()`` is not. ``asyncio.run`` raises if a loop is already
running, which is exactly the situation inside LangGraph -- so when there is a
running loop the work goes to a dedicated thread with its own.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from ...auth.secrets import SecretStore
from ...errors import AuthError, ConfigError, JiraToolError, UpstreamError
from ...net.tls import ssl_context
from . import cloud

SERVICE = "jira"
CREDENTIAL_NAME = "jira.mcp_authorization"
URL_NAME = "jira.mcp_url"

DEFAULT_URL = "https://mcp-platform.amd.com/mcp/cloud_atlassian"

# Xilinx Jira (`jira.xilinx.com`) on the same platform. Named here beside the
# default rather than carried in the UI, because it is the same class of fact:
# a deployment endpoint this application knows about, which the onboarding
# screen and the CLI both have to agree on.
ONPREM_URL = "https://mcp-platform.amd.com/mcp/xilinx_atlassian"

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
        account = self.account()
        if account == "mcp":
            return self._store.get(URL_NAME) or DEFAULT_URL
        return account

    def account(self) -> str:
        value = self.authorization()
        if value.startswith(cloud.PREFIX):
            return value.removeprefix(cloud.PREFIX).partition(" ")[0]
        return "mcp"

    def is_configured(self) -> bool:
        return bool(self.authorization())

    # -- calling ----------------------------------------------------------

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Call one allowlisted tool and return its decoded payload."""
        if name not in READ_TOOLS:
            raise ConfigError(
                f"Tool {name!r} is not in the read-only allowlist. "
                "This application never writes to Jira."
            )
        value = self.authorization()
        if not value:
            raise AuthError(
                SERVICE,
                "No Jira MCP credential stored.",
                remedy="cos auth jira",
            )
        if value.startswith(cloud.PREFIX):
            if name != "jira_search":
                raise ConfigError("Customer Jira Cloud supports issue search only.")
            site, _, header = value.removeprefix(cloud.PREFIX).partition(" ")
            args = arguments or {}
            return cloud.search(site, header, args)
        endpoint = self._store.get(URL_NAME) or DEFAULT_URL
        return _run_sync(self._call(name, arguments or {}, endpoint, value))

    async def _call(
        self, name: str, arguments: dict[str, Any], endpoint: str, authorization: str
    ) -> Any:
        headers = {"Authorization": authorization}
        try:
            async with streamablehttp_client(
                endpoint,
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
        follow_redirects=True,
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
