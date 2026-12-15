# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise the real retry loop with fake HTTP responses and a recorded clock."""

from types import SimpleNamespace

import httpx
import pytest
from freezegun import freeze_time

from chief_of_staff.errors import AuthError, RateLimited, UpstreamError
from chief_of_staff.integrations.graph.client import GraphClient, sync_retry_scope

# conftest blocks request() globally. Capture the real method at collection,
# and call it only after replacing HTTP, auth and sleep in the fixture below.
REQUEST = GraphClient.request
DOWNLOAD = GraphClient.download


@pytest.fixture
def retry(monkeypatch):
    from chief_of_staff.integrations.graph import client as mod

    responses = []
    sleeps = []
    events = []
    auth = SimpleNamespace(access_token=lambda: "test-token")
    client = GraphClient(auth=auth)

    def send(*args, **kwargs):
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(mod, "_DEFERRED_UNTIL", {})
    monkeypatch.setattr(mod.httpx, "request", send)
    monkeypatch.setattr(mod.httpx, "get", send)
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)
    monkeypatch.setattr(mod, "emit", lambda name, **data: events.append((name, data)))
    monkeypatch.setattr(mod, "ssl_context", lambda: True)
    return client, responses, sleeps, events


def response(status, retry_after=None):
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return httpx.Response(status, json={"value": []}, headers=headers)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_server_delay_is_not_capped_and_retry_recovers(retry, status):
    client, responses, sleeps, events = retry
    responses.extend([response(status, "120"), response(200)])
    assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}
    assert sleeps == [120]
    assert events[0][1] == {"status": status, "attempt": 1, "delay_s": 120}


def test_deferred_graph_name_lookup_keeps_teams_messages(retry, monkeypatch):
    from chief_of_staff.briefing.collect import Identity, fetch_all_sources
    from chief_of_staff.connectors.teams import TeamsConnector
    from test_teams import ME_ID, WINDOW, FakeSkype, dm, mine

    graph, responses, sleeps, _ = retry
    monkeypatch.setattr(graph, "request", REQUEST.__get__(graph))
    responses.extend([response(503, "120"), response(200)])
    skype = FakeSkype([dm(mine("2"))], me=ME_ID)
    teams = TeamsConnector(skype, graph)
    scopes = SimpleNamespace(refs_for=lambda name: [])
    for _ in range(2):
        results, _windows = fetch_all_sources(
            WINDOW, Identity(chain_ids={ME_ID: 0}), scopes, connectors=[teams],
        )
        assert results[0].ok and len(results[0].items) == 1
        assert results[0].stats["title_lookup_failed"] == 1
    assert len(skype.history_calls) == 2
    assert len(responses) == 1
    assert sleeps == []


@pytest.mark.parametrize(("sequence", "waits"), [
    ([503, 200], [1]),
    ([503, 503], [1]),
    ([503, 504], [1]),
    ([504], []),
    ([503, 429, 503], [1, 120]),
    ([429, 503, 200], [120, 1]),
    ([429, 200], [120]),
    ([500, 502, 200], [1, 2]),
])
def test_sync_retry_budget(retry, sequence, waits):
    client, responses, sleeps, events = retry
    responses.extend(response(code, "120" if code == 429 else None) for code in sequence)
    with sync_retry_scope("onenote"):
        if sequence[-1] == 200:
            assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}
        else:
            with pytest.raises(UpstreamError) as error:
                REQUEST(client, "GET", "/me/onenote/notebooks")
            assert error.value.status == sequence[-1]
    assert sleeps == waits
    assert not responses
    if waits:
        assert events[0][1] == {"status": sequence[0], "attempt": 1, "delay_s": waits[0]}


@pytest.mark.parametrize("path", ["request", "download", "second_503"])
def test_long_503_defers_only_the_affected_account_until_the_deadline(retry, path):
    client, responses, sleeps, _ = retry

    def read():
        if path == "download":
            return DOWNLOAD(client, "/drives/drive/items/item/content")
        return REQUEST(client, "GET", "/me/messages")

    if path == "second_503":
        responses.append(response(503))
    responses.extend([response(503, "120"), response(200), response(200)])
    with freeze_time("2026-11-23 12:00:00+00:00") as clock:
        with sync_retry_scope("account/a/shared"), pytest.raises(UpstreamError) as error:
            read()
        assert error.value.status == 503
        assert sleeps == ([1] if path == "second_503" else [])
        with sync_retry_scope("account/b/shared"):
            assert read()
        clock.tick(119)
        with sync_retry_scope("account/a/shared"), pytest.raises(UpstreamError):
            read()
        assert len(responses) == 1
        clock.tick(1)
        with sync_retry_scope("account/a/shared"):
            assert read()
        assert not responses


@pytest.mark.parametrize("status", [503, 504])
def test_download_single_attempt_and_no_unwanted_deferral(retry, status):
    from contextlib import nullcontext

    client, responses, sleeps, _ = retry
    responses.extend([response(status, "120"), httpx.Response(200, content=b"next")])
    # A standalone 503 or a sync 504 must leave the next sync eligible.
    scope = nullcontext() if status == 503 else sync_retry_scope("shared")
    with scope, pytest.raises(UpstreamError) as error:
        DOWNLOAD(client, "/content")
    assert error.value.status == status
    assert len(responses) == 1
    with sync_retry_scope("shared"):
        assert DOWNLOAD(client, "/content") == b"next"
    assert not sleeps


def test_standalone_safe_fetch_keeps_graphs_existing_retry_budget(retry, monkeypatch):
    from chief_of_staff.connectors.base import FetchContext, FetchResult
    from chief_of_staff.connectors.registry import safe_fetch
    from chief_of_staff.time_utils import Window, utc_now

    client, responses, sleeps, _ = retry
    responses.extend([response(503, "120"), response(200)])
    monkeypatch.setattr(client, "request", REQUEST.__get__(client))

    class Connector:
        name = "onenote"

        def fetch(self, _ctx) -> FetchResult:
            client.get("/me/onenote/notebooks")
            return FetchResult(source=self.name)

    now = utc_now()
    result = safe_fetch(
        Connector(),
        FetchContext(window=Window(now, now, 0, "manual"), me="me@example.com"),
    )

    assert result.ok
    assert sleeps == [120]


@pytest.mark.parametrize("header", [None, "bad", "-5", "nan", "inf"])
def test_invalid_delay_uses_bounded_exponential_backoff(retry, header):
    client, *_ = retry
    assert client._sleep_for(2, header) == 4
    assert client._sleep_for(10, header) == 30


@freeze_time("2026-11-23 12:00:00+00:00")
@pytest.mark.parametrize("header", [
    "Mon, 23 Nov 2026 12:02:00 GMT",
    "Monday, 23-Nov-26 12:02:00 GMT",
    "Mon Nov 23 12:02:00 2026",
])
def test_http_date_retry_after_is_honoured(retry, header):
    client, responses, sleeps, _ = retry
    responses.extend([
        response(503, header), response(200),
    ])
    REQUEST(client, "GET", "/me/onenote/notebooks")
    assert sleeps == [120]
    assert client._sleep_for(0, "Mon, 23 Nov 2026 11:59:00 GMT") == 0


@pytest.mark.parametrize("status, error", [(429, RateLimited), (503, UpstreamError)])
def test_exhausted_retries_stop_without_a_final_sleep(retry, status, error):
    client, responses, sleeps, events = retry
    responses.extend(response(status) for _ in range(5))
    with pytest.raises(error):
        REQUEST(client, "GET", "/me/onenote/notebooks")
    assert sleeps == [1, 2, 4, 8]
    assert len(events) == 4
    assert responses == []


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_not_retried(retry, status):
    client, responses, sleeps, events = retry
    responses.append(response(status))
    with pytest.raises(AuthError):
        REQUEST(client, "GET", "/me/onenote/notebooks")
    assert sleeps == events == []


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("recovers", [True, False])
def test_onenote_fetch_through_real_graph_retry_loop(retry, monkeypatch, status, recovers):
    from chief_of_staff.connectors.base import FetchContext, Outcome
    from chief_of_staff.connectors.onenote import OneNoteConnector
    from chief_of_staff.time_utils import Window, utc_now

    client, responses, sleeps, events = retry
    monkeypatch.setattr(client, "request", REQUEST.__get__(client))
    for rows in (
        [],  # no shared sites
        [{"id": "n", "displayName": "Notebook"}],
        [{"id": "s", "displayName": "Section"}],
        [{"id": "p", "title": "Note", "lastModifiedDateTime": "2026-11-23T12:00:00Z"}],
    ):
        responses.append(httpx.Response(200, json={"value": rows}))
    responses.extend(response(status, "60") for _ in range(1 if recovers else 5))
    if recovers:
        responses.append(httpx.Response(200, text="<p>Page content</p>"))

    now = utc_now()
    ctx = FetchContext(
        window=Window(start=now, end=now, lookback_hours=24, reason="manual"),
        me="me@example.com",
    )
    result = OneNoteConnector(client=client).fetch(ctx)
    assert result.outcome is (Outcome.OK if recovers else Outcome.PARTIAL)
    assert [item.body for item in result.items] == (["Page content"] if recovers else [])
    assert result.stats["failed"] == (0 if recovers else 1)
    assert sleeps == ([60] if recovers else [60, 60, 60, 60])
    assert all(data["status"] == status for _, data in events)
    assert not responses


def test_retry_log_records_attempts_without_user_data(retry, monkeypatch):
    from chief_of_staff.integrations.graph import client as mod

    client, responses, _, _ = retry
    records = []
    monkeypatch.setattr(mod, "record", lambda event, **fields: records.append(fields))
    responses.extend([httpx.ConnectError("private"), response(429, "3"), response(200)])
    REQUEST(client, "GET", "/me/messages/private?token=secret")
    assert [r["attempt"] for r in records] == [1, 2, 3]
    assert [r["outcome"] for r in records] == ["retry", "retry", "recovered"]
    assert records[0]["exception_type"] == "ConnectError"
    assert records[1]["delay_s"] == 3
    assert all(r["endpoint"] == "messages" and r["duration_ms"] >= 0 for r in records)
    assert "private" not in str(records) and "secret" not in str(records)
