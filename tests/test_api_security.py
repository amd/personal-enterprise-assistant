# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Who can reach the local API.

The calendar gate guarantees that a write needs a human approval.
``POST /approvals/{id}/approve`` *is* that approval -- so every check in
``api/security.py`` is load-bearing for M6's guarantee, not just M7's. If a web
page the user happens to have open can reach that route, the gate is decoration.

``TestCsrf`` and ``TestDnsRebinding`` are the two attacks that matter, and they
are tested as the attacker would perform them: a request that looks exactly
like one a browser would send from another site, and one that arrives with a
foreign ``Host`` after a rebound DNS name. Neither needs the attacker to guess
anything.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.responses import StreamingResponse

from chief_of_staff.api.app import create_app
from chief_of_staff.api.security import LOCAL_HOSTS, PUBLIC_PATHS, TAURI_ORIGINS, TOKEN_KEY
from chief_of_staff.config import Settings

TOKEN = "t" * 43


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    """A known token, without touching the real credential store."""
    store: dict[str, str] = {TOKEN_KEY: TOKEN}
    monkeypatch.setattr(
        "chief_of_staff.api.security.SecretStore",
        lambda: type(
            "FakeStore",
            (),
            {
                "get": staticmethod(lambda key: store.get(key)),
                "ensure_random": staticmethod(lambda key, **kw: store.setdefault(key, TOKEN)),
            },
        )(),
    )
    return store


@pytest.fixture
def client(settings):
    with TestClient(
        create_app(settings, with_scheduler=False), base_url="http://127.0.0.1:8765"
    ) as test_client:
        yield test_client


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestToken:
    def test_health_needs_no_token(self, client):
        """The UI must be able to tell 'not up yet' from 'wrong token'."""
        assert client.get("/health").status_code == 200

    def test_health_reveals_nothing_about_the_user(self, client):
        body = client.get("/health").json()
        assert set(body) == {"status", "version"}

    @pytest.mark.parametrize(
        "path", ["/briefing", "/tasks", "/approvals", "/status", "/runs", "/sources"]
    )
    def test_every_other_route_needs_one(self, client, path):
        assert client.get(path).status_code == 401

    def test_a_wrong_token_is_refused(self, client):
        assert client.get("/tasks", headers=auth("x" * 43)).status_code == 401

    def test_a_token_of_the_right_length_but_wrong_value_is_refused(self, client):
        """Constant-time compare, so length alone must not be a signal."""
        assert client.get("/tasks", headers=auth("a" * len(TOKEN))).status_code == 401

    @pytest.mark.parametrize("header", ["", "Bearer", "Basic " + TOKEN, TOKEN])
    def test_a_malformed_authorization_header_is_refused(self, client, header):
        assert client.get("/tasks", headers={"Authorization": header}).status_code == 401

    def test_the_right_token_gets_through(self, client):
        assert client.get("/tasks", headers=auth()).status_code == 200

    def test_a_token_in_the_query_string_does_not_authenticate(self, client):
        """It would end up in history, logs and referrers."""
        assert client.get(f"/tasks?token={TOKEN}").status_code == 401

    def test_no_route_is_public_by_accident(self, client):
        """PUBLIC_PATHS is the whole unauthenticated surface.

        Enumerated from the OpenAPI schema rather than from a list kept by
        hand, so a route added next month is covered without anyone
        remembering to add it here -- and probed with each route's *own*
        method, because a GET against a POST-only route answers 405 from the
        router before any dependency runs, which would read as "reachable".
        """
        reachable = set()
        for path, operations in client.app.openapi()["paths"].items():
            if "{" in path:
                continue
            for method in operations:
                response = client.request(method.upper(), path, json={})
                if response.status_code != 401:
                    reachable.add(f"{method.upper()} {path}")

        assert reachable <= {f"GET {p}" for p in PUBLIC_PATHS}


class TestCsrf:
    """A page on another site must not be able to act on the user's behalf."""

    def test_a_cross_site_post_without_a_token_is_refused(self, client):
        response = client.post(
            "/approvals/prop-abc/approve",
            headers={"Origin": "https://evil.example.com"},
            json={},
        )
        assert response.status_code in (401, 403)

    def test_a_cross_site_origin_is_refused_even_with_a_token(self, client):
        """Defence in depth for the case where the token leaks."""
        response = client.post(
            "/approvals/prop-abc/approve",
            headers={**auth(), "Origin": "https://evil.example.com"},
            json={},
        )
        assert response.status_code == 403

    def test_a_form_post_cannot_approve(self, client):
        """The shape a browser can send cross-site with no preflight at all."""
        response = client.post(
            "/approvals/prop-abc/approve",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            content="proposal_id=prop-abc",
        )
        assert response.status_code in (401, 403)

    def test_cors_is_scoped_not_permissive(self, client):
        """CORS exists -- a real Tauri window needs it -- but its allowlist
        cannot be wider than what LocalOnlyMiddleware already enforces."""
        from chief_of_staff.api.security import allowed_origins

        cors = next(m for m in client.app.user_middleware if m.cls.__name__ == "CORSMiddleware")
        assert set(cors.kwargs["allow_origins"]) == allowed_origins(8765)
        assert cors.kwargs["allow_credentials"] is False
        assert "*" not in cors.kwargs["allow_origins"]

    def test_no_access_control_header_for_a_foreign_origin(self, client):
        """The one origin CORS must never echo back is an attacker's own."""
        response = client.get("/health", headers={"Origin": "https://evil.example.com"})
        assert not [h for h in response.headers if h.lower().startswith("access-control")]

    def test_an_allowed_origin_does_get_the_header(self, client):
        """Proof the middleware is wired, not just present and inert."""
        response = client.get(
            "/health", headers={"Origin": "http://localhost:1420"}
        )
        assert response.headers.get("access-control-allow-origin") == "http://localhost:1420"

    def test_a_preflight_from_the_dev_origin_succeeds_without_a_token(self, client):
        """This is the failure this whole class exists to prevent: `tauri dev`
        loads the webview from the Vite dev server, so a real fetch carrying
        Authorization is cross-origin from the browser's own perspective, and
        the preflight has to succeed before that request is ever sent -- no
        Origin check downstream runs early enough to matter."""
        response = client.options(
            "/briefing",
            headers={
                "Origin": "http://localhost:1420",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == "http://localhost:1420"

    @pytest.mark.parametrize("origin", ["tauri://localhost", "http://localhost:1420"])
    @pytest.mark.parametrize("path", ["/models/rank", "/voice/config"])
    def test_a_put_preflight_succeeds_from_both_real_origins(self, client, origin, path):
        """Every non-simple request the frontend sends is a `PUT`, and a `PUT`
        preflight was answered `400 Disallowed CORS method` while
        `allow_methods` read `["GET", "POST"]` -- so the Models panel could
        not assign a model at all. The fix arrived *incidentally*, in an
        unrelated PR that widened the list for `PUT /voice/config`'s sake, and
        nothing pinned it: the two preflight tests above both name `GET`, a
        method that was never refused, so neither would fail if the list were
        narrowed back tomorrow. This test is what stops that.

        Both origins are covered because this was never a dev-only problem:
        `tauri://localhost` is the packaged build and is just as cross-origin
        from the webview's perspective as the Vite dev server is.
        """
        response = client.options(
            path,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == origin
        assert "PUT" in response.headers.get("access-control-allow-methods", "")

    @pytest.mark.parametrize("origin", ["tauri://localhost", "http://localhost:1420"])
    def test_a_delete_preflight_succeeds_for_the_model_reset(self, client, origin):
        """`DELETE /models/{tag}` is the Models panel's "Reset to default"
        (issue #71). Without `DELETE` in `allow_methods` the preflight fails
        and the button does nothing -- found by clicking it, not by a test."""
        response = client.options(
            "/models/rank",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert response.status_code == 200
        assert "DELETE" in response.headers.get("access-control-allow-methods", "")

    def test_allowed_methods_stay_enumerated(self, client):
        """`allow_methods=["*"]` would make every future preflight pass, which
        is exactly how this regression would be "fixed" a second time -- and it
        would hand a browser `PATCH` against routes that do not want it. The
        list stays explicit; widening it is a deliberate edit.
        """
        cors = next(m for m in client.app.user_middleware if m.cls.__name__ == "CORSMiddleware")
        assert "*" not in cors.kwargs["allow_methods"]
        assert "PUT" in cors.kwargs["allow_methods"]

    def test_a_preflight_from_a_foreign_origin_is_refused(self, client):
        response = client.options(
            "/briefing",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert "access-control-allow-origin" not in response.headers


class TestTauriOrigins:
    """Pins the allowlist to the scheme the *built* app actually sends.

    Not tautological: it does not just check that the entry we added is in
    the set (that would pass even if we'd added the wrong one). It derives
    the expected origin from the same config Tauri itself reads
    (`app.windows.useHttpsScheme` in tauri.conf.json) and from Tauri 2's own
    documented default (`false`), so if a future Tauri upgrade flips that
    default, or someone sets `useHttpsScheme` without updating this
    allowlist, the derivation and the allowlist disagree and this fails
    loudly -- rather than silently 403ing in a packaged build, which is
    exactly how #41 happened.
    """

    @staticmethod
    def _expected_origin() -> str:
        conf_path = (
            Path(__file__).resolve().parents[1]
            / "desktop"
            / "src-tauri"
            / "tauri.conf.json"
        )
        conf = json.loads(conf_path.read_text())
        windows = conf.get("app", {}).get("windows", [{}])
        use_https = any(w.get("useHttpsScheme", False) for w in windows)
        scheme = "https" if use_https else "http"
        return f"{scheme}://tauri.localhost"

    def test_the_v2_windows_origin_the_built_app_sends_is_allowed(self):
        assert self._expected_origin() in TAURI_ORIGINS

    def test_a_request_from_the_actual_built_origin_succeeds(self, client):
        """End-to-end version of the above: not just "is it in the set" but
        "does the server actually let it through"."""
        response = client.get("/health", headers={"Origin": self._expected_origin()})
        assert response.headers.get("access-control-allow-origin") == self._expected_origin()


class TestDnsRebinding:
    """127.0.0.1 is not the same as unreachable."""

    def test_a_foreign_host_header_is_refused(self, client):
        """The attacker's DNS resolves to 127.0.0.1; the Host still says theirs."""
        response = client.get("/health", headers={"Host": "evil.example.com"})
        assert response.status_code == 403

    def test_a_foreign_host_is_refused_even_with_a_token(self, client):
        response = client.get(
            "/tasks", headers={**auth(), "Host": "evil.example.com:8765"}
        )
        assert response.status_code == 403

    @pytest.mark.parametrize("host", sorted(LOCAL_HOSTS))
    def test_every_local_host_spelling_is_accepted(self, client, host):
        assert client.get("/health", headers={"Host": host}).status_code == 200

    def test_a_port_does_not_defeat_the_check(self, client):
        assert client.get("/health", headers={"Host": "127.0.0.1:9999"}).status_code == 200

    def test_a_host_that_merely_contains_localhost_is_refused(self, client):
        """`localhost.evil.com` is the attacker's domain, not ours."""
        response = client.get("/health", headers={"Host": "localhost.evil.com"})
        assert response.status_code == 403


class TestStartupStillFailsLoudly:
    """The worst outcome available in this change, pinned.

    User ASGI middleware is traversed by the ``lifespan`` scope, not only by
    ``http`` -- and this app starts the scheduler in ``lifespan``
    (``api/app.py``, ``jobs.start()``). A catcher that caught everything would
    therefore swallow a startup failure: ``cos serve`` comes up, ``/health``
    answers 200, the UI looks entirely healthy, and the 7am briefing never
    runs, with nothing anywhere raising. That is strictly worse than the
    header-less 500 this middleware exists to fix.

    ``UnhandledErrorMiddleware`` passes any non-``http`` scope straight
    through, which is what keeps this true. Deleting that one line is a silent
    regression, and this is the only test that would notice.
    """

    def test_a_scheduler_that_cannot_start_stops_the_server(self, settings):
        class WontStart:
            def start(self) -> None:
                raise RuntimeError("scheduler failed to start")

            def stop(self) -> None:
                pass

        app = create_app(settings, scheduler=WontStart(), with_scheduler=True)

        # Entering the context manager is what runs `lifespan`. If the
        # exception were swallowed the `with` block would simply be entered and
        # the body would run -- which is the bug this test exists to catch, and
        # is why the assertion is on startup rather than on a later request.
        with pytest.raises(RuntimeError, match="scheduler failed to start"):
            with TestClient(app, base_url="http://127.0.0.1:8765"):
                pass

    def test_the_same_app_does_start_when_the_scheduler_does(self, settings):
        """Otherwise the test above would pass against an app that never
        starts for any reason at all."""

        class Fine:
            started = False

            def start(self) -> None:
                self.started = True

            def stop(self) -> None:
                pass

        jobs = Fine()
        app = create_app(settings, scheduler=jobs, with_scheduler=True)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            assert client.get("/health").status_code == 200
        assert jobs.started


class TestAnUnhandledErrorStillAnswersTheBrowser:
    """A 500 that loses its CORS headers is a 500 the frontend cannot read.

    The browser does not hand a cross-origin response to JavaScript unless it
    carries ``Access-Control-Allow-Origin``, so a server error with the header
    stripped surfaces in the webview as a rejected ``fetch`` -- indistinguishable
    from the backend being down. The real incident was
    ``sqlite3.OperationalError: no such table: run_stages``, which the UI
    reported as "Failed to fetch" while the route was answering 500 the whole
    time.

    ``raise_server_exceptions=False`` is not optional here. By default
    ``TestClient`` re-raises whatever escaped the route, so the 500 these tests
    are about is never produced and the headers never exist to be asserted on --
    which is why no existing test in this repo can observe the bug.
    """

    @pytest.fixture
    def crashing_client(self, settings):
        app = create_app(settings, with_scheduler=False)

        @app.get("/_test_unhandled")
        async def _boom() -> None:
            raise RuntimeError("no such table: run_stages")

        @app.get("/_test_refused")
        async def _refused() -> None:
            raise HTTPException(400, "nope")

        @app.get("/_test_missing")
        async def _missing() -> None:
            raise HTTPException(404, "gone")

        async def _three() -> AsyncIterator[bytes]:
            for chunk in (b"one", b"two", b"three"):
                yield chunk

        @app.get("/_test_stream")
        async def _stream() -> StreamingResponse:
            return StreamingResponse(_three(), media_type="text/plain")

        async def _one_then_fail() -> AsyncIterator[bytes]:
            yield b"one"
            raise RuntimeError("mid-stream")

        @app.get("/_test_half_stream")
        async def _half_stream() -> StreamingResponse:
            return StreamingResponse(_one_then_fail(), media_type="text/plain")

        with TestClient(
            app,
            base_url="http://127.0.0.1:8765",
            raise_server_exceptions=False,
        ) as test_client:
            yield test_client

    def test_a_500_still_carries_the_cors_header(self, crashing_client):
        response = crashing_client.get(
            "/_test_unhandled", headers={**auth(), "Origin": "http://localhost:1420"}
        )
        assert response.status_code == 500
        assert (
            response.headers.get("access-control-allow-origin")
            == "http://localhost:1420"
        )

    def test_a_500_body_is_the_shape_the_client_parses(self, crashing_client):
        """``api.ts`` reads FastAPI's ``{"detail": ...}``; Starlette's default
        500 is the bare string ``Internal Server Error``, which falls through
        to ``response.statusText`` and tells the user nothing."""
        response = crashing_client.get(
            "/_test_unhandled", headers={**auth(), "Origin": "http://localhost:1420"}
        )
        assert response.json()["detail"]

    def test_the_500_body_does_not_leak_the_exception(self, crashing_client):
        """Exception text here carries SQL, paths and -- on ``/auth/*`` --
        credential material. The same reason ``_validation_without_the_input``
        exists on the 422 path."""
        response = crashing_client.get(
            "/_test_unhandled", headers={**auth(), "Origin": "http://localhost:1420"}
        )
        assert "run_stages" not in response.text
        assert "RuntimeError" not in response.text

    def test_the_traceback_still_reaches_the_log(self, crashing_client, caplog):
        """Today the backend log is the *only* place the real error appears,
        because ``ServerErrorMiddleware`` re-raises after responding and uvicorn
        logs that. A catcher that swallows the exception produces no propagation
        at all, so it has to log the traceback itself or diagnosis is lost."""
        with caplog.at_level("ERROR"):
            crashing_client.get(
                "/_test_unhandled",
                headers={**auth(), "Origin": "http://localhost:1420"},
            )
        assert any(
            record.exc_info and "run_stages" in str(record.exc_info[1])
            for record in caplog.records
        )

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("/_test_refused", 400),  # HTTPException raised inside a route
            ("/_test_missing", 404),  # route raising 404 itself
            ("/no_such_route_at_all", 404),  # Starlette's own router 404
            ("/tasks", 401),  # require_token, no Authorization header
        ],
    )
    def test_every_4xx_the_user_actually_hits_carries_the_header(
        self, crashing_client, path, expected
    ):
        """The issue asked whether 4xx is affected too. Measured: no.

        An ``HTTPException`` raised inside a route is caught by FastAPI's own
        ``ExceptionMiddleware``, which sits *below* CORS, and becomes an
        ordinary response that travels out through the CORS wrapper normally.
        Every one of these carried the header before the catcher and carries it
        after; nothing in this change touches the path. The test exists so
        "already fine" stays a measurement rather than a memory.

        The 401 is the one a real user meets most -- an expired or missing
        token -- and it was assumed rather than checked.
        """
        headers = {"Origin": "http://localhost:1420"}
        if expected != 401:
            headers.update(auth())
        response = crashing_client.get(path, headers=headers)
        assert response.status_code == expected
        assert (
            response.headers.get("access-control-allow-origin")
            == "http://localhost:1420"
        )

    def test_an_unconfigured_server_still_carries_the_header_on_its_503(
        self, settings, monkeypatch
    ):
        """The other half of `require_token`: no token stored at all."""
        monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: "")
        with TestClient(
            create_app(settings, with_scheduler=False),
            base_url="http://127.0.0.1:8765",
            raise_server_exceptions=False,
        ) as client:
            response = client.get("/tasks", headers={"Origin": "http://localhost:1420"})
        assert response.status_code == 503
        assert (
            response.headers.get("access-control-allow-origin")
            == "http://localhost:1420"
        )

    def test_a_wrong_host_403_still_carries_the_header(self, crashing_client):
        """A *wrong Host* 403 is not the same as a *foreign Origin* 403. The
        Origin here is ours, so echoing it back reveals nothing -- see the
        foreign-Origin test below for the case where the header must stay
        absent, and do not "unify" the two."""
        response = crashing_client.get(
            "/health",
            headers={"Host": "evil.example.com", "Origin": "http://localhost:1420"},
        )
        assert response.status_code == 403
        assert (
            response.headers.get("access-control-allow-origin")
            == "http://localhost:1420"
        )

    def test_a_stream_that_fails_midway_is_not_answered_twice(self, crashing_client):
        """Once ``http.response.start`` has gone out there is no second
        response to send. This process holds the SSE stream, so a mid-stream
        failure is a real case, not a hypothetical: the catcher must re-raise
        rather than append a second set of headers to a live stream.

        What that looks like from the client, measured: the already-sent 200
        and its ``text/plain`` content type stand, the body is the one chunk
        that made it out, and the JSON error body is nowhere in it. A catcher
        without the ``started`` guard would try to send a second
        ``http.response.start`` here.
        """
        response = crashing_client.get(
            "/_test_half_stream",
            headers={**auth(), "Origin": "http://localhost:1420"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert response.text == "one"
        assert "server_error" not in response.text

    def test_an_intact_stream_is_untouched(self, crashing_client):
        """The other half of the same guard: wrapping ``send`` must not change
        a stream that completes."""
        response = crashing_client.get(
            "/_test_stream", headers={**auth(), "Origin": "http://localhost:1420"}
        )
        assert response.status_code == 200
        assert response.text == "onetwothree"
        assert (
            response.headers.get("access-control-allow-origin")
            == "http://localhost:1420"
        )

    def test_a_foreign_origin_still_gets_nothing(self, crashing_client):
        """Making the error visible must not make it visible to everyone.

        Measured, not assumed: a foreign ``Origin`` is refused 403 by
        ``LocalOnlyMiddleware`` and never reaches the route at all, so there is
        no 500 for it to read -- and the catcher, sitting inside that
        middleware, never runs. Asserted here because a catcher placed *outside*
        ``LocalOnlyMiddleware`` would turn this into a 500 carrying a body, and
        that would be a widening nobody asked for.
        """
        response = crashing_client.get(
            "/_test_unhandled",
            headers={**auth(), "Origin": "https://evil.example.com"},
        )
        assert response.status_code == 403
        assert not [
            h for h in response.headers if h.lower().startswith("access-control")
        ]


class TestNoTokenConfigured:
    def test_an_unconfigured_server_refuses_rather_than_admitting_everyone(
        self, settings, monkeypatch
    ):
        """An empty stored token must not authenticate an empty header."""
        monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: "")
        with TestClient(
            create_app(settings, with_scheduler=False), base_url="http://127.0.0.1:8765"
        ) as client:
            assert client.get("/tasks").status_code == 503
            assert client.get("/tasks", headers={"Authorization": "Bearer "}).status_code == 503


def test_shutdown_requires_local_authenticated_request(settings):
    shutdown = Mock()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    app = create_app(settings, with_scheduler=False)
    app.state.request_shutdown = shutdown
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/internal/shutdown").status_code == 401
        assert client.post(
            "/internal/shutdown",
            headers={**auth, "Origin": "https://example.com"},
        ).status_code == 403
        shutdown.assert_not_called()
        assert client.post("/internal/shutdown", headers=auth).status_code == 202
        shutdown.assert_called_once_with()
