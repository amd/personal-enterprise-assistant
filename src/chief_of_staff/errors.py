# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exception hierarchy.

Deliberately small. The important property is that every failure a connector can
hit is *catchable* -- the skills this project ports from call ``sys.exit(1)`` on
any HTTP error, which is fine for a CLI and fatal inside a scheduled briefing.
``connectors.registry.safe_fetch`` traps ``SystemExit`` for that reason, but
ported code should raise these instead.
"""

from __future__ import annotations


class CosError(Exception):
    """Base for everything this application raises deliberately."""


class ConfigError(CosError):
    """Missing or invalid configuration. Actionable by the user."""


class AuthError(CosError):
    """Not signed in, token expired, or scope denied."""

    def __init__(self, source: str, message: str, *, remedy: str = "") -> None:
        super().__init__(message)
        self.source = source
        self.remedy = remedy


class UpstreamError(CosError):
    """A remote API returned an error we could not recover from."""

    def __init__(
        self, service: str, status: int, body: str = "", *, code: str | None = None
    ) -> None:
        super().__init__(f"{service} HTTP {status}: {body[:400]}")
        self.service = service
        self.status = status
        self.body = body
        self.code = code


class JiraToolError(UpstreamError):
    """A Jira MCP ``tools/call`` answered HTTP 200 carrying ``isError``.

    Its own class because the two ways a Jira call fails mean opposite things
    and used to be indistinguishable -- both arrived as
    ``UpstreamError(SERVICE, 0, ...)``. A *transport* failure says the request
    never got through; this says the request got all the way to Jira, which
    then refused to do the work. The live instance of this is Jira answering
    ``Unable to get current user account ID: Unauthorized (401)`` -- the server
    resolving our credential to no account with Jira access, which is a
    ``FORBIDDEN`` entitlement problem and not a credential the user can fix by
    pasting a fresh token.

    ``body`` is the Jira server's own prose, so it is **not** safe to surface:
    an identity-resolution failure is exactly the class of message that names
    the identity it failed to resolve, and under HTTP Basic the user's email is
    half the credential. Catch sites report that this happened, never what it
    said.
    """


class RateLimited(UpstreamError):
    """Throttled. ``retry_after`` is seconds, when the service told us."""

    def __init__(self, service: str, retry_after: float | None = None, body: str = "") -> None:
        super().__init__(service, 429, body)
        self.retry_after = retry_after


class AssignmentRejected(ConfigError):
    """A tag was pointed at a model that cannot serve it.

    A ``ConfigError`` because it is entirely actionable: the message names the
    model and why it will not work. It exists as its own type because the two
    ways it goes wrong both produce a *working-looking* app pointed at a model
    that cannot actually serve it -- an embedding model has no chat surface,
    and an Anthropic-wire model cannot be reached from ``chat/completions`` at
    all. Refusing at assignment time is the only way either becomes visible
    before the next real call hits it.
    """


class NotOrganizer(CosError):
    """Refused a calendar mutation on an event the user does not organize."""


class ApprovalRequired(CosError):
    """A write was attempted without an approved proposal backing it."""


class ProposalRejected(CosError):
    """A proposed calendar change failed validation and was never stored.

    Raised at the boundary, so the message is written to be read by the person
    approving -- and, since the agent sees it too, it says what is wrong
    without describing the rule closely enough to be worked around.
    """


class UnknownEvent(CosError):
    """A proposal named an event the user has never been shown.

    The containment rule behind ``propose_update`` and ``propose_cancel``: an
    event id must resolve to a stored calendar item. An id that arrives in the
    body of an email is not a thing the agent may act on.
    """
