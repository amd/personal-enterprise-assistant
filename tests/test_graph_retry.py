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

    monkeypatch.setattr(mod.httpx, "request", send)
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)
    monkeypatch.setattr(mod, "emit", lambda name, **data: events.append((name, data)))
    monkeypatch.setattr(mod, "ssl_context", lambda: True)
    return client, responses, sleeps, events


def response(status, retry_after=None):
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return httpx.Response(status, json={"value": []}, headers=headers)


def download_response(status, retry_after=None, content=b"document"):
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return httpx.Response(status, content=content, headers=headers)


@pytest.fixture
def graph_download(monkeypatch):
    """Exercise the real content-download path with no network access."""
    from chief_of_staff.integrations.graph import client as mod

    responses = []
    calls = []
    auth = SimpleNamespace(access_token=lambda: "test-token")
    client = GraphClient(auth=auth)

    def get(url, **kwargs):
        calls.append((url, kwargs))
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(mod.httpx, "get", get)
    monkeypatch.setattr(mod, "ssl_context", lambda: True)
    return client, responses, calls


@pytest.fixture(autouse=True)
def clear_sync_deferrals():
    """A Retry-After is process-local, so one test must not delay another."""
    from chief_of_staff.integrations.graph import client as mod

    with mod._DEFERRED_LOCK:
        mod._DEFERRED_UNTIL.clear()
    yield
    with mod._DEFERRED_LOCK:
        mod._DEFERRED_UNTIL.clear()


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_server_delay_is_not_capped_and_retry_recovers(retry, status):
    client, responses, sleeps, events = retry
    responses.extend([response(status, "120"), response(200)])
    assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}
    assert sleeps == [120]
    assert events[0][1] == {"status": status, "attempt": 1, "delay_s": 120}


def test_sync_retries_one_short_503_and_recovers(retry):
    client, responses, sleeps, events = retry
    responses.extend([response(503), response(200)])

    with sync_retry_scope("onenote"):
        assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}

    assert sleeps == [1]
    assert events[0][1] == {"status": 503, "attempt": 1, "delay_s": 1}


@pytest.mark.parametrize("responses_to_send", [
    [response(503), response(503)],
    [response(503), response(504)],
])
def test_sync_stops_after_one_503_retry(retry, responses_to_send):
    client, responses, sleeps, _ = retry
    responses.extend(responses_to_send)

    with sync_retry_scope("onenote"), pytest.raises(UpstreamError) as error:
        REQUEST(client, "GET", "/me/onenote/notebooks")

    assert error.value.status == responses_to_send[-1].status_code
    assert sleeps == [1]
    assert responses == []


def test_sync_stops_an_initial_504_without_retrying(retry):
    client, responses, sleeps, _ = retry
    responses.append(response(504))

    with sync_retry_scope("onenote"), pytest.raises(UpstreamError) as error:
        REQUEST(client, "GET", "/me/onenote/notebooks")

    assert error.value.status == 504
    assert sleeps == []
    assert responses == []


def test_sync_download_defers_a_long_503_until_its_deadline(graph_download, monkeypatch):
    from chief_of_staff.integrations.graph import client as mod

    client, responses, calls = graph_download
    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    path = "/drives/drive/items/item/content"
    responses.extend([download_response(503, "120"), download_response(200, content=b"recovered")])

    with sync_retry_scope("shared"), pytest.raises(UpstreamError) as error:
        DOWNLOAD(client, path)
    assert error.value.status == 503
    assert len(calls) == 1

    clock[0] = 219.0
    with sync_retry_scope("shared"), pytest.raises(UpstreamError):
        DOWNLOAD(client, path)
    assert len(calls) == 1, "the deferred source must not download early"

    clock[0] = 220.0
    with sync_retry_scope("shared"):
        assert DOWNLOAD(client, path) == b"recovered"
    assert len(calls) == 2


def test_download_outside_sync_keeps_its_single_attempt_behavior(graph_download):
    client, responses, calls = graph_download
    path = "/drives/drive/items/item/content"
    responses.extend([download_response(503, "120"), download_response(200, content=b"next")])

    with pytest.raises(UpstreamError) as error:
        DOWNLOAD(client, path)
    assert error.value.status == 503
    assert len(calls) == 1

    with sync_retry_scope("shared"):
        assert DOWNLOAD(client, path) == b"next"
    assert len(calls) == 2


def test_sync_download_504_exits_immediately_without_a_deferral(graph_download):
    client, responses, calls = graph_download
    path = "/drives/drive/items/item/content"
    responses.extend([download_response(504), download_response(200, content=b"next")])

    with sync_retry_scope("shared"), pytest.raises(UpstreamError) as error:
        DOWNLOAD(client, path)
    assert error.value.status == 504
    assert len(calls) == 1

    with sync_retry_scope("shared"):
        assert DOWNLOAD(client, path) == b"next"
    assert len(calls) == 2


def test_sync_defers_a_long_503_retry_after_until_its_deadline(retry, monkeypatch):
    from chief_of_staff.integrations.graph import client as mod

    client, responses, sleeps, _ = retry
    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    responses.extend([response(503, "120"), response(200)])

    with sync_retry_scope("onenote"), pytest.raises(UpstreamError) as error:
        REQUEST(client, "GET", "/me/onenote/notebooks")
    assert error.value.status == 503
    assert sleeps == []

    clock[0] = 219.0
    with sync_retry_scope("onenote"), pytest.raises(UpstreamError):
        REQUEST(client, "GET", "/me/onenote/notebooks")
    assert len(responses) == 1, "the deferred source must not call Graph early"

    clock[0] = 220.0
    with sync_retry_scope("onenote"):
        assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}
    assert responses == []


def test_sync_honours_a_long_retry_after_on_the_terminal_second_503(retry, monkeypatch):
    from chief_of_staff.integrations.graph import client as mod

    client, responses, sleeps, _ = retry
    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    responses.extend([response(503), response(503, "120")])

    with sync_retry_scope("onenote"), pytest.raises(UpstreamError) as error:
        REQUEST(client, "GET", "/me/onenote/notebooks")

    assert error.value.status == 503
    assert sleeps == [1]
    clock[0] = 219.0
    with sync_retry_scope("onenote"), pytest.raises(UpstreamError):
        REQUEST(client, "GET", "/me/onenote/notebooks")


def test_sync_does_not_let_a_429_reset_the_503_retry_budget(retry):
    client, responses, sleeps, _ = retry
    responses.extend([response(503), response(429, "0"), response(503)])

    with sync_retry_scope("onenote"), pytest.raises(UpstreamError) as error:
        REQUEST(client, "GET", "/me/onenote/notebooks")

    assert error.value.status == 503
    assert sleeps == [1, 0]
    assert responses == []


def test_sync_gives_a_503_its_short_retry_after_a_429(retry):
    client, responses, sleeps, _ = retry
    responses.extend([response(429, "0"), response(503), response(200)])

    with sync_retry_scope("onenote"):
        assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}

    assert sleeps == [0, 1]


def test_sync_keeps_the_existing_long_429_wait(retry):
    client, responses, sleeps, _ = retry
    responses.extend([response(429, "120"), response(200)])

    with sync_retry_scope("onenote"):
        assert REQUEST(client, "GET", "/me/onenote/notebooks") == {"value": []}

    assert sleeps == [120]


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
