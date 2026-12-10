# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Transport-level classification of Jira MCP failures (issue #37).

The bug: ``JiraMCPClient._call`` maps every failure -- a real HTTP 401 from
the transport, and a ``tools/call`` that comes back ``result.isError`` with
the server's own text -- onto the same ``UpstreamError(SERVICE, 0, ...)``.
Both ``connectors.jira.JiraConnector.check_auth`` and the sign-in wizard
(``auth.connect.store_jira``) then classify the two identically, as
``AuthState.UNKNOWN``, even though only one of them means the credential is
bad. The existing rejection tests monkeypatch ``JiraMCPClient.call_tool`` to
raise ``AuthError`` directly -- a state the real client only reaches when a
credential is entirely absent -- so the suite stayed green over this.

Every test below drives the real ``JiraMCPClient``/``JiraConnector`` through
a faked *transport* (``respx`` against the streamable-HTTP endpoint), never
a monkeypatched ``call_tool``. Faking the exception type is exactly the
shortcut that let the bug ship unnoticed.

The respx recipe is non-obvious and was verified by running it before this
file was written (see the now-deleted scratch probe this was lifted from):

* ``initialize`` must answer a real ``InitializeResult`` *and* an
  ``mcp-session-id`` response header, or the session never opens.
* ``notifications/initialized`` carries no ``"id"`` -- answer it ``202``.
* the SDK issues a ``tools/list`` *after* a successful ``tools/call``, to
  validate the result against the tool's output schema. A success arm that
  does not answer it fails for the wrong reason (a pydantic validation
  error), not for anything this file is testing.
* ``GET``/``DELETE`` on the same URL must be registered too, or
  ``assert_all_mocked`` trips on the SDK's own stream teardown.
* a transport failure surfaces wrapped in an ``ExceptionGroup``; ``str()`` of
  the exception this module finally raises contains neither the status code
  nor the word "Unauthorized" by inspection, which is precisely why the
  classification has to be done structurally rather than by string-sniffing.

None of this file's expected outcomes exist yet -- every test here is
expected to fail against the current ``_call``/``check_auth``, each for a
classification reason, not an import or plumbing one.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from chief_of_staff.integrations.jira.mcp_client import (
    CREDENTIAL_NAME,
    URL_NAME,
    JiraMCPClient,
)

URL = "https://mcp.test/mcp/cloud_atlassian"

INIT_RESULT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "fake", "version": "1.0"},
}

IS_ERROR_TOOL_RESPONSE = {
    "content": [
        {
            "type": "text",
            "text": "Unable to get current user account ID: Unauthorized (401)",
        }
    ],
    "isError": True,
}

SUCCESS_TOOL_RESPONSE = {
    "content": [{"type": "text", "text": '{"issues": []}'}],
    "isError": False,
}


class _FixedStore:
    """A read-only stand-in holding exactly the credential under test.

    Same role as ``auth.connect._FixedStore``: lets the client be driven
    without ever touching a real ``SecretStore``/keyring.
    """

    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get(self, key: str) -> str | None:
        return self._values.get(key)


def _client() -> JiraMCPClient:
    return JiraMCPClient(store=_FixedStore({CREDENTIAL_NAME: "Basic " + "a" * 40, URL_NAME: URL}))


def _tool_call_handler(tool_response: dict, seen: list[dict]):
    """respx ``side_effect`` that answers the MCP handshake honestly and then
    returns *tool_response* for the real call. See the module docstring for
    why each branch below exists -- every one of them was needed to get a
    live run past the SDK rather than guessed at.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body.get("method") == "initialize":
            return httpx.Response(
                200,
                headers={"content-type": "application/json", "mcp-session-id": "sess-1"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": INIT_RESULT},
            )
        if "id" not in body:
            return httpx.Response(202)
        if body.get("method") == "tools/list":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}},
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"jsonrpc": "2.0", "id": body["id"], "result": tool_response},
        )

    return handler


def _mock_endpoint(mock: respx.MockRouter, *, post_side_effect) -> None:
    """Register all three verbs respx needs for one fake endpoint.

    ``GET``/``DELETE`` are the SDK's own stream probe and teardown, never the
    thing under test -- omitting them trips ``assert_all_mocked`` instead of
    the assertion this test actually cares about.
    """
    mock.post(URL).mock(side_effect=post_side_effect)
    mock.get(URL).mock(return_value=httpx.Response(405))
    mock.delete(URL).mock(return_value=httpx.Response(200))


class TestToolErrorIsDiscriminated:
    """Arm (a) of the bug: a 200 whose *payload* says the tool failed."""

    def test_is_error_raises_jira_tool_error_not_a_bare_upstream_error(self):
        """Today ``_call`` raises ``UpstreamError(SERVICE, 0, ...)`` for this
        case -- indistinguishable from a transport failure. The type must be
        ``JiraToolError`` specifically (``type(exc) is JiraToolError``, not
        ``isinstance``), because a subclass check alone would still pass if
        the code kept raising a bare ``UpstreamError`` -- `JiraToolError`
        *is* an ``UpstreamError`` by the interface contract.
        """
        from chief_of_staff.errors import JiraToolError

        seen: list[dict] = []
        with respx.mock(assert_all_called=False) as mock:
            _mock_endpoint(
                mock, post_side_effect=_tool_call_handler(IS_ERROR_TOOL_RESPONSE, seen)
            )
            with pytest.raises(JiraToolError) as excinfo:
                _client().call_tool("jira_search", {"jql": "x"})

        exc = excinfo.value
        assert type(exc) is JiraToolError
        assert exc.status == 200
        assert "Unauthorized" in exc.body


class TestTransportAuthFailureIsDiscriminated:
    """Arm (b): the transport itself refused the request."""

    @pytest.mark.parametrize("status_code", [401, 403])
    def test_transport_401_or_403_raises_auth_error_not_upstream_error(self, status_code):
        """A real credential rejection at the HTTP layer -- not the tool
        payload -- must become ``AuthError``, the state the sign-in wizard
        and ``check_auth`` already know means "this credential is no good".
        Today it becomes ``UpstreamError(SERVICE, 0, ...)`` like everything
        else that goes wrong.
        """
        from chief_of_staff.errors import AuthError

        with respx.mock(assert_all_called=False) as mock:
            _mock_endpoint(
                mock,
                post_side_effect=httpx.Response(status_code, text="Unauthorized"),
            )
            with pytest.raises(AuthError):
                _client().call_tool("jira_search", {"jql": "x"})


class TestIndependenceControl:
    """A transport failure that is *not* 401/403 must still be a plain
    ``UpstreamError`` -- proving the reclassification above is specific to
    401/403 rather than "any transport error is now an AuthError"."""

    def test_transport_500_still_raises_upstream_error_with_the_real_status(self):
        from chief_of_staff.errors import AuthError, JiraToolError, UpstreamError

        with respx.mock(assert_all_called=False) as mock:
            _mock_endpoint(mock, post_side_effect=httpx.Response(500, text="boom"))
            with pytest.raises(UpstreamError) as excinfo:
                _client().call_tool("jira_search", {"jql": "x"})

        exc = excinfo.value
        assert not isinstance(exc, AuthError)
        assert not isinstance(exc, JiraToolError)
        # Today ``_call`` always writes status 0, discarding whatever the
        # transport actually said. A real 500 must survive onto the
        # exception, which is also why the message can no longer read
        # "jira HTTP 0: ...".
        assert exc.status != 0
        assert "jira HTTP 0:" not in str(exc)


class TestConnectorClassification:
    """``JiraConnector.check_auth`` must turn the two kinds of failure above
    into two different ``AuthState``s, not the same ``UNKNOWN`` for both."""

    def test_is_error_classifies_as_forbidden(self):
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.connectors.jira import JiraConnector

        seen: list[dict] = []
        with respx.mock(assert_all_called=False) as mock:
            _mock_endpoint(
                mock, post_side_effect=_tool_call_handler(IS_ERROR_TOOL_RESPONSE, seen)
            )
            status = JiraConnector(_client()).check_auth()

        assert status.state is AuthState.FORBIDDEN

    def test_transport_401_classifies_as_expired(self):
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.connectors.jira import JiraConnector

        with respx.mock(assert_all_called=False) as mock:
            _mock_endpoint(mock, post_side_effect=httpx.Response(401, text="Unauthorized"))
            status = JiraConnector(_client()).check_auth()

        assert status.state is AuthState.EXPIRED

    def test_transport_500_classifies_as_unknown(self):
        """The control case: a failure that is neither arm must still fall
        back to the honest "we don't know" state, not get swept into
        ``FORBIDDEN`` or ``EXPIRED`` by a classification that is too eager.
        """
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.connectors.jira import JiraConnector

        with respx.mock(assert_all_called=False) as mock:
            _mock_endpoint(mock, post_side_effect=httpx.Response(500, text="boom"))
            status = JiraConnector(_client()).check_auth()

        assert status.state is AuthState.UNKNOWN
