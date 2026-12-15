# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The sync boundary applies Graph's shorter outage policy per source."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from chief_of_staff.briefing.collect import collect
from chief_of_staff.connectors.account_collection import AccountConnector
from chief_of_staff.connectors.base import FetchResult, Item, Outcome
from chief_of_staff.connectors.onenote import OneNoteConnector
from chief_of_staff.integrations.graph.client import GraphClient
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo
from chief_of_staff.storage.scopes_repo import ScopesRepo
from chief_of_staff.time_utils import compute_window, utc_now

REQUEST = GraphClient.request


class HealthyConnector:
    name = "gmail"

    def __init__(self) -> None:
        self.calls = 0

    def fetch(self, _ctx) -> FetchResult:
        self.calls += 1
        return FetchResult(
            source=self.name,
            items=[
                Item(
                    source=self.name,
                    kind="message",
                    external_id="healthy",
                    title="Healthy source",
                    created_at=utc_now(),
                )
            ],
        )


@pytest.fixture(autouse=True)
def clear_sync_deferrals():
    from chief_of_staff.integrations.graph import client as graph_client

    with graph_client._DEFERRED_LOCK:
        graph_client._DEFERRED_UNTIL.clear()
    yield
    with graph_client._DEFERRED_LOCK:
        graph_client._DEFERRED_UNTIL.clear()


def test_long_graph_retry_after_defers_only_that_source_and_recovery_clears_warning(
    tmp_path, monkeypatch
):
    """A OneNote outage must not delay Gmail or leave a stale health warning."""
    from chief_of_staff.integrations.graph import client as graph_client

    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    items = ItemsRepo(conn)
    runs = RunsRepo(conn)
    scopes = ScopesRepo(conn)
    clock = [100.0]
    monkeypatch.setattr(graph_client.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(graph_client, "ssl_context", lambda: True)

    calls: list[str] = []
    responses: list[httpx.Response] = [
        httpx.Response(503, json={}, headers={"Retry-After": "120"}),
    ]

    def send(_method: str, path: str, **_kwargs: object) -> httpx.Response:
        calls.append(path)
        return responses.pop(0)

    monkeypatch.setattr(graph_client.httpx, "request", send)
    monkeypatch.setattr(graph_client.time, "sleep", lambda _delay: None)

    graph = GraphClient(auth=SimpleNamespace(access_token=lambda: "test-token"))
    monkeypatch.setattr(graph, "request", REQUEST.__get__(graph))
    onenote = AccountConnector(
        OneNoteConnector(client=graph),
        connection_id="connection",
        account_id="account",
        identity="me@example.com",
        binding="test binding",
    )

    def run(run_id: str):
        return collect(
            compute_window("UTC"),
            items_repo=items,
            scopes_repo=scopes,
            runs_repo=runs,
            graph=None,
            run_id=run_id,
            connectors=[onenote, HealthyConnector()],
            with_chain=False,
            narrate=False,
            review=False,
        )

    first = run("long-retry-after")
    assert [result.outcome for result in first.results] == [Outcome.FAILED, Outcome.OK]
    assert calls == ["https://graph.microsoft.com/v1.0/me/onenote/notebooks/getRecentNotebooks(includePersonalNotebooks=true)"]
    assert conn.execute("SELECT COUNT(*) FROM items WHERE source = 'gmail'").fetchone()[0] == 1
    first_state = {row["source"]: row for row in runs.states()}[onenote.name]
    assert first_state["consecutive_failures"] == 1
    assert first_state["last_error"] is not None

    skipped = run("still-deferred")
    assert [result.outcome for result in skipped.results] == [Outcome.SKIPPED, Outcome.OK]
    assert len(calls) == 1, "the deferred OneNote source must not call Graph early"
    deferred_state = {row["source"]: row for row in runs.states()}[onenote.name]
    assert deferred_state["consecutive_failures"] == 1
    assert deferred_state["last_error"] == first_state["last_error"]

    clock[0] = 220.0
    responses.extend([
        httpx.Response(200, json={"value": []}),
        httpx.Response(200, json={"value": [{"id": "n", "displayName": "Notebook"}]}),
        httpx.Response(200, json={"value": [{"id": "s", "displayName": "Section"}]}),
        httpx.Response(200, json={"value": [{
            "id": "p", "title": "Note", "lastModifiedDateTime": "2026-11-23T12:00:00Z",
        }]}),
        httpx.Response(200, text="<p>Recovered note</p>"),
    ])
    recovered = run("recovered")
    assert [result.outcome for result in recovered.results] == [Outcome.OK, Outcome.OK]
    recovered_state = {row["source"]: row for row in runs.states()}[onenote.name]
    assert recovered_state["consecutive_failures"] == 0
    assert recovered_state["last_error"] is None


def test_identity_retry_after_does_not_block_a_healthy_source(tmp_path, monkeypatch):
    """Identity has its own defer key, so an outage cannot block source work."""
    from chief_of_staff.integrations.graph import client as graph_client

    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    items = ItemsRepo(conn)
    scopes = ScopesRepo(conn)
    clock = [100.0]
    monkeypatch.setattr(graph_client.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(graph_client, "ssl_context", lambda: True)
    monkeypatch.setattr(graph_client.time, "sleep", lambda _delay: None)

    calls: list[str] = []
    responses = [httpx.Response(503, json={}, headers={"Retry-After": "120"})]

    def send(_method: str, path: str, **_kwargs: object) -> httpx.Response:
        calls.append(path)
        return responses.pop(0)

    monkeypatch.setattr(graph_client.httpx, "request", send)
    graph = GraphClient(
        auth=SimpleNamespace(access_token=lambda: "test-token", is_authenticated=lambda: True)
    )
    monkeypatch.setattr(graph, "request", REQUEST.__get__(graph))
    healthy = HealthyConnector()

    def run(run_id: str):
        return collect(
            compute_window("UTC"),
            items_repo=items,
            scopes_repo=scopes,
            graph=graph,
            run_id=run_id,
            connectors=[healthy],
            with_chain=False,
            narrate=False,
            review=False,
        )

    first = run("identity-outage")
    assert first.identity.error
    assert [result.outcome for result in first.results] == [Outcome.OK]
    assert len(calls) == 1

    second = run("identity-deferred")
    assert second.identity.error
    assert [result.outcome for result in second.results] == [Outcome.OK]
    assert len(calls) == 1, "the deferred identity check must not call Graph early"
    assert healthy.calls == 2
