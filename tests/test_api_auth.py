# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The connector sign-in wizard's backend (issue #16).

None of ``chief_of_staff.auth.connect`` or ``chief_of_staff.api.routes.auth``
exists yet -- every test here encodes an acceptance criterion from
``.claude/plans/issue-16.md`` and is expected to fail until those modules are
written. Risky imports are kept *inside* each test function rather than at
module scope, so one missing module fails only the tests that need it instead
of aborting collection of the whole file.

Two sinks this file is paranoid about, because both are silent failure modes
elsewhere in this codebase: the real Windows Credential Manager (every test
patches ``keyring`` directly, at the lowest common layer, so a route that
builds its own un-injected ``SecretStore()`` still cannot touch the real
store) and the event bus (``events.emit`` is a no-op until subscribed, so an
unsubscribed leak assertion would be exactly as vacuous as ``caplog`` is here
-- there is no stdlib logging in this package at all).
"""

from __future__ import annotations

import base64
import hashlib
import json
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.config import Settings
from chief_of_staff.errors import AuthError
from chief_of_staff.events import BUS
from chief_of_staff.models.provider import (
    KNOWN_SECONDARY_BASE_URLS,
    env_var_name,
    key_name,
    key_store_name,
    onboarding_providers,
)
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}

# 68 chars, unique, never a real token -- long enough to be implausible as an
# accidental substring collision anywhere in a response.
DEFAULT_URL = "https://jira.example.test/mcp"


@pytest.fixture(autouse=True)
def legacy_jira_profile(monkeypatch):
    monkeypatch.setenv("COS_MODELS__CLOUD_BASE_URL", "https://llm-api.example.test/OpenAI")
    monkeypatch.setattr(
        "chief_of_staff.integrations.jira.mcp_client.legacy_default_url", lambda: DEFAULT_URL
    )


SENTINEL = "ghp_" + "S3NT1NEL" * 8


# -- the quartet, copied verbatim from test_api_models.py:35-79 -------------


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


@pytest.fixture
def client(settings, db):
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


# -- protects the REAL Windows Credential Manager ----------------------------


@pytest.fixture(autouse=True)
def fake_credential_backend(monkeypatch, tmp_path):
    """No test in this file may touch the real OS credential store.

    ``SecretStore`` always bottoms out in ``keyring.get_password`` /
    ``set_password`` / ``delete_password`` (``auth/secrets.py``), via a bare
    ``import keyring`` -- so patching those three functions on the ``keyring``
    module itself protects the real store even from a route this file cannot
    inject a fake ``SecretStore`` into (e.g. ``POST /auth/github`` building
    its own default one internally). The returned dict lets a test assert
    exactly what was or was not written, keyed the same way the real backend
    is: ``(service, key)``.
    """
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    backing: dict[tuple[str, str], str] = {}

    def fake_get(service: str, key: str) -> str | None:
        return backing.get((service, key))

    def fake_set(service: str, key: str, value: str) -> None:
        backing[(service, key)] = value

    def fake_delete(service: str, key: str) -> None:
        import keyring.errors as _errors

        if (service, key) not in backing:
            raise _errors.PasswordDeleteError()
        del backing[(service, key)]

    monkeypatch.setattr("keyring.get_password", fake_get)
    monkeypatch.setattr("keyring.set_password", fake_set)
    monkeypatch.setattr("keyring.delete_password", fake_delete)
    return backing


# -- helpers ------------------------------------------------------------------


def _jwt(claims: dict) -> str:
    """A fake, unsigned JWT good enough for ``graph_auth._decode_claims``."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"header.{payload}.sig"


class FakeSecretStore:
    """An in-memory stand-in for ``SecretStore``, same method surface.

    Used wherever the code under test accepts an injectable store (``poll_once``
    goes through ``GraphAuth(store=...)``; ``store_github``/``store_jira`` take
    ``store=`` directly per the resolved interface) -- nothing here touches
    ``keyring`` at all, which is a second, independent reason this file never
    reaches the real credential backend.
    """

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)

    def has(self, key: str) -> bool:
        return key in self._data

    def get_json(self, key: str):
        raw = self._data.get(key)
        return json.loads(raw) if raw is not None else None

    def set_json(self, key: str, value) -> None:
        self._data[key] = json.dumps(value)


def _response(status: int, **kw) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("GET", "https://example.test"), **kw)


# -- issue #37: a fake Jira MCP transport, for driving `store_jira` through
# respx instead of a monkeypatched `call_tool`. See `JiraMCPClient._call`'s
# docstring in mcp_client.py and `tests/test_jira_auth_transport.py` for why
# each branch below is shaped the way it is -- this is the same verified
# harness, reused here because these tests are about `store_jira`/the route,
# not the client in isolation.

_JIRA_INIT_RESULT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "fake", "version": "1.0"},
}

SUCCESS_TOOL_RESPONSE = {
    "content": [{"type": "text", "text": '{"issues": []}'}],
    "isError": False,
}

IS_ERROR_TOOL_RESPONSE = {
    "content": [
        {"type": "text", "text": "Unable to get current user account ID: Unauthorized (401)"}
    ],
    "isError": True,
}


def _jira_tool_handler(tool_response: dict, seen: list[dict] | None):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if seen is not None:
            seen.append(body)
        if body.get("method") == "initialize":
            return httpx.Response(
                200,
                headers={"content-type": "application/json", "mcp-session-id": "sess-1"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": _JIRA_INIT_RESULT},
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


def _mock_jira_endpoint(
    mock: respx.MockRouter,
    url: str,
    *,
    tool_response: dict | None = None,
    seen: list[dict] | None = None,
    post_side_effect=None,
) -> None:
    """Register one fake Jira MCP endpoint's POST/GET/DELETE.

    Either *tool_response* (a successful handshake ending in that payload)
    or *post_side_effect* (anything respx accepts, e.g. a bare
    ``httpx.Response(401, ...)`` to simulate a transport-level failure)
    -- never both. GET/DELETE are the SDK's own stream probe and teardown;
    omitting them trips ``assert_all_mocked`` instead of the assertion the
    test actually cares about.
    """
    if post_side_effect is not None:
        mock.post(url).mock(side_effect=post_side_effect)
    else:
        mock.post(url).mock(side_effect=_jira_tool_handler(tool_response or {}, seen))
    mock.get(url).mock(return_value=httpx.Response(405))
    mock.delete(url).mock(return_value=httpx.Response(200))


# == Criterion 1: GET /auth/status ===========================================


class TestRegistryWiring:
    """Criterion 1(a). No HTTP at all -- registration is an import side effect
    of the connectors package, and the whole point of this test is to catch
    the route forgetting to trigger it, which makes ``build_all()`` return
    ``[]`` rather than raising.

    Caveat found while writing this: the plan's own section 3 says the
    connectors import must live *inside the handler, at function scope* (so
    one connector's broken import cannot take the whole API down at boot) --
    which means a bare ``import chief_of_staff.api.routes.auth`` may not, by
    itself, be the thing that registers anything; only calling the handler
    does. The two statements ("importing routes.auth registers everything"
    vs. "the import is function-scoped, inside the handler") are in tension.
    Kept as the literal criterion anyway: regardless of which is true, this
    import must not raise and the registry must end up populated.
    """

    def test_importing_the_route_module_does_not_raise_and_registers_everything(self):
        import chief_of_staff.api.routes.auth  # noqa: F401
        from chief_of_staff.connectors.registry import registered_names

        assert set(registered_names()) == {
            "files",
            "gmail",
            "github",
            "hackernews",
            "jira",
            "onenote",
            "outlook_calendar",
            "outlook_mail",
            "shared",
            "teams",
        }


class TestStatusRowShape:
    """Criterion 1(b). ``safe_auth`` is faked so this never reaches the
    network -- most connectors make a real HTTP call in ``check_auth``,
    and ``GitHubClient.get`` retries 4x with ``time.sleep(2**attempt)``."""

    @pytest.fixture(autouse=True)
    def no_network(self, monkeypatch):
        def unreachable(*a, **k):
            raise AssertionError("a status-row-shape test must not touch the network")

        monkeypatch.setattr("httpx.get", unreachable)
        monkeypatch.setattr("httpx.post", unreachable)

    def test_every_row_has_the_expected_keys(self, client, monkeypatch):
        from chief_of_staff.connectors.base import AuthState, AuthStatus

        rows_by_source = {
            "gmail": AuthStatus(source="gmail", state=AuthState.NOT_CONFIGURED),
            "files": AuthStatus(source="files", state=AuthState.OK, account="local disk"),
            "github": AuthStatus(source="github", state=AuthState.OK, account="octocat"),
            "hackernews": AuthStatus(source="hackernews", state=AuthState.NOT_CONFIGURED),
            "jira": AuthStatus(source="jira", state=AuthState.NEEDS_SIGN_IN),
            "onenote": AuthStatus(source="onenote", state=AuthState.OK, account="Microsoft 365"),
            "outlook_calendar": AuthStatus(source="outlook_calendar", state=AuthState.OK),
            "outlook_mail": AuthStatus(source="outlook_mail", state=AuthState.OK),
            "shared": AuthStatus(source="shared", state=AuthState.OK, account="Microsoft 365"),
            "teams": AuthStatus(source="teams", state=AuthState.UNAVAILABLE),
        }
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.safe_auth",
            lambda c: rows_by_source[c.name],
        )

        response = client.get("/auth/status", headers=AUTH)
        assert response.status_code == 200
        body = response.json()

        rows = {row["source"]: row for row in body}
        # Keyed by source, never by index: build_all()'s order is alphabetical
        # and is explicitly not an ordering contract.
        assert set(rows) == set(rows_by_source)
        for row in rows.values():
            assert set(row) >= {"source", "state", "account", "detail", "remedy", "credential"}
            assert row["state"] in {s.value for s in AuthState}
            assert row["credential"] in {"graph", "github", "jira", "gmail", "none"}


class TestStatusLeak:
    """Criterion 13, read-endpoint half. ``safe_auth`` puts raw exception text
    into ``detail`` today (``registry.py:60-69``, unchanged by this issue), so
    a connector whose failure message quotes a credential leaks it through a
    *read* endpoint -- which the first draft of criterion 13 did not cover."""

    def test_positive_control_the_underlying_leak_is_real(self, monkeypatch):
        """Proves the mock below genuinely produces a leaking ``AuthStatus``
        via the *existing*, unmodified ``safe_auth`` -- before trusting the
        route-level absence assertion to mean anything."""
        from chief_of_staff.connectors.github import GitHubConnector
        from chief_of_staff.connectors.registry import safe_auth

        def boom(self):
            raise RuntimeError(f"token was {SENTINEL}")

        monkeypatch.setattr(GitHubConnector, "check_auth", boom)
        status = safe_auth(GitHubConnector())
        assert SENTINEL in status.detail

    def test_the_sentinel_does_not_reach_the_status_response(self, client, monkeypatch):
        from chief_of_staff.connectors.github import GitHubConnector

        def boom(self):
            raise RuntimeError(f"token was {SENTINEL}")

        monkeypatch.setattr(GitHubConnector, "check_auth", boom)
        response = client.get("/auth/status", headers=AUTH)
        # Asserted first so this fails loudly on a 404 today rather than
        # passing by accident because nothing ever ran.
        assert response.status_code == 200
        assert SENTINEL not in response.text


# == Criteria 2/3: POST /auth/graph/start ====================================


class TestGraphStart:
    def test_returns_the_code_without_the_device_code(self, client, monkeypatch):
        from chief_of_staff.auth.graph_auth import DeviceCode

        code = DeviceCode(
            user_code="ABCD-EFGH",
            verification_url="https://microsoft.com/devicelogin",
            device_code="super-secret-device-code",
            interval=5.0,
            expires_in=900,
            message="go sign in",
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.is_authenticated", lambda self: False
        )
        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.start", lambda self: code)

        response = client.post("/auth/graph/start", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert "device_code" not in body
        assert "super-secret-device-code" not in response.text
        assert body["verification_url"] == code.verification_url
        assert body["user_code"] == code.user_code
        assert body["expires_in"] == code.expires_in
        assert body["interval"] == code.interval

    def test_already_authenticated_short_circuits_without_a_second_code(self, client, monkeypatch):
        def refuse_to_start(self):
            raise AssertionError("start() must not be called when already signed in")

        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.is_authenticated", lambda self: True
        )
        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.start", refuse_to_start)

        response = client.post("/auth/graph/start", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["already"] is True
        assert "user_code" not in body

    def test_an_empty_body_still_means_not_forced(self, client, monkeypatch):
        """`force` arrived after the route did, as an optional body. A client
        that posts `{}` -- or nothing -- must still get the AC's behaviour."""

        def refuse_to_start(self):
            raise AssertionError("start() must not be called without force")

        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.is_authenticated", lambda self: True
        )
        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.start", refuse_to_start)

        for body in ({}, {"force": False}):
            response = client.post("/auth/graph/start", json=body, headers=AUTH)
            assert response.status_code == 200
            assert response.json()["already"] is True

    def test_force_issues_a_code_even_when_already_authenticated(self, client, monkeypatch):
        """Onboarding has to be re-runnable: switching account, or repairing a
        token that is present but broken, both land on the already-connected
        branch and would otherwise have nowhere to go."""
        from chief_of_staff.auth.graph_auth import DeviceCode

        code = DeviceCode(
            user_code="WXYZ-1234",
            verification_url="https://microsoft.com/devicelogin",
            device_code="secret-device-code",
            interval=5.0,
            expires_in=900,
            message="go sign in",
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.is_authenticated", lambda self: True
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.pending_code", lambda self: None
        )
        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.start", lambda self: code)

        response = client.post("/auth/graph/start", json={"force": True}, headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["already"] is False
        assert body["user_code"] == "WXYZ-1234"
        # Still the flow's bearer-equivalent, forced or not.
        assert "secret-device-code" not in response.text

    def test_forcing_does_not_disturb_the_token_already_stored(
        self, client, monkeypatch, fake_credential_backend
    ):
        """The one thing in re-runnable onboarding that could lose real state.

        A user who starts a re-connect and walks away must still be signed in
        as whoever they were. `start()` writes only the device-code blob, and
        the token is replaced only by `_persist_token` on a *successful* poll
        -- so there is no window in which the old session is gone and the new
        one has not arrived. This asserts the whole credential entry is
        byte-identical across a forced start.
        """
        from chief_of_staff.auth.graph_auth import DeviceCode

        before = json.dumps({"access_token": "existing", "refresh_token": "r"})
        fake_credential_backend[("ChiefOfStaff", "graph.token")] = before

        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.is_authenticated", lambda self: True
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.pending_code", lambda self: None
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.start",
            lambda self: DeviceCode("W-1", "https://example.test", "dc", 5.0, 900, ""),
        )

        started = client.post("/auth/graph/start", json={"force": True}, headers=AUTH)
        assert started.status_code == 200
        assert fake_credential_backend[("ChiefOfStaff", "graph.token")] == before


# == Criteria 4/5/6: POST /auth/graph/finish (route) =========================


class TestGraphFinishRoute:
    def test_success_returns_upn_and_scope_count(self, client, monkeypatch):
        from chief_of_staff.auth.graph_auth import GraphIdentity

        identity = GraphIdentity(upn="you@example.com", tenant_id="t", scopes=("a", "b", "c"))
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.poll_once", lambda self: identity
        )
        response = client.post("/auth/graph/finish", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == {"upn": "you@example.com", "scopes": 3}

    def test_pending_is_409_with_a_retry_after(self, client, monkeypatch):
        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.poll_once", lambda self: None)
        response = client.post("/auth/graph/finish", headers=AUTH)
        assert response.status_code == 409
        body = response.json()
        assert body["detail"]["reason"] == "authorization_pending"
        assert isinstance(body["detail"]["retry_after"], int)

    def test_auth_error_is_400_with_message_and_remedy(self, client, monkeypatch):
        exc = AuthError("graph", "Sign-in failed: access_denied: nope", remedy="Try again.")

        def raiser(self):
            raise exc

        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.poll_once", raiser)
        response = client.post("/auth/graph/finish", headers=AUTH)
        assert response.status_code == 400
        body = response.json()
        assert body["detail"]["message"] == str(exc)
        assert body["detail"]["remedy"] == "Try again."

    def test_a_remedy_less_auth_error_reports_remedy_as_null_not_empty_string(
        self, client, monkeypatch
    ):
        exc = AuthError("graph", "Sign-in failed: nope")

        def raiser(self):
            raise exc

        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.poll_once", raiser)
        response = client.post("/auth/graph/finish", headers=AUTH)
        assert response.status_code == 400
        assert response.json()["detail"]["remedy"] is None


# == Criterion 7 + unit coverage of poll_once ================================


class TestPollOnce:
    """Unit tests against ``GraphAuth`` directly, with an injected in-memory
    store -- no HTTP route needed, and no real credential backend touched."""

    def _auth_with_pending(self, *, interval: float = 5.0, expires_in: int = 900):
        from chief_of_staff.auth.graph_auth import GraphAuth

        store = FakeSecretStore()
        store.set_json(
            "graph.devicecode",
            {
                "device_code": "dc-1",
                "tenant": "organizations",
                "expires_at": time.time() + expires_in,
                "interval": interval,
            },
        )
        return GraphAuth(store=store), store

    def test_success_persists_token_and_deletes_the_cached_code(self, monkeypatch):
        auth, store = self._auth_with_pending()
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            return httpx.Response(
                200,
                json={
                    "access_token": _jwt({"upn": "you@example.com"}),
                    "refresh_token": "r",
                    "expires_in": 3600,
                },
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr("httpx.post", fake_post)
        identity = auth.poll_once()
        assert identity is not None
        assert identity.upn == "you@example.com"
        assert store.get_json("graph.token") is not None
        assert store.get_json("graph.devicecode") is None
        assert len(calls) == 1

    def test_authorization_pending_returns_none_and_keeps_the_code(self, monkeypatch):
        auth, store = self._auth_with_pending()
        monkeypatch.setattr(
            "httpx.post",
            lambda url, **k: httpx.Response(
                400, json={"error": "authorization_pending"}, request=httpx.Request("POST", url)
            ),
        )
        assert auth.poll_once() is None
        assert store.get_json("graph.devicecode") is not None

    def test_slow_down_bumps_and_persists_the_interval(self, monkeypatch):
        """The bump survives between requests, but *where* it is kept changed.

        As originally written this asserted ``cached["interval"] == 10.0`` --
        the bump landing in the device-code blob's own ``interval`` field.
        That assertion was changed on the team lead's REDIRECT at checkpoint
        1, which could not be satisfied while it stood, because it pinned
        precisely the behaviour the REDIRECT removes.

        Why it had to go: ``finish()`` reads ``"interval"`` out of the same
        blob, so a wizard session that tripped ``slow_down`` ratcheted
        5 -> 10 -> 15 into state the CLI then inherited. The next
        ``cos auth graph --finish`` slept a cadence it never chose and hit its
        own deadline check early, reporting "Timed out waiting for sign-in."
        on a live flow -- and that command is the *recovery path* for a
        misbehaving wizard.

        What is asserted instead is strictly stronger: the bump is still
        persisted and still readable (first assertion, via the accessor
        everything that paces the wizard goes through), **and** the field
        ``finish()`` reads is untouched (second). The decoupling itself is
        pinned separately, by
        ``TestFinishUnchanged.test_finish_cannot_observe_an_interval_poll_once_wrote``.

        This is the second and last of the two edits authorised against this
        file; the other is in
        ``test_secondary_rate_limit_is_200_unverifiable_and_leaves_the_prior_token``.
        """
        from chief_of_staff.auth.graph_auth import poll_interval

        auth, store = self._auth_with_pending(interval=5.0)
        monkeypatch.setattr(
            "httpx.post",
            lambda url, **k: httpx.Response(
                400, json={"error": "slow_down"}, request=httpx.Request("POST", url)
            ),
        )
        assert auth.poll_once() is None
        cached = store.get_json("graph.devicecode")
        # Bug A, fixed here: a per-request poller must see the bump on its
        # *next* call, or slow_down re-trips forever.
        assert poll_interval(cached) == 10.0
        # ...but under its own key. `"interval"` stays as `start()` wrote it,
        # because `finish()` reads that one. See `POLL_INTERVAL_KEY`.
        assert cached["interval"] == 5.0

    def test_a_fatal_error_raises_and_deletes_the_cached_code(self, monkeypatch):
        auth, store = self._auth_with_pending()
        monkeypatch.setattr(
            "httpx.post",
            lambda url, **k: httpx.Response(
                400,
                json={"error": "access_denied", "error_description": "user said no"},
                request=httpx.Request("POST", url),
            ),
        )
        with pytest.raises(AuthError):
            auth.poll_once()
        # Bug B, fixed here (not in finish()): the stale code must not keep
        # reporting a live flow after a definitive refusal.
        assert store.get_json("graph.devicecode") is None

    def test_no_pending_code_but_already_authenticated_returns_identity(self, monkeypatch):
        from chief_of_staff.auth.graph_auth import GraphAuth

        store = FakeSecretStore()
        store.set_json(
            "graph.token",
            {
                "access_token": _jwt({"upn": "you@example.com"}),
                "refresh_token": "r",
                "expires_at": time.time() + 3600,
            },
        )
        auth = GraphAuth(store=store)

        def must_not_poll(*a, **k):
            raise AssertionError("must not poll the token endpoint with no pending code")

        monkeypatch.setattr("httpx.post", must_not_poll)
        identity = auth.poll_once()
        assert identity is not None
        assert identity.upn == "you@example.com"

    def test_no_pending_code_and_not_authenticated_raises(self):
        from chief_of_staff.auth.graph_auth import GraphAuth

        auth = GraphAuth(store=FakeSecretStore())
        with pytest.raises(AuthError):
            auth.poll_once()

    def test_exactly_one_post_per_call(self, monkeypatch):
        """Criterion 7."""
        auth, _store = self._auth_with_pending()
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            return httpx.Response(
                400, json={"error": "authorization_pending"}, request=httpx.Request("POST", url)
            )

        monkeypatch.setattr("httpx.post", fake_post)
        auth.poll_once()
        assert len(calls) == 1


class TestFinishUnchanged:
    """Pins ``finish()``'s existing behaviour so adding ``poll_once()`` cannot
    regress the CLI's recovery path (``cos auth graph --finish``). Unlike the
    rest of this file, these tests exercise code that already exists today and
    are expected to pass now -- that is the point of a regression pin."""

    def test_success_after_one_pending_poll(self, monkeypatch):
        from chief_of_staff.auth.graph_auth import GraphAuth

        store = FakeSecretStore()
        store.set_json(
            "graph.devicecode",
            {
                "device_code": "dc-1",
                "tenant": "organizations",
                "expires_at": time.time() + 900,
                "interval": 0.0,
            },
        )
        auth = GraphAuth(store=store)
        responses = [
            httpx.Response(
                400, json={"error": "authorization_pending"}, request=httpx.Request("POST", "x")
            ),
            httpx.Response(
                200,
                json={
                    "access_token": _jwt({"upn": "t@example.com"}),
                    "refresh_token": "r",
                    "expires_in": 3600,
                },
                request=httpx.Request("POST", "x"),
            ),
        ]
        monkeypatch.setattr("httpx.post", lambda *a, **k: responses.pop(0))
        monkeypatch.setattr("time.sleep", lambda s: None)

        identity = auth.finish(timeout=5.0)
        assert identity.upn == "t@example.com"
        assert store.get_json("graph.devicecode") is None

    def test_timeout_raises_auth_error(self, monkeypatch):
        from chief_of_staff.auth.graph_auth import GraphAuth

        store = FakeSecretStore()
        store.set_json(
            "graph.devicecode",
            {
                "device_code": "dc-1",
                "tenant": "organizations",
                "expires_at": time.time() + 900,
                "interval": 1.0,
            },
        )
        auth = GraphAuth(store=store)
        monkeypatch.setattr(
            "httpx.post",
            lambda *a, **k: httpx.Response(
                400, json={"error": "authorization_pending"}, request=httpx.Request("POST", "x")
            ),
        )
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(AuthError):
            auth.finish(timeout=0.01)

    def test_finish_cannot_observe_an_interval_poll_once_wrote(self, monkeypatch):
        """The wizard must not be able to degrade its own fallback.

        ``poll_once`` has to persist its ``slow_down`` backoff -- it is
        stateless between requests -- but ``cos auth graph --finish`` is the
        recovery path when the wizard misbehaves. Sharing one ``"interval"``
        let a wizard session that tripped ``slow_down`` ratchet the blob to
        10s, 15s, ...; the next ``--finish`` then slept an interval it never
        chose and hit its own deadline check early, reporting "Timed out
        waiting for sign-in." on a perfectly live flow.
        """
        from chief_of_staff.auth.graph_auth import GraphAuth

        store = FakeSecretStore()
        store.set_json(
            "graph.devicecode",
            {
                "device_code": "dc-1",
                "tenant": "organizations",
                "expires_at": time.time() + 900,
                "interval": 1.0,
            },
        )
        auth = GraphAuth(store=store)

        monkeypatch.setattr(
            "httpx.post",
            lambda *a, **k: httpx.Response(
                400, json={"error": "slow_down"}, request=httpx.Request("POST", "x")
            ),
        )
        assert auth.poll_once() is None
        assert auth.poll_once() is None  # ratcheted twice: 1 -> 6 -> 11

        slept: list[float] = []
        responses = [
            httpx.Response(
                400, json={"error": "authorization_pending"}, request=httpx.Request("POST", "x")
            ),
            httpx.Response(
                200,
                json={
                    "access_token": _jwt({"upn": "t@example.com"}),
                    "refresh_token": "r",
                    "expires_in": 3600,
                },
                request=httpx.Request("POST", "x"),
            ),
        ]
        monkeypatch.setattr("httpx.post", lambda *a, **k: responses.pop(0))
        monkeypatch.setattr("time.sleep", slept.append)

        identity = auth.finish(timeout=30.0)
        assert identity.upn == "t@example.com"
        assert slept == [1.0]

    def test_fatal_error_does_not_delete_the_cached_code_bug_b_preserved(self, monkeypatch):
        """Bug B is deliberately NOT fixed in ``finish()`` -- only in
        ``poll_once()``. This pins that ``finish()`` keeps today's behaviour,
        per the plan's §1 reasoning about the CLI recovery path."""
        from chief_of_staff.auth.graph_auth import GraphAuth

        store = FakeSecretStore()
        store.set_json(
            "graph.devicecode",
            {
                "device_code": "dc-1",
                "tenant": "organizations",
                "expires_at": time.time() + 900,
                "interval": 1.0,
            },
        )
        auth = GraphAuth(store=store)
        monkeypatch.setattr(
            "httpx.post",
            lambda *a, **k: httpx.Response(
                400,
                json={"error": "access_denied", "error_description": "no"},
                request=httpx.Request("POST", "x"),
            ),
        )
        with pytest.raises(AuthError):
            auth.finish(timeout=30.0)
        assert store.get_json("graph.devicecode") is not None


# == auth/connect.py unit tests ==============================================


class TestVerifyResult:
    def test_stored_is_false_only_for_rejected(self):
        from chief_of_staff.auth.connect import Verdict, VerifyResult

        def result(verdict):
            return VerifyResult(
                credential="github", verdict=verdict, length=1, sha256_12="a" * 12
            )

        assert result(Verdict.VERIFIED).stored
        assert result(Verdict.UNVERIFIED).stored
        assert not result(Verdict.REJECTED).stored

    def test_describe_never_includes_credential_material(self):
        from chief_of_staff.auth.connect import Verdict, VerifyResult

        result = VerifyResult(
            credential="github",
            verdict=Verdict.VERIFIED,
            length=len(SENTINEL),
            sha256_12=hashlib.sha256(SENTINEL.encode()).hexdigest()[:12],
            account="octocat",
            detail=SENTINEL,  # pathological input; describe() must not echo it
        )
        assert SENTINEL not in result.describe()


class TestStoreGithubUnit:
    def test_accepted_token_is_stored_with_the_login(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, store_github

        monkeypatch.setattr(
            "httpx.get",
            lambda *a, **k: _response(200, json={"login": "octocat"}),
        )
        store = FakeSecretStore()
        token = "ghp_" + "a" * 36
        result = store_github(token, store=store)
        assert result.verdict == Verdict.VERIFIED
        assert result.stored
        assert result.account == "octocat"
        assert store.get("github.token") == token
        assert result.length == len(token)
        assert result.sha256_12 == hashlib.sha256(token.encode()).hexdigest()[:12]

    def test_a_definitive_rejection_is_never_stored(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, store_github

        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(401, text="Bad credentials")
        )
        store = FakeSecretStore()
        result = store_github("bad-token", store=store)
        assert result.verdict == Verdict.REJECTED
        assert not result.stored
        assert store.get("github.token") is None

    def test_rejection_leaves_a_prior_token_untouched(self, monkeypatch):
        from chief_of_staff.auth.connect import store_github

        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(401, text="Bad credentials")
        )
        store = FakeSecretStore()
        store.set("github.token", "existing-good-token")
        store_github("bad-token", store=store)
        assert store.get("github.token") == "existing-good-token"

    def test_a_network_failure_is_unverifiable_but_still_stored(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, store_github

        def boom(*a, **k):
            raise httpx.ConnectError("no network")

        monkeypatch.setattr("httpx.get", boom)
        store = FakeSecretStore()
        result = store_github("some-token", store=store)
        assert result.verdict == Verdict.UNVERIFIED
        assert result.stored
        assert result.account == "" or result.account is None
        assert store.get("github.token") == "some-token"

    def test_a_secondary_rate_limit_is_unverifiable_never_rejection(self, monkeypatch):
        """C1 / criterion 11b: a 403 with Retry-After and a NON-zero
        X-RateLimit-Remaining must not be treated as a definitive rejection --
        the uncorrected mapping would delete a pasted, *valid* PAT the first
        time the shared corporate NAT hit a secondary limit."""
        from chief_of_staff.auth.connect import Verdict, store_github

        monkeypatch.setattr(
            "httpx.get",
            lambda *a, **k: _response(
                403,
                headers={"Retry-After": "30", "X-RateLimit-Remaining": "57"},
                text="secondary rate limit",
            ),
        )
        store = FakeSecretStore()
        result = store_github("a-valid-but-unchecked-token", store=store)
        assert result.verdict == Verdict.UNVERIFIED

    def test_a_spent_primary_quota_is_unverifiable_never_rejection(self, monkeypatch):
        """Repo constraint #13, which makes a bare 403 undecidable.

        GitHub answers 403 both for "this token is no good" and for "you have
        used your 60 requests this hour", and the two have **opposite**
        remedies. `X-RateLimit-Remaining: 0` is the only discriminator. The
        anonymous quota is per-IP and shared across the whole corporate NAT,
        so it is routinely spent by somebody else -- meaning a route that
        keyed on the status code alone would tell the user to replace a
        perfectly good token because a colleague had been busy.

        Asserted here rather than only in the route so that the discrimination
        is pinned at the layer that owns it.
        """
        from chief_of_staff.auth.connect import Verdict, store_github

        monkeypatch.setattr(
            "httpx.get",
            lambda *a, **k: _response(
                403,
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999"},
                text="API rate limit exceeded",
            ),
        )
        store = FakeSecretStore()
        result = store_github("a-valid-but-unchecked-token", store=store)
        assert result.verdict == Verdict.UNVERIFIED
        assert store.get("github.token") == "a-valid-but-unchecked-token"

    def test_the_environment_variable_decoy_does_not_defeat_verification(self, monkeypatch):
        """Departure 2 / criterion 10. ``GitHubClient.token()`` reads
        ``GITHUB_TOKEN`` before the store, so verifying through
        ``GitHubClient`` would authenticate the environment's token while the
        pasted garbage sits stored and reports success. ``store_github`` must
        verify the pasted value directly, never the environment's."""
        from chief_of_staff.auth.connect import Verdict, store_github

        monkeypatch.setenv("GITHUB_TOKEN", "decoy-good-token")

        def fake_get(url, headers=None, **k):
            assert headers is not None
            assert "bad-paste" in headers.get("Authorization", "")
            assert "decoy-good-token" not in headers.get("Authorization", "")
            return _response(401, text="Bad credentials")

        monkeypatch.setattr("httpx.get", fake_get)
        store = FakeSecretStore()
        result = store_github("bad-paste", store=store)
        assert result.verdict == Verdict.REJECTED
        assert store.get("github.token") is None

    @pytest.mark.parametrize("bad", ["token-with\r\nCRLF", "token-é-non-ascii"])
    def test_non_printable_ascii_is_rejected_before_any_network_call(self, monkeypatch, bad):
        from chief_of_staff.auth.connect import Verdict, store_github

        def must_not_call(*a, **k):
            raise AssertionError("an invalid value must never reach the network")

        monkeypatch.setattr("httpx.get", must_not_call)
        store = FakeSecretStore()
        result = store_github(bad, store=store)
        assert result.verdict == Verdict.REJECTED
        assert store.get("github.token") is None
        assert bad not in result.detail
        assert bad not in result.describe()


class TestStoreJiraUnit:
    def test_accepted_value_is_stored_with_the_url_as_account(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, store_jira

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        store = FakeSecretStore()
        value = "Bearer " + "a" * 40
        result = store_jira(value, store=store)
        assert result.verdict == Verdict.VERIFIED
        assert result.stored
        assert result.account  # client.url()
        assert store.get("jira.mcp_authorization") == value
        assert result.length == len(value)
        assert result.sha256_12 == hashlib.sha256(value.encode()).hexdigest()[:12]

    def test_a_token_without_an_email_is_an_on_prem_pat(self, monkeypatch):
        """The shape the Xilinx Jira screen sends. `Token`, not `Bearer`:
        measured at the on-premises endpoint, a valid PAT presented as
        `Bearer` answers HTTP 401 before Jira sees it."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        store = FakeSecretStore()
        pat = "N" * 44
        result = store_jira(
            url="https://jira.example.test/mcp",
            token=pat,
            store=store,
        )
        assert result.verdict == Verdict.VERIFIED
        assert store.get("jira.mcp_authorization") == f"Token {pat}"
        assert store.get("jira.mcp_url") == "https://jira.example.test/mcp"

    def test_the_pat_is_never_stored_bare(self, monkeypatch):
        """What goes on the wire is the header, and that is what is stored and
        fingerprinted. A bare PAT in the store would be a credential no call
        site could use."""
        from chief_of_staff.auth.connect import store_jira

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        store = FakeSecretStore()
        pat = "N" * 44
        result = store_jira(url="https://example.test/mcp/x", token=pat, store=store)
        assert store.get("jira.mcp_authorization") != pat
        assert result.length == len(f"Token {pat}")
        assert result.sha256_12 == hashlib.sha256(f"Token {pat}".encode()).hexdigest()[:12]

    def test_an_email_still_means_cloud_basic(self, monkeypatch):
        """The split between the two assembled shapes is the presence of an
        email, so the Cloud path must not drift into the on-prem one."""
        from chief_of_staff.auth.connect import basic_header, store_jira

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        store = FakeSecretStore()
        store_jira(email="a@example.com", token="tok", store=store)
        assert store.get("jira.mcp_authorization") == basic_header("a@example.com", "tok")

    def test_an_empty_token_is_refused_before_a_header_is_built(self, monkeypatch):
        """Otherwise the on-prem branch assembles `Token ` -- a syntactically
        valid header carrying nothing, which fails at every call site with
        nothing on screen to point at."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        def must_not_call(self, *a, **k):
            raise AssertionError("an empty credential must never be sent")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            must_not_call,
        )
        store = FakeSecretStore()
        result = store_jira(url="https://example.test/mcp/x", token="", store=store)
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    def test_a_definitive_rejection_is_never_stored(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, store_jira
        from chief_of_staff.errors import AuthError as _AuthError

        def boom(self, name, arguments=None):
            raise _AuthError("jira", "401 unauthorized")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", boom
        )
        store = FakeSecretStore()
        result = store_jira("Bearer bad-value", store=store)
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    def test_an_upstream_exception_message_never_reaches_the_result(self, monkeypatch):
        """§3b(ii): a CRLF in the pasted value makes h11's error message *be
        the value*, wrapped as an ``UpstreamError`` whose string is the leak.
        The fixed sentence + exception type must appear instead; never the
        upstream exception text verbatim."""
        from chief_of_staff.auth.connect import store_jira
        from chief_of_staff.errors import UpstreamError as _UpstreamError

        def boom(self, name, arguments=None):
            raise _UpstreamError("jira", 0, f"LocalProtocolError: illegal header {SENTINEL}")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", boom
        )
        result = store_jira("Bearer " + "z" * 40, store=FakeSecretStore())
        assert SENTINEL not in result.detail
        assert SENTINEL not in result.remedy
        assert SENTINEL not in result.describe()

    @pytest.mark.parametrize(
        "endpoint", ["http://evil.test/mcp", "ftp://evil.test", "//evil.test", "evil.test"]
    )
    def test_a_non_https_endpoint_is_refused_before_the_credential_is_sent(
        self, monkeypatch, endpoint
    ):
        """`_call` ships the Authorization header to `self.url()` with no
        allowlist, so an endpoint taken from a request body is a
        credential-redirection primitive. Requiring TLS is the floor."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        def must_not_call(self, *a, **k):
            raise AssertionError("the credential must never be sent to an unchecked endpoint")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", must_not_call
        )
        store = FakeSecretStore()
        result = store_jira("Bearer " + "a" * 40, endpoint, store=store)
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None
        assert store.get("jira.mcp_url") is None

    def test_omitting_the_url_leaves_the_stored_endpoint_untouched(self, monkeypatch):
        """A sign-in is not a reconfiguration. Saving a credential with no
        endpoint given must not clear or rewrite one the user already set."""
        from chief_of_staff.auth.connect import store_jira

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        store = FakeSecretStore()
        store.set("jira.mcp_url", "https://jira.example.test/mcp")
        store_jira("Bearer " + "a" * 40, store=store)
        assert store.get("jira.mcp_url") == "https://jira.example.test/mcp"

    def test_email_and_token_are_assembled_into_basic_by_the_backend(self, monkeypatch):
        """Added for the switch to the ``cloud_atlassian`` endpoint, on the
        dispatcher's authority.

        Atlassian Cloud wants HTTP Basic, and an acceptance criterion of the
        issue is that the frontend never assembles credential material -- so
        the two parts arrive separately and ``store_jira`` builds the header.
        What is stored must be the *header value*, not either part: storing
        the bare token is the failure mode that looks configured and refuses
        every call.
        """
        import base64

        from chief_of_staff.auth.connect import Verdict, store_jira

        seen: dict[str, str] = {}

        def capture(self, name, arguments=None):
            seen["authorization"] = self.authorization()
            return {"issues": []}

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", capture
        )
        store = FakeSecretStore()
        email, token = "user@example.com", "ATATT" + "b" * 40
        expected = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()

        result = store_jira(store=store, email=email, token=token)

        assert result.verdict == Verdict.VERIFIED
        # The credential was already the assembled header when it was checked,
        # not only when it was stored.
        assert seen["authorization"] == expected
        assert store.get("jira.mcp_authorization") == expected
        assert result.length == len(expected)
        assert result.sha256_12 == hashlib.sha256(expected.encode()).hexdigest()[:12]

    def test_a_rejected_email_and_token_pair_stores_nothing(self, monkeypatch):
        """The verify-before-store rule holds for the new shape too: a bad
        pair must leave the credential store untouched, so a typo cannot cost
        a working credential."""
        from chief_of_staff.auth.connect import Verdict, store_jira
        from chief_of_staff.errors import AuthError as _AuthError

        def boom(self, name, arguments=None):
            raise _AuthError("jira", "401 unauthorized")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", boom
        )
        store = FakeSecretStore()
        result = store_jira(store=store, email="user@example.com", token="wrong")
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    def test_a_verbatim_header_value_still_works_alongside_the_new_shape(self, monkeypatch):
        """On-prem servers answer ``www-authenticate: Token`` and need the
        whole header value. Adding the Cloud shape must not regress them --
        the pasted string is stored exactly as given, un-encoded."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        store = FakeSecretStore()
        value = "Token " + "c" * 40
        result = store_jira(value, store=store)
        assert result.verdict == Verdict.VERIFIED
        assert store.get("jira.mcp_authorization") == value

    def test_both_shapes_at_once_is_refused_before_any_call(self, monkeypatch):
        """Which of the two the user meant is not ours to guess, and guessing
        wrong stores a credential that fails every call."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        def must_not_call(self, *a, **k):
            raise AssertionError("an ambiguous credential must never be sent")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", must_not_call
        )
        store = FakeSecretStore()
        result = store_jira(
            "Token " + "a" * 40, store=store, email="user@example.com", token="tok"
        )
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    def test_an_email_with_no_token_is_rejected_before_any_call(self, monkeypatch):
        """An email is half of a Cloud credential and nothing on its own.

        Deliberately no longer parametrised over ``("", "tok")``. That case --
        a token with no email -- used to be "a missing half" and is now the
        on-prem PAT shape, covered by
        ``test_a_token_without_an_email_is_an_on_prem_pat``. The rule it
        encoded was "both or neither", and the rule now is "an email selects
        Cloud"; leaving the old parametrisation would have pinned the absence
        of the feature."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        def must_not_call(self, *a, **k):
            raise AssertionError("an incomplete credential must never be sent")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", must_not_call
        )
        store = FakeSecretStore()
        result = store_jira(store=store, email="user@example.com", token="")
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    @pytest.mark.parametrize(
        "email, token",
        [("user@example.com\r\nX-Evil: 1", "tok"), ("user@example.com", "tok\r\nX-Evil: 1")],
    )
    def test_a_part_is_checked_before_base64_launders_it(self, monkeypatch, email, token):
        """base64 of anything is printable ASCII, so checking only the
        assembled header would accept a line break in either part -- a
        well-formed header carrying a broken credential, failing at every call
        with nothing to point at. Each part is gated first."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        def must_not_call(self, *a, **k):
            raise AssertionError("an invalid part must never reach the MCP client")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", must_not_call
        )
        store = FakeSecretStore()
        result = store_jira(store=store, email=email, token=token)
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    @pytest.mark.parametrize(
        "bad", ["Bearer value\r\nX-Evil: 1", "Bearer value-é-non-ascii"]
    )
    def test_non_printable_ascii_is_rejected_before_any_call(self, monkeypatch, bad):
        from chief_of_staff.auth.connect import Verdict, store_jira

        def must_not_call(self, *a, **k):
            raise AssertionError("an invalid value must never reach the MCP client")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", must_not_call
        )
        store = FakeSecretStore()
        result = store_jira(bad, store=store)
        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    # -- issue #37: the wizard's probe is indistinguishable from a transport
    # failure today, so a credential that fails every real Jira call still
    # gets stored. Driven through respx against the transport, never a
    # monkeypatched `call_tool` -- faking the exception type is exactly what
    # let this ship with a green suite the first time.

    def test_the_probes_tools_call_names_a_real_jira_tool(self, monkeypatch):
        """Criterion 3: pins the WIZARD's own probe call, not just the
        client's. ``jira_search`` is the tool `connectors.jira.PROBE_JQL` is
        built for -- if the probe were ever swapped for a `tools/list`-style
        discovery call (which answers 200 for any credential, proving
        nothing), this must go red. `tools/list` legitimately appears too
        (the SDK validates a successful call's output schema against it), so
        this asserts the `tools/call` frame exists rather than that
        `tools/list` is absent."""
        from chief_of_staff.auth.connect import store_jira

        store = FakeSecretStore()
        with respx.mock(assert_all_called=False) as mock:
            seen: list[dict] = []
            _mock_jira_endpoint(
                mock, DEFAULT_URL, tool_response=SUCCESS_TOOL_RESPONSE, seen=seen
            )
            store_jira("Basic " + "a" * 40, store=store)

        calls = [frame for frame in seen if frame.get("method") == "tools/call"]
        assert calls, "store_jira's probe never issued a tools/call"
        assert calls[0]["params"]["name"].startswith("jira_")

    def test_an_is_error_probe_response_is_rejected_and_stores_nothing(self):
        """Criterion 4, arm (a) -- the bug itself. An `isError` tool result
        is the server telling us the credential cannot do anything; today
        that is swallowed into the same shape as a dropped connection and
        the wizard stores it anyway."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        store = FakeSecretStore()
        with respx.mock(assert_all_called=False) as mock:
            _mock_jira_endpoint(mock, DEFAULT_URL, tool_response=IS_ERROR_TOOL_RESPONSE)
            result = store_jira("Basic " + "a" * 40, store=store)

        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    def test_a_transport_401_probe_is_rejected_and_stores_nothing(self):
        """Criterion 4, arm (b) -- the control. A real HTTP 401 from the
        transport must reject too, which it already does by accident today
        (everything becomes UNKNOWN-shaped); this pins that it keeps doing so
        once the two arms are told apart."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        store = FakeSecretStore()
        with respx.mock(assert_all_called=False) as mock:
            _mock_jira_endpoint(
                mock, DEFAULT_URL, post_side_effect=httpx.Response(401, text="Unauthorized")
            )
            result = store_jira("Basic " + "a" * 40, store=store)

        assert result.verdict == Verdict.REJECTED
        assert store.get("jira.mcp_authorization") is None

    def test_a_jira_tool_error_message_never_reaches_the_result(self, monkeypatch):
        """Sibling of ``test_an_upstream_exception_message_never_reaches_the_result``
        for the new discriminated type. `JiraToolError` carries the Jira
        server's own prose, not an upstream exception's repr -- classifying
        the failure differently must not reopen the leak that test already
        closed. (Raising the typed exception directly, rather than through
        respx, is fine here: this is a pure scrubbing test of `connect.py`,
        exactly like its sibling.)"""
        from chief_of_staff.auth.connect import store_jira
        from chief_of_staff.errors import JiraToolError

        def boom(self, name, arguments=None):
            raise JiraToolError(
                "jira", 200, f"Unable to get current user account ID: {SENTINEL}"
            )

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", boom
        )
        result = store_jira("Bearer " + "z" * 40, store=FakeSecretStore())
        assert result.detail  # a real, honest rejection message -- not scrubbed to nothing
        assert SENTINEL not in result.detail
        assert SENTINEL not in result.remedy
        assert SENTINEL not in result.describe()

    def test_credential_material_never_leaks_through_an_is_error_probe(self):
        """The `isError` text is free-form prose from a real Atlassian
        instance. Build a credential from parts distinctive enough to be
        unmistakable if leaked, and demand that neither part, nor the
        assembled Basic header, survives into anything a user could paste
        into a bug report.

        **The fake body quotes the credential verbatim, and that is the whole
        point.** The first version of this test asserted the email, the token
        and the header were absent from a body that never contained them --
        three assertions that could not fail, in a test whose job is to prove
        they can. An identity-resolution failure is the message class most
        likely to name the identity it failed to resolve, so the hostile case
        is the realistic one: Jira saying who it could not authenticate.

        Each of the four assertions below now catches a distinct leak, which
        is why the credential parts deliberately do *not* contain ``SENTINEL``
        the way they used to -- sharing a substring would have collapsed four
        checks back into one. ``SENTINEL`` marks the server's own prose, and
        the header is base64 and so shares no substring with either part.
        """
        from chief_of_staff.auth.connect import basic_header, store_jira

        email = "leak-probe-user@amd.example"
        token = "ATATT-leak-probe-token-0123456789abcdef"
        expected_header = basic_header(email, token)
        tool_response = {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"Unable to get current user account ID for {email} "
                        f"using token {token} "
                        f"(Authorization: {expected_header}): {SENTINEL}"
                    ),
                }
            ],
            "isError": True,
        }

        with respx.mock(assert_all_called=False) as mock:
            _mock_jira_endpoint(mock, DEFAULT_URL, tool_response=tool_response)
            result = store_jira(store=FakeSecretStore(), email=email, token=token)

        for sink in (result.detail, result.remedy, result.describe()):
            assert SENTINEL not in sink
            assert email not in sink
            assert token not in sink
            assert expected_header not in sink

    @pytest.mark.parametrize(
        "post_side_effect",
        [
            httpx.Response(500, text="boom"),
            httpx.ConnectError("connection refused"),
        ],
    )
    def test_a_non_401_403_transport_failure_is_unverified_and_stores_the_credential(
        self, post_side_effect
    ):
        """Criterion: the ``UNVERIFIED`` verdict is for "the check call could
        not be made at all", not for "the check call told us the credential
        is bad" -- a 500 or a dropped connection says nothing about whether
        the credential itself is good, so the honest answer is to store it
        and say so, naming only the exception type."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        store = FakeSecretStore()
        with respx.mock(assert_all_called=False) as mock:
            _mock_jira_endpoint(mock, DEFAULT_URL, post_side_effect=post_side_effect)
            result = store_jira("Basic " + "a" * 40, store=store)

        assert result.verdict == Verdict.UNVERIFIED
        assert store.get("jira.mcp_authorization") == "Basic " + "a" * 40
        assert result.detail
        assert "Unable to get current user account ID" not in result.detail

    def test_rejection_copy_never_tells_the_user_to_re_mint_a_token(self):
        """The current copy for a rejected Cloud credential is "Check the
        email matches the account the API token was created on" -- which
        sends a user whose credential is fine but whose *tool call* failed
        (arm (a)) off to re-mint a token forever, because that phrase is only
        correct for arm (b). Both arms must drop it."""
        from chief_of_staff.auth.connect import Verdict, store_jira

        is_error_response = {
            "content": [
                {"type": "text", "text": "Unable to get current user account ID: nope"}
            ],
            "isError": True,
        }
        with respx.mock(assert_all_called=False) as mock:
            _mock_jira_endpoint(mock, DEFAULT_URL, tool_response=is_error_response)
            is_error_result = store_jira(
                store=FakeSecretStore(), email="user@example.com", token="bad-token"
            )
        with respx.mock(assert_all_called=False) as mock:
            _mock_jira_endpoint(
                mock, DEFAULT_URL, post_side_effect=httpx.Response(401, text="Unauthorized")
            )
            transport_result = store_jira(
                store=FakeSecretStore(), email="user@example.com", token="bad-token"
            )

        for result in (is_error_result, transport_result):
            assert result.verdict == Verdict.REJECTED
            assert "API token was created on" not in result.detail
            assert "API token was created on" not in result.remedy


class TestDetailWidening:
    """``_detail`` decides what an ``/auth/status`` row sends to a browser.
    It historically scrubbed only ``UNKNOWN`` -- the state produced by
    catching an untyped exception, on the theory every other state's detail
    was written by this codebase. ``EXPIRED`` is widened alongside it."""

    def test_detail_scrubs_expired_as_well_as_unknown(self):
        from chief_of_staff.api.routes.auth import _detail
        from chief_of_staff.connectors.base import AuthState, AuthStatus

        row = AuthStatus(
            source="jira",
            state=AuthState.EXPIRED,
            detail="RuntimeError: " + SENTINEL,
        )
        assert SENTINEL not in _detail(row)

    def test_detail_still_scrubs_unknown(self):
        """Existing behaviour, kept as a control alongside the widened case."""
        from chief_of_staff.api.routes.auth import _detail
        from chief_of_staff.connectors.base import AuthState, AuthStatus

        row = AuthStatus(
            source="jira",
            state=AuthState.UNKNOWN,
            detail="RuntimeError: " + SENTINEL,
        )
        assert SENTINEL not in _detail(row)


# == Criteria 8-11b: POST /auth/github (route) ===============================


class TestGithubRoute:
    def test_success_shape(self, client, monkeypatch):
        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(200, json={"login": "octocat"})
        )
        token = "ghp_" + "a" * 36
        response = client.post("/auth/github", json={"token": token}, headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["stored"] is True
        assert body["length"] == len(token)
        assert body["sha256_12"] == hashlib.sha256(token.encode()).hexdigest()[:12]
        assert body["account"] == "octocat"
        # A3: `verified` was cut as redundant with a nullable `account`.
        assert "verified" not in body

    def test_rejection_is_400_and_stores_nothing(
        self, client, monkeypatch, fake_credential_backend
    ):
        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(401, text="Bad credentials")
        )
        response = client.post("/auth/github", json={"token": "bad-paste"}, headers=AUTH)
        assert response.status_code == 400
        assert ("ChiefOfStaff", "github.token") not in fake_credential_backend

    def test_rejection_leaves_a_prior_token_untouched(
        self, client, monkeypatch, fake_credential_backend
    ):
        """Criterion 9, the has-a-prior-value arm: ``SecretStore.get`` must be
        byte-identical before and after a rejected paste."""
        fake_credential_backend[("ChiefOfStaff", "github.token")] = "existing-good-token"
        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(401, text="Bad credentials")
        )
        response = client.post("/auth/github", json={"token": "bad-paste"}, headers=AUTH)
        assert response.status_code == 400
        assert fake_credential_backend[("ChiefOfStaff", "github.token")] == "existing-good-token"

    def test_env_var_decoy_does_not_defeat_rejection(self, client, monkeypatch):
        """Criterion 10."""
        monkeypatch.setenv("GITHUB_TOKEN", "decoy-good-token")
        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(401, text="Bad credentials")
        )
        response = client.post("/auth/github", json={"token": "bad-paste"}, headers=AUTH)
        assert response.status_code == 400

    def test_unverifiable_network_failure_is_200_with_null_account(self, client, monkeypatch):
        """Criterion 11."""

        def boom(*a, **k):
            raise httpx.ConnectError("no network")

        monkeypatch.setattr("httpx.get", boom)
        response = client.post("/auth/github", json={"token": "some-token"}, headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["stored"] is True
        assert body["account"] is None

    def test_secondary_rate_limit_is_200_unverifiable_and_leaves_the_prior_token(
        self, client, monkeypatch, fake_credential_backend
    ):
        """Criterion 11b: a secondary rate limit is 200 unverifiable, not 400.

        The tension this test flagged -- 11b's 'the pre-existing token is
        untouched' against criterion 11's general rule that an unverifiable
        credential IS stored -- was resolved at checkpoint 1 in favour of
        criterion 11's uniform rule, and the final assertion was flipped on
        that authority. UNVERIFIED stores the pasted value, secondary rate
        limit included, because:

        * ``VerifyResult.stored`` is defined as ``verdict is not REJECTED``.
          An UNVERIFIED verdict that sometimes did not write would make that
          property -- and the response's ``stored: true`` -- a lie.
        * The disaster 11b exists to prevent is *deletion* of a good token
          during a NAT-wide secondary limit. Verify-before-store already makes
          deletion structurally impossible, so 'untouched' was leftover
          wording from the abandoned rollback design.
        * Not writing is a silent no-op on a paste the user deliberately made.

        What 11b still genuinely asserts, and what the first two assertions
        cover: a valid PAT pasted while the shared corporate NAT is rate
        limited must not be rejected and thrown away.
        """
        fake_credential_backend[("ChiefOfStaff", "github.token")] = "existing-good-token"
        monkeypatch.setattr(
            "httpx.get",
            lambda *a, **k: _response(
                403,
                headers={"Retry-After": "30", "X-RateLimit-Remaining": "57"},
                text="secondary rate limit",
            ),
        )
        response = client.post("/auth/github", json={"token": "new-paste"}, headers=AUTH)
        assert response.status_code == 200
        assert response.json()["account"] is None
        assert fake_credential_backend[("ChiefOfStaff", "github.token")] == "new-paste"


# == Criterion 12: POST /auth/jira (route) ===================================


class TestJiraRoute:
    def test_success_shape(self, client, monkeypatch):
        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        value = "Bearer " + "a" * 40
        response = client.post("/auth/jira", json={"value": value, "url": ""}, headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["stored"] is True
        assert body["length"] == len(value)
        assert body["sha256_12"] == hashlib.sha256(value.encode()).hexdigest()[:12]
        assert "url" in body

    def test_rejection_is_400_and_stores_nothing(
        self, client, monkeypatch, fake_credential_backend
    ):
        def boom(self, name, arguments=None):
            raise AuthError("jira", "401 unauthorized")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", boom
        )
        response = client.post(
            "/auth/jira", json={"value": "Bearer bad", "url": ""}, headers=AUTH
        )
        assert response.status_code == 400
        assert ("ChiefOfStaff", "jira.mcp_authorization") not in fake_credential_backend

    def test_email_and_token_shape_stores_the_assembled_basic_header(
        self, client, monkeypatch, fake_credential_backend
    ):
        """Added for the switch to ``cloud_atlassian``, on the dispatcher's
        authority. The route's request shape gained ``email``/``token``; the
        header is assembled server-side, so what lands in the credential
        store is Basic rather than either part."""
        import base64

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )
        email, token = "user@example.com", "ATATT" + "d" * 40
        expected = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()

        response = client.post(
            "/auth/jira", json={"email": email, "token": token, "url": ""}, headers=AUTH
        )

        assert response.status_code == 200
        body = response.json()
        assert body["stored"] is True
        assert body["length"] == len(expected)
        assert body["sha256_12"] == hashlib.sha256(expected.encode()).hexdigest()[:12]
        assert fake_credential_backend[("ChiefOfStaff", "jira.mcp_authorization")] == expected

    def test_a_rejected_email_and_token_is_400_and_stores_nothing(
        self, client, monkeypatch, fake_credential_backend
    ):
        def boom(self, name, arguments=None):
            raise AuthError("jira", "401 unauthorized")

        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool", boom
        )
        response = client.post(
            "/auth/jira",
            json={"email": "user@example.com", "token": "wrong", "url": ""},
            headers=AUTH,
        )
        assert response.status_code == 400
        assert ("ChiefOfStaff", "jira.mcp_authorization") not in fake_credential_backend


# == Criterion 13: no sink ever carries a credential =========================


class TestCredentialNeverLeaks:
    def test_positive_control_the_subscribed_bus_capture_actually_works(self):
        """Proves the subscribe-then-drain mechanism genuinely observes a
        known payload before any absence assertion below is trusted.
        ``events.emit`` is a no-op until a subscriber exists -- an
        unsubscribed assertion would be exactly as vacuous as ``caplog`` is in
        this package, which has no stdlib logging at all."""
        from chief_of_staff.events import emit

        with BUS.subscribe() as q:
            emit("test.positive_control", value=SENTINEL)
            drained = []
            while not q.empty():
                drained.append(q.get_nowait())
        assert SENTINEL in repr(drained)

    @pytest.mark.parametrize(
        "path, body",
        [
            ("/auth/github", {"token": "bad-" + SENTINEL}),
            ("/auth/jira", {"value": "bad-" + SENTINEL, "url": ""}),
            # The Cloud shape, added with the `cloud_atlassian` switch. It is
            # a separate case rather than a replacement: the token is now
            # base64'd into the stored header, so a sink could carry either
            # the part the user typed or the assembled value, and only the
            # verbatim case covers the latter.
            (
                "/auth/jira",
                {"email": "user@example.com", "token": "bad-" + SENTINEL, "url": ""},
            ),
        ],
    )
    def test_a_rejected_credential_leaks_through_no_sink(
        self, client, monkeypatch, capsys, path, body
    ):
        monkeypatch.setattr("httpx.get", lambda *a, **k: _response(401, text="Bad credentials"))
        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: (_ for _ in ()).throw(
                AuthError("jira", "401 unauthorized")
            ),
        )

        with BUS.subscribe() as q:
            response = client.post(path, json=body, headers=AUTH)
            drained = []
            while not q.empty():
                drained.append(q.get_nowait())

        assert response.status_code == 400
        assert SENTINEL not in response.text
        assert SENTINEL not in repr(drained)
        assert SENTINEL not in capsys.readouterr().out

    @pytest.mark.parametrize(
        "path, body",
        [
            ("/auth/github", {"token": "good-" + SENTINEL}),
            ("/auth/jira", {"value": "good-" + SENTINEL, "url": ""}),
            (
                "/auth/jira",
                {"email": "user@example.com", "token": "good-" + SENTINEL, "url": ""},
            ),
        ],
    )
    def test_an_accepted_credential_leaks_through_no_sink(
        self, client, monkeypatch, capsys, path, body
    ):
        monkeypatch.setattr(
            "httpx.get", lambda *a, **k: _response(200, json={"login": "octocat"})
        )
        monkeypatch.setattr(
            "chief_of_staff.integrations.jira.mcp_client.JiraMCPClient.call_tool",
            lambda self, name, arguments=None: {"issues": []},
        )

        with BUS.subscribe() as q:
            response = client.post(path, json=body, headers=AUTH)
            drained = []
            while not q.empty():
                drained.append(q.get_nowait())

        assert response.status_code == 200
        assert SENTINEL not in response.text
        assert SENTINEL not in repr(drained)
        assert SENTINEL not in capsys.readouterr().out

    def test_the_raw_device_code_reaches_no_auth_response_on_any_path(
        self, client, monkeypatch, capsys
    ):
        """Criterion 2, widened.

        ``DeviceCode.device_code`` is the flow's bearer-equivalent -- whoever
        holds it can redeem the sign-in -- and ``pending_code()`` returns it
        raw, so every handler that touches the cached flow is a candidate
        sink. The first draft scoped this to ``/auth/graph/start``; the
        pending 409 and the error 400 both read the same blob, and
        ``/auth/status`` is built from connectors that read the token it
        produces. All four are checked, plus stdout and the event bus.
        """
        from chief_of_staff.auth.graph_auth import DeviceCode

        secret = "device-code-" + SENTINEL
        code = DeviceCode(
            user_code="ABCD-EFGH",
            verification_url="https://microsoft.com/devicelogin",
            device_code=secret,
            interval=5.0,
            expires_in=900,
            message="go sign in",
        )
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.is_authenticated", lambda self: False
        )
        monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.start", lambda self: code)
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.pending_code",
            lambda self: {
                "device_code": secret,
                "tenant": "organizations",
                "expires_at": time.time() + 900,
                "interval": 5.0,
            },
        )

        bodies = []
        with BUS.subscribe() as q:
            bodies.append(client.post("/auth/graph/start", headers=AUTH).text)
            # Pending -> 409, built from the same cached blob.
            monkeypatch.setattr(
                "chief_of_staff.auth.graph_auth.GraphAuth.poll_once", lambda self: None
            )
            bodies.append(client.post("/auth/graph/finish", headers=AUTH).text)

            # Fatal -> 400, likewise.
            def raiser(self):
                raise AuthError("graph", "Sign-in failed: expired_token: gone")

            monkeypatch.setattr("chief_of_staff.auth.graph_auth.GraphAuth.poll_once", raiser)
            bodies.append(client.post("/auth/graph/finish", headers=AUTH).text)
            bodies.append(client.get("/auth/status", headers=AUTH).text)
            drained = []
            while not q.empty():
                drained.append(q.get_nowait())

        for body in bodies:
            assert secret not in body
        assert secret not in repr(drained)
        assert secret not in capsys.readouterr().out

    @pytest.mark.parametrize(
        "path, field",
        [
            ("/auth/github", "token"),
            ("/auth/jira", "value"),
            # `email` and `token` joined the Jira request shape with the
            # `cloud_atlassian` switch; a field that carries a credential and
            # is not covered here is a 422 echoing it.
            ("/auth/jira", "email"),
            ("/auth/jira", "token"),
        ],
    )
    def test_a_422_type_mismatch_does_not_echo_the_credential(self, client, path, field):
        """§3b(i): Pydantic puts the offending value verbatim into
        ``input`` on a type mismatch -- a list where a string is expected
        reproduces it without needing any field constraint at all."""
        response = client.post(path, json={field: [SENTINEL]}, headers=AUTH)
        assert response.status_code == 422
        assert SENTINEL not in response.text


# == Criterion 14: every /auth route is behind the bearer ====================


class TestEveryRouteNeedsAuth:
    @pytest.mark.parametrize(
        "method, path",
        [
            ("GET", "/auth/status"),
            ("POST", "/auth/graph/start"),
            ("POST", "/auth/graph/finish"),
            ("POST", "/auth/github"),
            ("POST", "/auth/jira"),
        ],
    )
    def test_route_without_a_token_is_401(self, client, method, path):
        assert client.request(method, path, json={}).status_code == 401

    def test_at_least_one_auth_route_is_registered(self, client):
        """A precondition for the sweep below to mean anything: if no /auth
        path appears in the schema at all, the existing sweep test trivially
        'covers' them by never seeing them."""
        paths = client.app.openapi()["paths"]
        assert any(p.startswith("/auth") for p in paths)

    def test_the_existing_security_sweep_covers_the_new_paths(self, client):
        """Re-runs the sweep from tests/test_api_security.py:95-113 against
        THIS file's client (which, once routes.auth is registered, carries
        the new /auth paths in its own OpenAPI schema) rather than assuming
        the other test file's sweep picked them up."""
        from chief_of_staff.api.security import PUBLIC_PATHS

        reachable = set()
        for path, operations in client.app.openapi()["paths"].items():
            if "{" in path:
                continue
            for method in operations:
                response = client.request(method.upper(), path, json={})
                if response.status_code != 401:
                    reachable.add(f"{method.upper()} {path}")
        assert reachable <= {f"GET {p}" for p in PUBLIC_PATHS}


# == Criterion N: GET /auth/graph/health (issue #29) =========================
#
# None of ``AuthState.UNREACHABLE``, ``GraphAuth.session_health``,
# ``api.schemas.GraphHealth``, ``api.deps.graph_auth_dep`` or the route itself
# exist yet. Every test below is expected to fail (ImportError / AttributeError
# / 404) until they are written.
#
# The hazard this section is paranoid about: ``SecretStore.get`` falls through
# to a DPAPI vault at a fixed path outside ``tmp_path`` when a value is too
# long for keyring (``auth/secrets.py``), and a real Graph token always is.
# A default-constructed ``GraphAuth()`` on this machine reads whoever is
# really signed in. Every test here builds a ``GraphAuth`` on an injected
# ``FakeSecretStore`` (unit tests) or overrides ``graph_auth_dep`` (route
# tests) and never lets a bare ``GraphAuth()`` run.


def _graph_auth_with_token(store: FakeSecretStore | None = None) -> tuple:
    """A ``GraphAuth`` whose ``identity()`` is non-None, on a fake store.

    Needs ``get_json('graph.token')`` to return a dict with a decodable
    ``access_token`` -- ``_jwt`` builds one good enough for
    ``graph_auth._decode_claims``.
    """
    from chief_of_staff.auth.graph_auth import GraphAuth

    store = store or FakeSecretStore()
    store.set_json(
        "graph.token",
        {
            "access_token": _jwt({"upn": "you@example.com"}),
            "refresh_token": "r",
            "expires_at": time.time() + 3600,
        },
    )
    return GraphAuth(store=store), store


class TestSessionHealthUnit:
    """AC3: the four states, tested directly against ``GraphAuth.session_health``
    -- no FastAPI client needed."""

    def test_empty_blob_is_needs_sign_in_and_never_probes(self):
        from chief_of_staff.auth.graph_auth import GraphAuth
        from chief_of_staff.connectors.base import AuthState

        auth = GraphAuth(store=FakeSecretStore())
        calls = []

        def probe():
            calls.append(1)
            return {}

        assert auth.session_health(probe=probe) is AuthState.NEEDS_SIGN_IN
        assert len(calls) == 0

    def test_probe_returning_normally_is_ok(self):
        from chief_of_staff.connectors.base import AuthState

        auth, _store = _graph_auth_with_token()
        assert auth.session_health(probe=lambda: {"id": "me"}) is AuthState.OK

    def test_auth_error_with_no_cause_is_expired(self):
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.errors import AuthError

        auth, _store = _graph_auth_with_token()

        def probe():
            raise AuthError("graph", "Refresh rejected: nope", remedy="Sign in again.")

        assert auth.session_health(probe=probe) is AuthState.EXPIRED

    def test_auth_error_caused_by_an_httpx_error_is_unreachable(self):
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.errors import AuthError

        auth, _store = _graph_auth_with_token()

        def probe():
            try:
                raise httpx.ConnectError("boom")
            except httpx.HTTPError as exc:
                raise AuthError("graph", "Could not reach the sign-in service") from exc

        assert auth.session_health(probe=probe) is AuthState.UNREACHABLE

    def test_json_decode_error_is_unreachable_and_does_not_propagate(self):
        from chief_of_staff.connectors.base import AuthState

        auth, _store = _graph_auth_with_token()

        def probe():
            json.loads("not json")

        assert auth.session_health(probe=probe) is AuthState.UNREACHABLE

    def test_upstream_error_is_unreachable_and_does_not_propagate(self):
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.errors import UpstreamError

        auth, _store = _graph_auth_with_token()

        def probe():
            raise UpstreamError("graph", 500, "server error")

        assert auth.session_health(probe=probe) is AuthState.UNREACHABLE


# == Criterion N: GET /auth/graph/health route ===============================


class _CountingFakeGraphAuth:
    """Stands in for ``GraphAuth`` behind ``graph_auth_dep``.

    Tracks probe calls so AC1's "at most one round-trip, cached" can be
    asserted by counting rather than by an all-or-nothing idiom, and never
    touches a real ``SecretStore``.
    """

    def __init__(self, state) -> None:
        self._state = state
        self.calls = 0

    def session_health(self, probe=None):
        self.calls += 1
        return self._state


class _CountingSecretStore(FakeSecretStore):
    """A ``FakeSecretStore`` that counts every write, for AC4."""

    def __init__(self) -> None:
        super().__init__()
        self.write_calls = 0

    def set(self, key: str, value: str) -> None:
        self.write_calls += 1
        super().set(key, value)

    def set_json(self, key: str, value) -> None:
        self.write_calls += 1
        super().set_json(key, value)

    def delete(self, key: str) -> None:
        self.write_calls += 1
        super().delete(key)


class TestGraphHealthRoute:
    """AC1, AC4, AC6, AC7, sticky EXPIRED, kill switch, auth -- against the
    live FastAPI route via ``graph_auth_dep`` overrides."""

    def _override(self, client, fake_graph_auth) -> None:
        from chief_of_staff.api.deps import graph_auth_dep

        client.app.dependency_overrides[graph_auth_dep] = lambda: fake_graph_auth

    def test_at_most_one_probe_and_a_second_call_within_ttl_probes_zero_more(
        self, client, monkeypatch
    ):
        """AC1."""
        from chief_of_staff.connectors.base import AuthState

        fake = _CountingFakeGraphAuth(AuthState.OK)
        self._override(client, fake)

        first = client.get("/auth/graph/health", headers=AUTH)
        assert first.status_code == 200
        assert first.json()["state"] == "ok"
        assert fake.calls == 1

        second = client.get("/auth/graph/health", headers=AUTH)
        assert second.status_code == 200
        assert fake.calls == 1  # zero more probes within the TTL

    def test_the_route_never_sweeps_every_connector(self, client, monkeypatch):
        """AC1: the health route must not call ``build_all()`` (the
        ``/auth/status`` sweep)."""
        from chief_of_staff.connectors.base import AuthState

        def refuse(*a, **k):
            raise AssertionError("GET /auth/graph/health must not call build_all()")

        monkeypatch.setattr("chief_of_staff.api.routes.auth.build_all", refuse)

        fake = _CountingFakeGraphAuth(AuthState.OK)
        self._override(client, fake)
        response = client.get("/auth/graph/health", headers=AUTH)
        assert response.status_code == 200

    @pytest.mark.parametrize("state", ["expired", "needs_sign_in", "unreachable"])
    def test_a_failure_state_writes_nothing_to_the_store(self, client, state):
        """AC4.

        Exercises the *real* ``GraphAuth.session_health`` against a counting
        store -- not ``_CountingFakeGraphAuth``, which never touches a store
        at all and would make this assertion vacuous against any
        implementation that happens to write. ``_InjectedProbeGraphAuth``
        below is a thin subclass that forwards to the real
        ``GraphAuth.session_health`` with our chosen probe, since the route
        itself calls ``session_health()`` with no arguments. ``needs_sign_in``
        needs an empty blob (that is what the state means), so the token is
        seeded only for the other two.
        """
        from chief_of_staff.auth.graph_auth import GraphAuth
        from chief_of_staff.errors import AuthError, UpstreamError

        store = _CountingSecretStore()
        if state != "needs_sign_in":
            store.set_json(
                "graph.token",
                {
                    "access_token": _jwt({"upn": "you@example.com"}),
                    "refresh_token": "r",
                    "expires_at": time.time() + 3600,
                },
            )
        before = dict(store._data)
        store.write_calls = 0  # ignore the setup write above; only the route's own writes count

        def probe_expired():
            raise AuthError("graph", "Refresh rejected: nope", remedy="Sign in again.")

        def probe_unreachable():
            raise UpstreamError("graph", 500, "server error")

        def probe_needs_sign_in():
            raise AssertionError("session_health must return before ever calling probe()")

        probes = {
            "expired": probe_expired,
            "needs_sign_in": probe_needs_sign_in,
            "unreachable": probe_unreachable,
        }

        class _InjectedProbeGraphAuth(GraphAuth):
            def session_health(self, probe=None):
                return super().session_health(probe=probes[state])

        auth = _InjectedProbeGraphAuth(store=store)
        self._override(client, auth)

        response = client.get("/auth/graph/health", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["state"] == state
        assert store.write_calls == 0
        assert store._data == before

    def test_offline_is_200_unreachable_never_a_4xx_or_5xx(self, client):
        """AC6."""
        from chief_of_staff.connectors.base import AuthState

        fake = _CountingFakeGraphAuth(AuthState.UNREACHABLE)
        self._override(client, fake)
        response = client.get("/auth/graph/health", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == {"state": "unreachable"}

    def test_positive_control_the_sentinel_really_reaches_auth_error(self):
        """Proves the mock below genuinely produces a leaking exception via
        ``GraphAuth.session_health``'s real logic, before trusting the
        route-level absence assertion to mean anything."""
        from chief_of_staff.connectors.base import AuthState
        from chief_of_staff.errors import AuthError

        auth, _store = _graph_auth_with_token()

        def probe():
            raise AuthError("graph", f"Refresh rejected: {SENTINEL}")

        # The underlying exception really does carry the sentinel.
        try:
            probe()
        except AuthError as exc:
            assert SENTINEL in str(exc)
        else:
            raise AssertionError("probe should have raised")

        assert auth.session_health(probe=probe) is AuthState.EXPIRED

    def test_the_sentinel_never_reaches_the_response_body(self, client):
        """AC7."""
        from chief_of_staff.errors import AuthError

        class _LeakyGraphAuth:
            def session_health(self, probe=None):
                from chief_of_staff.connectors.base import AuthState

                try:
                    raise AuthError("graph", f"Refresh rejected: {SENTINEL}")
                except AuthError:
                    return AuthState.EXPIRED

            calls = 0

        self._override(client, _LeakyGraphAuth())
        response = client.get("/auth/graph/health", headers=AUTH)
        assert response.status_code == 200
        assert SENTINEL not in response.text

    def test_sticky_expired_is_not_reprobed_within_the_ttl(self, client):
        """Once EXPIRED, a second call within the TTL does not probe again."""
        from chief_of_staff.connectors.base import AuthState

        fake = _CountingFakeGraphAuth(AuthState.EXPIRED)
        self._override(client, fake)

        first = client.get("/auth/graph/health", headers=AUTH)
        assert first.status_code == 200
        assert first.json()["state"] == "expired"
        assert fake.calls == 1

        second = client.get("/auth/graph/health", headers=AUTH)
        assert second.json()["state"] == "expired"
        assert fake.calls == 1

    def test_finish_invalidates_the_health_cache(self, client, monkeypatch):
        """``POST /auth/graph/finish`` calls ``invalidate()`` on the health
        cache, so a sign-in that just succeeded is reflected immediately
        rather than for up to 120s."""
        from chief_of_staff.auth.graph_auth import GraphIdentity
        from chief_of_staff.connectors.base import AuthState

        fake = _CountingFakeGraphAuth(AuthState.EXPIRED)
        self._override(client, fake)

        first = client.get("/auth/graph/health", headers=AUTH)
        assert first.json()["state"] == "expired"
        assert fake.calls == 1

        identity = GraphIdentity(upn="you@example.com", tenant_id="t", scopes=("a",))
        monkeypatch.setattr(
            "chief_of_staff.auth.graph_auth.GraphAuth.poll_once", lambda self: identity
        )
        finished = client.post("/auth/graph/finish", headers=AUTH)
        assert finished.status_code == 200

        fake._state = AuthState.OK
        second = client.get("/auth/graph/health", headers=AUTH)
        assert second.json()["state"] == "ok"
        # invalidate() forced a fresh probe rather than serving the sticky
        # EXPIRED answer from before `finish`.
        assert fake.calls == 2

    def test_kill_switch_answers_ok_and_never_probes(self, client, settings):
        """``Settings(graph_health_probe=False)`` short-circuits the route."""
        from chief_of_staff.api.deps import settings_dep
        from chief_of_staff.config import Settings

        off_settings = Settings(
            data_dir=settings.data_dir, api_port=settings.api_port, graph_health_probe=False
        )
        client.app.dependency_overrides[settings_dep] = lambda: off_settings

        def refuse(*a, **k):
            raise AssertionError("must not call session_health when the kill switch is off")

        fake = type("Refusing", (), {"session_health": refuse})()
        self._override(client, fake)

        response = client.get("/auth/graph/health", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == {"state": "ok"}

    def test_route_without_a_token_is_401(self, client):
        assert client.get("/auth/graph/health").status_code == 401


# == Criterion N: a sign-in that lands mid-probe wins ========================


class TestInvalidationDuringAnInFlightProbe:
    """The one race the cache's own docstring promises to prevent.

    ``invalidate()`` cannot take the lock -- ``state()`` holds it across a
    Graph call that the client's retry stack can stretch to minutes, and a
    ``POST /auth/graph/finish`` that waited for it would block for exactly
    that long. So a probe that was already running when the user finished
    signing in has to be *discarded* rather than stored, or it writes a sticky
    ``EXPIRED`` over the invalidation and the user who just signed in is
    pinned there with nothing to re-probe them.

    Tested against ``_HealthCache`` directly: driving it through the route
    would need two threads and a real sign-in to collide, where the thing
    actually under test is six lines of bookkeeping.
    """

    def test_a_probe_in_flight_when_invalidate_runs_is_not_stored(self):
        from chief_of_staff.api.routes.auth import _HealthCache
        from chief_of_staff.connectors.base import AuthState

        cache = _HealthCache()

        def probe_that_is_overtaken():
            # Stands in for "the user finished signing in while this Graph
            # call was still on the wire". No threads needed: the ordering
            # that matters is invalidate-during-probe, and calling it from
            # inside the probe is that ordering exactly.
            cache.invalidate()
            return AuthState.EXPIRED

        assert cache.state(probe_that_is_overtaken) is AuthState.EXPIRED

        # The answer was true when it was asked, so returning it is fine --
        # but it must not have been kept. Without the epoch check this is
        # `AuthState.EXPIRED` and, because EXPIRED is sticky, permanently so.
        assert cache._state is None

        # Proof it is not merely stale but genuinely re-probeable: the next
        # call runs a fresh probe rather than serving a sticky answer.
        assert cache.state(lambda: AuthState.OK) is AuthState.OK
        assert cache._state is AuthState.OK

    def test_an_ordinary_probe_is_still_stored(self):
        """The guard must not throw away every answer -- a cache that stores
        nothing has the same observable behaviour as the fix, and would pass
        the test above."""
        from chief_of_staff.api.routes.auth import _HealthCache
        from chief_of_staff.connectors.base import AuthState

        cache = _HealthCache()
        calls = []

        def probe():
            calls.append(1)
            return AuthState.OK

        assert cache.state(probe) is AuthState.OK
        assert cache.state(probe) is AuthState.OK
        assert len(calls) == 1  # the second was served from the cache


# == auth/connect.py: store_gateway_key ======================================


class _FakeExisting:
    def __init__(self, base_url: str | None) -> None:
        self.base_url = base_url


class _FakeSupervisor:
    """Stands in for `LemonadeSupervisor.find_existing()`'s one method this
    needs -- a real one spawns a bundle and holds a Job Object handle, which
    `store_gateway_key` must never do on behalf of a route that only wants to
    know whether one is already up."""

    def __init__(self, base_url: str | None) -> None:
        self._base_url = base_url

    def find_existing(self):
        return _FakeExisting(self._base_url) if self._base_url else None


# Default `Settings()` carries two onboarding providers out of the box: the
# default gateway, and whichever second registration `Tag.SUMMARIZE` points at
# in `config.py`. Every test below that cares about just one deletes or
# ignores the other's env var / vault entry rather than pretending it does not
# exist.
#
# **Derived, never spelled.** These were literals -- "instinct-coder" and its
# variable -- and the second provider was renamed to `amdonprem` on main the
# same week, breaking four tests that were asserting nothing about the name.
# A test that reads the provider list the same way the route does keeps
# testing the behaviour through the next rename; one that hardcodes the name
# tests the config file instead.
_SECOND_PROVIDER = next(iter(KNOWN_SECONDARY_BASE_URLS))
_SECOND_ENV = env_var_name(_SECOND_PROVIDER)
_DEFAULT_PROVIDER = Settings().models.cloud_provider_name

# The one vault entry both providers resolve through, derived for the same
# reason the names above are: it is a product of `KEY_NAME`, and a literal
# would stop matching the moment a provider moves onto its own key.
_KEY_NAME = key_name(_DEFAULT_PROVIDER)
_KEY_ENTRY = key_store_name(_DEFAULT_PROVIDER)


def _both_providers(monkeypatch, *, default, secondary):
    """Stub the two registration calls one paste now makes.

    `amdoai` and `amdonprem` share one key, so a single paste registers both
    -- the default through `register_cloud_provider` (a full install) and the
    secondary through `set_cloud_key`. A test that stubs only the first used
    to pass by accident and now reaches the network, which is exactly the
    divergence this change removes.

    Each argument is either a `Registration` or an exception to raise.
    """

    def answer(value):
        def call(*a, **k):
            if isinstance(value, BaseException):
                raise value
            return value

        return call

    monkeypatch.setattr(
        "chief_of_staff.models.provider.register_cloud_provider", answer(default)
    )
    monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", answer(secondary))


class TestStoreGatewayKeyUnit:
    """Criterion set for revision 2 of the plan: `store_gateway_key` is
    store-then-register, not verify-then-store like `store_github`/
    `store_jira` -- there is no bare verify call for this credential, only an
    install/auth call, which is itself the act of handing Lemonade the key.
    See the function's own docstring for the full reasoning, including why
    the default provider and every other provider go through two different
    Lemonade calls.
    """

    def _settings(self, tmp_path):
        from chief_of_staff.config import Settings

        return Settings(data_dir=tmp_path)

    def _patch_supervisor(self, monkeypatch, base_url: str | None):
        monkeypatch.setattr(
            "chief_of_staff.sidecar.build_supervisor",
            lambda settings: _FakeSupervisor(base_url),
        )

    def test_malformed_key_is_rejected_before_anything_is_touched(self, tmp_path):
        from chief_of_staff.auth.connect import Verdict, store_gateway_key

        store = FakeSecretStore()
        result = store_gateway_key(
            "bad\r\nkey", store, settings=self._settings(tmp_path)
        )
        assert result.verdict == Verdict.REJECTED
        assert store.get(_KEY_ENTRY) is None

    def test_no_reachable_lemonade_is_unverified_but_stored(self, monkeypatch, tmp_path):
        from chief_of_staff.auth.connect import Verdict, store_gateway_key

        self._patch_supervisor(monkeypatch, None)
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.UNVERIFIED
        assert "no reachable Lemonade" in result.detail
        assert store.get(_KEY_ENTRY) == "a-real-key"

    def test_verified_reports_provider_and_model_count(self, monkeypatch, tmp_path):
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        _both_providers(
            monkeypatch,
            default=Registration(
                provider="amdoai", base_url="x", models_discovered=5, key_supplied=True
            ),
            secondary=Registration(
                provider=_SECOND_PROVIDER, base_url="", models_discovered=13
            ),
        )
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.VERIFIED
        # Both providers, because one key serves both -- the account line is
        # per provider so a half-landed paste cannot read as a clean success.
        assert result.account == f"amdoai (5 models), {_SECOND_PROVIDER} (13 models)"
        assert store.get(_KEY_ENTRY) == "a-real-key"

    def test_one_paste_registers_every_provider_that_shares_the_key(
        self, monkeypatch, tmp_path
    ):
        """The defect this change exists for. `amdoai` and `amdonprem` are two
        surfaces of one AMD gateway behind one subscription key, and the key
        used to be stored per provider -- so pasting it once filled in
        `cloud.amdoai.key` and left on-prem registered with nothing,
        discovering zero models, with every on-prem assignment refused.

        The predecessor of this test stubbed only `register_cloud_provider`
        and asserted a *copy* of the key appeared under the secondary's own
        name. There is no second entry now; the secondary reads the same one.
        """
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        seen = {}

        def fake_set_cloud_key(base_url, provider, api_key, **k):
            seen["provider"] = provider
            seen["api_key"] = api_key
            return Registration(provider=provider, base_url="", models_discovered=13)

        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider",
            lambda *a, **k: Registration(provider="amdoai", base_url="x", models_discovered=5),
        )
        monkeypatch.setattr("chief_of_staff.models.provider.set_cloud_key", fake_set_cloud_key)
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.VERIFIED
        assert seen == {"provider": _SECOND_PROVIDER, "api_key": "a-real-key"}

    def test_exactly_one_vault_entry_is_written_for_a_shared_key(
        self, monkeypatch, tmp_path
    ):
        """No per-provider copies, ever. A duplicate under the secondary's own
        name is what the old auto-provisioning wrote, and it would keep
        serving the previous subscription after a re-paste -- a credential
        that silently disagrees with the one on screen."""
        from chief_of_staff.auth.connect import store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        _both_providers(
            monkeypatch,
            default=Registration(provider="amdoai", base_url="x", models_discovered=5),
            secondary=Registration(
                provider=_SECOND_PROVIDER, base_url="", models_discovered=13
            ),
        )
        store = FakeSecretStore()
        store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert store.get(_KEY_ENTRY) == "a-real-key"
        for provider in onboarding_providers(self._settings(tmp_path)):
            if f"cloud.{provider}.key" == _KEY_ENTRY:
                continue
            assert store.get(f"cloud.{provider}.key") is None

    def test_an_old_per_provider_key_is_migrated_rather_than_ignored(
        self, monkeypatch, tmp_path
    ):
        """An install onboarded before this change has its key under
        `cloud.<default>.key`. Left there it is invisible to `resolve_key`,
        so the app would report a configured machine as needing a key and
        stop serving cloud calls it served yesterday."""
        from chief_of_staff.auth.connect import store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        _both_providers(
            monkeypatch,
            default=Registration(provider="amdoai", base_url="x", models_discovered=5),
            secondary=Registration(
                provider=_SECOND_PROVIDER, base_url="", models_discovered=13
            ),
        )
        store = FakeSecretStore()
        store.set(f"cloud.{_DEFAULT_PROVIDER}.key", "the-old-key")
        store.set("cloud.instinct-coder.key", "a-dead-orphan")

        store_gateway_key("a-new-key", store, settings=self._settings(tmp_path))

        assert store.get(_KEY_ENTRY) == "a-new-key"
        assert store.get(f"cloud.{_DEFAULT_PROVIDER}.key") is None
        # The retired provider's entry goes with it: nothing registers
        # `instinct-coder`, so its key was dead weight that looked configured.
        assert store.get("cloud.instinct-coder.key") is None

    def test_a_secondary_that_fails_does_not_storm_the_default_but_is_named(
        self, monkeypatch, tmp_path
    ):
        """The same key can be wrong for one surface and right for the other.
        That must not cost the working provider its verified result -- and
        must not be silent, or a half-landed paste reads as a clean success.
        """
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        _both_providers(
            monkeypatch,
            default=Registration(provider="amdoai", base_url="x", models_discovered=5),
            secondary=ValueError("Lemonade refused the key: bad key"),
        )
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.VERIFIED
        assert result.account == "amdoai (5 models)"
        assert _SECOND_PROVIDER in result.detail
        assert store.get(_KEY_ENTRY) == "a-real-key"

    def test_the_secondary_calls_set_cloud_key_never_register(
        self, monkeypatch, tmp_path
    ):
        """A non-default provider has no base URL of its own in
        `ModelSettings`, so it must never reach `register_cloud_provider` --
        which would silently install the *default* provider's base URL and
        wire format under the wrong name. One paste reaches both providers
        now, so this pins that they take different calls."""
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        registered = []
        asserted = []

        def fake_register(base_url, model_settings, *, api_key=None, **k):
            registered.append((base_url, api_key))
            return Registration(provider="amdoai", base_url="x", models_discovered=5)

        def fake_set_cloud_key(base_url, provider, api_key, *, lemonade_key=None, **k):
            asserted.append((base_url, provider, api_key))
            return Registration(provider=provider, base_url="", models_discovered=2)

        monkeypatch.setattr(
            "chief_of_staff.models.provider.register_cloud_provider", fake_register
        )
        monkeypatch.setattr(
            "chief_of_staff.models.provider.set_cloud_key", fake_set_cloud_key
        )
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.VERIFIED
        assert registered == [("http://127.0.0.1:8000", "a-real-key")]
        assert asserted == [("http://127.0.0.1:8000", _SECOND_PROVIDER, "a-real-key")]

    def test_an_unknown_key_name_is_refused_rather_than_stored(
        self, monkeypatch, tmp_path
    ):
        """A vault entry no provider reads is exactly the orphan this change
        clears, so creating one on request would reintroduce it."""
        from chief_of_staff.auth.connect import Verdict, store_gateway_key

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        store = FakeSecretStore()
        result = store_gateway_key(
            "a-real-key", store, name="nobody-uses-this", settings=self._settings(tmp_path)
        )

        assert result.verdict == Verdict.REJECTED
        assert store.get("cloud.nobody-uses-this.key") is None
        assert _KEY_NAME in result.remedy

    def test_a_404_derived_value_error_from_set_cloud_key_is_unverified_not_rejected(
        self, monkeypatch, tmp_path
    ):
        """`set_cloud_key` turns a 404 into a `ValueError` naming the provider
        as not registered -- which says nothing about whether the key itself
        is any good, so it must not roll back a key that may be perfectly
        fine the moment the provider is installed on this Lemonade.

        Reached through the shared key now: the default discovers nothing and
        the secondary answers 404, so nothing is usable and the 404 is the
        only thing left to report -- which must still not be a rejection.

        `KNOWN_SECONDARY_BASE_URLS` is emptied for this test, and that is the
        point rather than a convenience: for a secondary we *do* know a base
        URL for, `reassert_provider` turns a 404 into a full install instead,
        so this error never reaches the caller at all. Only a provider with
        no known base URL can produce it."""
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.config import ModelSpec, Provider, Tag
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        monkeypatch.setattr(
            "chief_of_staff.models.provider.KNOWN_SECONDARY_BASE_URLS", {}
        )
        _both_providers(
            monkeypatch,
            default=Registration(provider="amdoai", base_url="x", models_discovered=0),
            secondary=ValueError(
                f"{_SECOND_PROVIDER!r} is not registered with Lemonade. Register it first."
            ),
        )
        store = FakeSecretStore()
        settings = self._settings(tmp_path)
        settings.models.assignments[Tag.SUMMARIZE] = ModelSpec(
            provider=Provider.CLOUD, provider_name=_SECOND_PROVIDER, model="summary"
        )
        result = store_gateway_key("a-real-key", store, settings=settings)

        assert result.verdict == Verdict.UNVERIFIED
        assert "not registered with Lemonade" in result.detail
        assert store.get(_KEY_ENTRY) == "a-real-key"

    def test_an_env_var_taking_precedence_is_unverified_not_rejected(
        self, monkeypatch, tmp_path
    ):
        """The stored key is fine; an env var in lemond's own environment just
        outranks it, silently by design (`models/provider.py`). That must not
        read as a rejection, and the key stays stored for when the env var is
        gone."""
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        warned = Registration(
            provider="amdoai",
            base_url="x",
            models_discovered=0,
            env_var_set=True,
            warning="the env var took precedence",
        )
        _both_providers(monkeypatch, default=warned, secondary=warned)
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.UNVERIFIED
        assert "the env var took precedence" in result.detail
        assert store.get(_KEY_ENTRY) == "a-real-key"

    def test_zero_models_with_a_previous_key_rolls_back(self, monkeypatch, tmp_path):
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        empty = Registration(provider="amdoai", base_url="x", models_discovered=0)
        _both_providers(monkeypatch, default=empty, secondary=empty)
        store = FakeSecretStore()
        store.set(_KEY_ENTRY, "old-good-key")

        result = store_gateway_key("new-bad-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.REJECTED
        assert store.get(_KEY_ENTRY) == "old-good-key"

    def test_zero_models_with_no_previous_key_deletes(self, monkeypatch, tmp_path):
        from chief_of_staff.auth.connect import Verdict, store_gateway_key
        from chief_of_staff.models.provider import Registration

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")
        empty = Registration(provider="amdoai", base_url="x", models_discovered=0)
        _both_providers(monkeypatch, default=empty, secondary=empty)
        store = FakeSecretStore()

        result = store_gateway_key("new-bad-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.REJECTED
        assert store.get(_KEY_ENTRY) is None
        # Every provider the key serves has its own variable, so the remedy
        # names them all -- one of them alone would leave the other stranded.
        assert all(env_var_name(p) in result.remedy for p in (_DEFAULT_PROVIDER, _SECOND_PROVIDER))

    def test_a_raising_registration_is_unverified_type_only(self, monkeypatch, tmp_path):
        from chief_of_staff.auth.connect import Verdict, store_gateway_key

        self._patch_supervisor(monkeypatch, "http://127.0.0.1:8000")

        leaky = ValueError(f"leaky upstream text with {SENTINEL}")
        _both_providers(monkeypatch, default=leaky, secondary=leaky)
        store = FakeSecretStore()
        result = store_gateway_key("a-real-key", store, settings=self._settings(tmp_path))

        assert result.verdict == Verdict.UNVERIFIED
        assert "ValueError" in result.detail
        assert SENTINEL not in result.detail
        # Stored anyway: a network blip or a transient gateway failure must
        # never discard a key that is actually fine.
        assert store.get(_KEY_ENTRY) == "a-real-key"


class TestForgetGatewayKeyUnit:
    """A removal has to reach **both** copies of this credential.

    The vault entry is what the onboarding screen reads; Lemonade's own
    process memory is what serves cloud calls. Clearing only the first is the
    defect these tests exist to prevent: the screen said "no key -- cloud
    calls cannot land" while a sync routed to the gateway and completed.
    """

    @staticmethod
    def _lemonade(monkeypatch, base_url="http://127.0.0.1:13305", **cleared):
        """Point `forget_gateway_key` at a fake Lemonade, and capture the clear."""
        from chief_of_staff.models.provider import Cleared

        monkeypatch.setattr("chief_of_staff.config.get_settings", Settings)

        class _Existing:
            def __init__(self, url):
                self.base_url = url

        class _Supervisor:
            def find_existing(self):
                return _Existing(base_url) if base_url else None

        seen: dict[str, object] = {}
        monkeypatch.setattr(
            "chief_of_staff.sidecar.build_supervisor", lambda settings: _Supervisor()
        )

        def fake_clear(url, provider, **kwargs):
            # A LIST, not a single value: removing a key now clears Lemonade's
            # copy for every provider that used it. Overwriting one field
            # would have hidden a second provider still running on the
            # credential the screen reports as gone.
            seen.setdefault("providers", []).append(provider)
            seen.update(url=url)
            return Cleared(provider=provider, **cleared)

        monkeypatch.setattr("chief_of_staff.models.provider.clear_cloud_key", fake_clear)
        return seen

    def test_removes_a_stored_key_and_reports_its_fingerprint(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, forget_gateway_key

        seen = self._lemonade(monkeypatch, cleared=True)
        store = FakeSecretStore()
        store.set(_KEY_ENTRY, "a-real-key")

        result = forget_gateway_key(_KEY_NAME, store)

        assert result.verdict == Verdict.VERIFIED
        assert result.length == len("a-real-key")
        assert result.sha256_12 == hashlib.sha256(b"a-real-key").hexdigest()[:12]
        assert store.get(_KEY_ENTRY) is None
        # Both copies, for EVERY provider the key served, and the report says
        # which -- one provider left holding it is the vault-versus-Lemonade
        # split this class exists to prevent, one layer in.
        assert seen["providers"] == [_DEFAULT_PROVIDER, _SECOND_PROVIDER]
        assert "cleared" in result.detail.lower()

    def test_the_vault_entry_goes_even_when_lemonade_cannot_be_reached(self, monkeypatch):
        """The one guaranteed effect must not be behind a network call.

        Otherwise an unreachable Lemonade leaves the key both stored *and*
        live, which is strictly worse than the state the user asked to leave.
        """
        from chief_of_staff.auth.connect import forget_gateway_key

        self._lemonade(monkeypatch, base_url="")
        store = FakeSecretStore()
        store.set(_KEY_ENTRY, "a-real-key")

        result = forget_gateway_key(_KEY_NAME, store)

        assert store.get(_KEY_ENTRY) is None
        assert "restart" in result.detail.lower()

    def test_an_env_var_still_standing_is_reported_rather_than_called_a_purge(
        self, monkeypatch
    ):
        """`LEMONADE_<PROVIDER>_API_KEY` outranks everything we can delete."""
        from chief_of_staff.auth.connect import forget_gateway_key

        self._lemonade(monkeypatch, env_var_set=True)
        store = FakeSecretStore()
        store.set(_KEY_ENTRY, "a-real-key")

        result = forget_gateway_key(_KEY_NAME, store)

        assert "LEMONADE_AMDOAI_API_KEY" in result.detail
        assert "still" in result.detail.lower()

    def test_a_refused_clear_is_reported_rather_than_swallowed(self, monkeypatch):
        from chief_of_staff.auth.connect import forget_gateway_key

        self._lemonade(monkeypatch, detail="Lemonade refused to clear the key (HTTP 500).")
        store = FakeSecretStore()
        store.set(_KEY_ENTRY, "a-real-key")

        result = forget_gateway_key(_KEY_NAME, store)

        assert store.get(_KEY_ENTRY) is None
        assert "not cleared" in result.detail.lower()

    def test_an_absent_key_is_not_an_error(self, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, forget_gateway_key

        # Still asks Lemonade: nothing in our vault says nothing about what
        # the server is holding, and that gap is the whole defect.
        seen = self._lemonade(monkeypatch, cleared=True)
        result = forget_gateway_key(_KEY_NAME, FakeSecretStore())

        assert result.verdict == Verdict.VERIFIED
        assert result.length == 0
        assert "nothing was stored" in result.detail.lower()
        assert seen["providers"] == [_DEFAULT_PROVIDER, _SECOND_PROVIDER]

    def test_never_reveals_the_removed_value(self, monkeypatch):
        from chief_of_staff.auth.connect import forget_gateway_key

        self._lemonade(monkeypatch, cleared=True)
        store = FakeSecretStore()
        store.set(_KEY_ENTRY, SENTINEL)
        result = forget_gateway_key(_KEY_NAME, store)
        assert SENTINEL not in result.detail
        assert SENTINEL not in result.describe()


class TestClearCloudKeyUnit:
    """`clear_cloud_key` never raises: the caller is mid-delete."""

    def test_a_cleared_key_reports_cleared(self, respx_mock):
        from chief_of_staff.models.provider import clear_cloud_key

        respx_mock.delete("http://lemo/api/v1/cloud/auth/amdoai").mock(
            return_value=httpx.Response(
                200, json={"provider": "amdoai", "cleared_runtime_key": True}
            )
        )
        result = clear_cloud_key("http://lemo", "amdoai")
        assert result.cleared is True
        assert result.purged is True

    def test_no_runtime_key_is_success_with_cleared_false(self, respx_mock):
        from chief_of_staff.models.provider import clear_cloud_key

        respx_mock.delete("http://lemo/api/v1/cloud/auth/amdoai").mock(
            return_value=httpx.Response(
                200, json={"provider": "amdoai", "cleared_runtime_key": False}
            )
        )
        result = clear_cloud_key("http://lemo", "amdoai")
        assert result.cleared is False
        assert result.purged is True  # nothing is holding a key, which is the question

    def test_an_env_var_survives_the_clear_and_is_not_a_purge(self, respx_mock):
        from chief_of_staff.models.provider import clear_cloud_key

        respx_mock.delete("http://lemo/api/v1/cloud/auth/amdoai").mock(
            return_value=httpx.Response(
                200,
                json={
                    "provider": "amdoai",
                    "cleared_runtime_key": True,
                    "auth_state": {"env_var_set": True},
                },
            )
        )
        result = clear_cloud_key("http://lemo", "amdoai")
        assert result.env_var_set is True
        assert result.purged is False

    def test_a_transport_failure_is_reported_by_type_never_by_message(self, respx_mock):
        from chief_of_staff.models.provider import clear_cloud_key

        respx_mock.delete("http://lemo/api/v1/cloud/auth/amdoai").mock(
            side_effect=httpx.ConnectError(f"refused while sending {SENTINEL}")
        )
        result = clear_cloud_key("http://lemo", "amdoai")
        assert result.purged is False
        assert "ConnectError" in result.detail
        assert SENTINEL not in result.detail


# == POST /auth/gateway, POST /auth/gateway/forget, GET /auth/gateway/health =


class TestGatewayRoutes:
    @pytest.fixture
    def cleared_gateway_runtime(self, monkeypatch):
        from chief_of_staff.models.provider import Cleared

        cleared = []

        def clear(_base_url, provider, **_kwargs):
            cleared.append(provider)
            return Cleared(provider, True)

        monkeypatch.setattr(
            "chief_of_staff.sidecar.build_supervisor",
            lambda _settings: _FakeSupervisor("http://lemonade.test"),
        )
        monkeypatch.setattr("chief_of_staff.models.provider.clear_cloud_key", clear)
        return cleared

    def test_post_happy_path_returns_the_stored_shape(self, client, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, VerifyResult

        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.store_gateway_key",
            lambda key, name="", settings=None: VerifyResult(
                credential="gateway",
                verdict=Verdict.VERIFIED,
                length=len(key),
                sha256_12=hashlib.sha256(key.encode()).hexdigest()[:12],
                account="amdoai (4 models)",
            ),
        )
        response = client.post("/auth/gateway", json={"key": "a-key"}, headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["credential"] == "gateway"
        assert body["stored"] is True
        assert body["account"] == "amdoai (4 models)"

    def test_post_forwards_the_key_name_field(self, client, monkeypatch):
        """`name`, not `provider` -- the body used to name a provider, which
        is what asserted one credential per provider in the first place."""
        from chief_of_staff.auth.connect import Verdict, VerifyResult

        seen = {}

        def fake(key, name="", settings=None):
            seen["name"] = name
            return VerifyResult(
                credential="gateway", verdict=Verdict.VERIFIED, length=len(key), sha256_12="a" * 12
            )

        monkeypatch.setattr("chief_of_staff.api.routes.auth.store_gateway_key", fake)
        response = client.post(
            "/auth/gateway", json={"key": "a-key", "name": _KEY_NAME}, headers=AUTH
        )
        assert response.status_code == 200
        assert seen["name"] == _KEY_NAME

    def test_post_rejected_is_400_with_the_shared_error_shape(self, client, monkeypatch):
        from chief_of_staff.auth.connect import Verdict, VerifyResult

        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.store_gateway_key",
            lambda key, name="", settings=None: VerifyResult(
                credential="gateway",
                verdict=Verdict.REJECTED,
                length=len(key),
                sha256_12="a" * 12,
                detail="That key resolved no models.",
                remedy="Check the key.",
            ),
        )
        response = client.post("/auth/gateway", json={"key": "a-key"}, headers=AUTH)
        assert response.status_code == 400
        body = response.json()["detail"]
        assert body["reason"] == "rejected"
        assert body["message"] == "That key resolved no models."
        assert body["remedy"] == "Check the key."

    def test_forget_happy_path(self, client, fake_credential_backend, cleared_gateway_runtime):
        fake_credential_backend[("ChiefOfStaff", _KEY_ENTRY)] = "a-key"
        response = client.post("/auth/gateway/forget", json={"name": _KEY_NAME}, headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["credential"] == "gateway"
        assert body["stored"] is True  # VERIFIED, not REJECTED -- see forget_gateway_key
        assert ("ChiefOfStaff", _KEY_ENTRY) not in fake_credential_backend
        assert set(cleared_gateway_runtime) == {_DEFAULT_PROVIDER, _SECOND_PROVIDER}

    def test_forget_defaults_to_this_installs_first_key(
        self, client, fake_credential_backend, cleared_gateway_runtime
    ):
        fake_credential_backend[("ChiefOfStaff", _KEY_ENTRY)] = "a-key"
        response = client.post("/auth/gateway/forget", json={}, headers=AUTH)
        assert response.status_code == 200
        assert ("ChiefOfStaff", _KEY_ENTRY) not in fake_credential_backend
        assert set(cleared_gateway_runtime) == {_DEFAULT_PROVIDER, _SECOND_PROVIDER}

    def test_forget_also_removes_a_key_still_under_its_old_per_provider_name(
        self, client, fake_credential_backend, cleared_gateway_runtime
    ):
        """An install that has not been migrated yet must still be able to
        remove its key. Without the migration on this path, Remove would
        report success against an entry nothing had moved, and the old one
        would keep serving."""
        fake_credential_backend[("ChiefOfStaff", f"cloud.{_DEFAULT_PROVIDER}.key")] = "a-key"
        response = client.post("/auth/gateway/forget", json={}, headers=AUTH)
        assert response.status_code == 200
        assert ("ChiefOfStaff", f"cloud.{_DEFAULT_PROVIDER}.key") not in fake_credential_backend
        assert ("ChiefOfStaff", _KEY_ENTRY) not in fake_credential_backend
        assert set(cleared_gateway_runtime) == {_DEFAULT_PROVIDER, _SECOND_PROVIDER}

    def test_gateway_prompt_tracks_cloud_assignments_without_waiting_for_cache_expiry(
        self, client, settings, monkeypatch
    ):
        from chief_of_staff.config import ModelSpec, Provider, Tag

        monkeypatch.delenv(env_var_name(settings.models.cloud_provider_name), raising=False)
        monkeypatch.delenv(_SECOND_ENV, raising=False)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.build_supervisor",
            lambda settings: _FakeSupervisor("http://127.0.0.1:8000"),
        )
        body = client.get("/auth/gateway/health", headers=AUTH).json()
        assert body["state"] == "ok"
        assert all(row["source"] == "none" for row in body["providers"])

        settings.models.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="chat")
        body = client.get("/auth/gateway/health", headers=AUTH).json()
        assert body["state"] == "needs_key"

    def test_recovery_follows_the_assigned_gateway_binding(
        self, client, settings, db, tmp_path, monkeypatch
    ):
        from chief_of_staff.config import ModelSpec, Provider, Tag
        from chief_of_staff.deployment import load_deployment
        from chief_of_staff.models.configured_gateways import provider_name
        from chief_of_staff.storage.connection_accounts import AccountRepo

        profile = tmp_path / "gateways.json"
        monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(profile))
        gateways = [
            {"id": name, "label": name, "authMethod": "bearer-key", "type": "gateway",
             "endpoint": f"https://{name}.example.test/v1"}
            for name in ("first", "second")
        ]
        profile.write_text(json.dumps({"schemaVersion": 1, "connections": gateways}))
        repo = AccountRepo(db)
        first, second = [repo.create(spec) for spec in load_deployment().connections]
        repo.activate(first, first, "verified")
        repo.activate(second, second, "verified")
        second.store().set("gateway.key", "synthetic-key")
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.build_supervisor",
            lambda settings: _FakeSupervisor("http://127.0.0.1:8000"),
        )

        def health():
            return client.get("/auth/gateway/health", headers=AUTH).json()

        assert health()["recovery_connection_id"] is None
        settings.models.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.CLOUD, provider_name=provider_name(second), model="test-model"
        )
        assert health()["state"] == "ok"
        assert health()["recovery_connection_id"] is None
        second.store().delete("gateway.key")
        assert health()["state"] == "needs_key"
        assert health()["recovery_connection_id"] == second.connection_id
        second.store().set("gateway.key", "synthetic-key")
        repo.mark_expired(second)
        assert health()["recovery_connection_id"] == second.connection_id
        gateways[1]["endpoint"] = "https://replacement.example.test/v1"
        profile.write_text(json.dumps({"schemaVersion": 1, "connections": gateways}))
        assert health()["recovery_connection_id"] is None

    def test_health_needs_key_with_an_empty_store(self, client, settings, monkeypatch):
        from chief_of_staff.config import ModelSpec, Provider, Tag

        settings.models.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="chat")
        # This machine may itself carry house keys in its real environment
        # (hard constraint: an env var wins silently, by design) -- delete
        # both so this test exercises "nothing anywhere" rather than whatever
        # happens to be in the developer's own shell.
        monkeypatch.delenv("LEMONADE_AMDOAI_API_KEY", raising=False)
        monkeypatch.delenv(_SECOND_ENV, raising=False)
        response = client.get("/auth/gateway/health", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["state"] == "needs_key"
        providers = {row["provider"]: row for row in body["providers"]}
        assert providers.keys() == {"amdoai", _SECOND_PROVIDER}
        assert providers["amdoai"]["source"] == "none"
        # Every row labelled by its registry name, the default included -- see
        # `GatewayProvider.label`. Asserted as a pair rather than one row,
        # because the defect this replaces was precisely that the two rows
        # disagreed about what kind of name a label is.
        assert providers["amdoai"]["label"] == "amdoai"
        assert providers[_SECOND_PROVIDER]["label"] == _SECOND_PROVIDER

    def test_health_ok_with_every_provider_covered_and_a_reachable_lemonade(
        self, client, fake_credential_backend, monkeypatch
    ):
        # See `test_an_env_var_in_our_own_process_beats_a_stored_key_in_source`:
        # this machine may itself carry a house key, which would otherwise
        # shadow the stored one this test means to exercise.
        monkeypatch.delenv("LEMONADE_AMDOAI_API_KEY", raising=False)
        monkeypatch.delenv(_SECOND_ENV, raising=False)
        fake_credential_backend[("ChiefOfStaff", _KEY_ENTRY)] = "a-key"
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.build_supervisor",
            lambda settings: _FakeSupervisor("http://127.0.0.1:8000"),
        )
        response = client.get("/auth/gateway/health", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        # ONE key covers every provider -- the regression this replaces had
        # each provider needing its own entry, so a single paste left the
        # second one at `none` and the whole install at `needs_key` forever.
        assert body["state"] == "ok"
        providers = {row["provider"]: row for row in body["providers"]}
        assert {row["source"] for row in providers.values()} == {"stored"}
        assert providers["amdoai"]["length"] == len("a-key")
        assert providers["amdoai"]["sha256_12"] == hashlib.sha256(b"a-key").hexdigest()[:12]
        assert {row["key_name"] for row in providers.values()} == {_KEY_NAME}

        # And the grouped view the onboarding screen renders: one paste box.
        assert [item["name"] for item in body["keys"]] == [_KEY_NAME]
        assert body["keys"][0]["source"] == "stored"
        assert [row["provider"] for row in body["keys"][0]["providers"]] == [
            _DEFAULT_PROVIDER,
            _SECOND_PROVIDER,
        ]

    def test_health_unreachable_when_every_provider_has_a_key_but_lemonade_does_not_answer(
        self, client, fake_credential_backend, monkeypatch
    ):
        fake_credential_backend[("ChiefOfStaff", _KEY_ENTRY)] = "a-key"
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.build_supervisor",
            lambda settings: _FakeSupervisor(None),
        )
        response = client.get("/auth/gateway/health", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["state"] == "unreachable"

    def test_needs_key_outranks_unreachable_when_one_provider_has_nothing(
        self, client, settings, fake_credential_backend, monkeypatch
    ):
        """Even with a key missing *and* no reachable Lemonade, the answer is
        `needs_key` -- there is no point reporting "unreachable" about a key
        that was never going to be used.

        Constructed with nothing stored rather than with one provider short:
        with a shared key the providers cannot disagree about the vault, only
        about environment variables, and an env var is not `none`."""
        from chief_of_staff.config import ModelSpec, Provider, Tag

        settings.models.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="chat")
        monkeypatch.delenv("LEMONADE_AMDOAI_API_KEY", raising=False)
        monkeypatch.delenv(_SECOND_ENV, raising=False)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.build_supervisor",
            lambda settings: _FakeSupervisor(None),
        )
        response = client.get("/auth/gateway/health", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["state"] == "needs_key"

    def test_an_env_var_in_our_own_process_beats_a_stored_key_in_source(
        self, client, fake_credential_backend, monkeypatch
    ):
        """`env` > `stored`, strict precedence: lemond, when we spawn it,
        inherits our process environment, so a house key set there is what is
        actually being used, even if a (now-irrelevant) key also sits in the
        vault."""
        fake_credential_backend[("ChiefOfStaff", _KEY_ENTRY)] = "a-vault-key"
        monkeypatch.setenv("LEMONADE_AMDOAI_API_KEY", "house-key")
        monkeypatch.delenv(_SECOND_ENV, raising=False)
        monkeypatch.setattr(
            "chief_of_staff.api.routes.auth.build_supervisor",
            lambda settings: _FakeSupervisor("http://127.0.0.1:8000"),
        )
        response = client.get("/auth/gateway/health", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        providers = {row["provider"]: row for row in body["providers"]}
        assert providers["amdoai"]["source"] == "env"
        assert providers["amdoai"]["env_var"] == "LEMONADE_AMDOAI_API_KEY"
        # No fingerprint leaks out for the vault entry an env var shadows.
        assert providers["amdoai"]["length"] == 0
        assert body["state"] != "needs_key"
        # The variable pins ONE provider, not the key: its sibling still runs
        # on the stored credential, so the paste box must survive.
        assert providers[_SECOND_PROVIDER]["source"] == "stored"
        assert body["keys"][0]["source"] == "stored"

    def test_route_without_a_token_is_401(self, client):
        assert client.get("/auth/gateway/health").status_code == 401
        assert client.post("/auth/gateway", json={"key": "x"}).status_code == 401
        assert client.post("/auth/gateway/forget", json={}).status_code == 401


def test_gmail_connect_validates_before_replacing_one_secret(client, monkeypatch):
    from chief_of_staff.auth.gmail_auth import GmailAuth
    from chief_of_staff.errors import AuthError, CosError

    def verify(email, password):
        assert email == "fixture@gmail.com"
        if password.startswith("bad"):
            raise AuthError("gmail", password)
        if password.startswith("net"):
            raise CosError(password)
        assert password == "abcdefghijklmnop"

    monkeypatch.setattr("chief_of_staff.integrations.gmail_imap.verify_mailbox", verify)

    def submit(email, password):
        return client.post(
            "/auth/gmail", json={"email": email, "app_password": password}, headers=AUTH
        )

    assert submit("fixture@example.test", "abcdefghijklmnop").status_code == 422
    assert GmailAuth().credentials() is None
    assert submit("Fixture@Gmail.com", "abcd efgh ijkl mnop").json() == {"ok": True}
    for password, status_code in [
        ("short", 422),
        ("baddefghijklmnop", 400),
        ("netdefghijklmnop", 503),
    ]:
        response = submit("fixture@gmail.com", password)
        assert response.status_code == status_code
        assert password not in response.text
        assert GmailAuth().credentials() == ("fixture@gmail.com", "abcdefghijklmnop")
