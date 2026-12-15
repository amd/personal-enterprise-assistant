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
from chief_of_staff.connectors.outlook_calendar import OutlookCalendarConnector
from chief_of_staff.connectors.outlook_mail import OutlookMailConnector
from chief_of_staff.integrations.graph import client as graph_client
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


@pytest.fixture
def sync(tmp_path, monkeypatch):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    runs = RunsRepo(conn)
    clock = [100.0]
    calls = []
    responses = [httpx.Response(503, headers={"Retry-After": "120"})]

    def send(_method, path, **kwargs):
        calls.append(path)
        return responses.pop(0)

    monkeypatch.setattr(graph_client, "_DEFERRED_UNTIL", {})
    monkeypatch.setattr(graph_client.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(graph_client.time, "sleep", lambda delay: pytest.fail(f"slept {delay}"))
    monkeypatch.setattr(graph_client, "ssl_context", lambda: True)
    monkeypatch.setattr(graph_client.httpx, "request", send)
    auth = SimpleNamespace(access_token=lambda: "test-token", is_authenticated=lambda: True)
    graph = GraphClient(auth=auth)
    monkeypatch.setattr(graph, "request", REQUEST.__get__(graph))
    healthy = HealthyConnector()

    def run(run_id, *sources):
        return collect(
            compute_window("UTC"),
            items_repo=ItemsRepo(conn),
            scopes_repo=ScopesRepo(conn),
            runs_repo=runs,
            graph=graph,
            run_id=run_id,
            connectors=[*sources, healthy],
            with_chain=False,
            narrate=False,
            review=False,
        )

    return SimpleNamespace(
        run=run, graph=graph, calls=calls, clock=clock, responses=responses,
        runs=runs, conn=conn, healthy=healthy,
    )


def test_long_retry_after_preserves_healthy_results_and_clears_warning_on_recovery(sync):
    onenote = AccountConnector(
        OneNoteConnector(client=sync.graph),
        connection_id="connection",
        account_id="account",
        identity="me@example.com",
        binding="test binding",
    )

    def state():
        return next(row for row in sync.runs.states() if row["source"] == onenote.name)

    first = sync.run("long-retry-after", onenote)
    assert [result.outcome for result in first.results] == [Outcome.FAILED, Outcome.OK]
    assert len(sync.calls) == 1 and "/me/onenote/notebooks/" in sync.calls[0]
    assert sync.conn.execute("SELECT COUNT(*) FROM items WHERE source = 'gmail'").fetchone()[0] == 1
    first_state = state()
    assert first_state["consecutive_failures"] == 1
    assert first_state["last_error"] is not None

    skipped = sync.run("still-deferred", onenote)
    assert [result.outcome for result in skipped.results] == [Outcome.SKIPPED, Outcome.OK]
    assert len(sync.calls) == 1
    assert state()["consecutive_failures"] == 1
    assert state()["last_error"] == first_state["last_error"]

    sync.clock[0] = 220.0
    sync.responses.extend([
        httpx.Response(200, json={"value": []}),
        httpx.Response(200, json={"value": [{"id": "n", "displayName": "Notebook"}]}),
        httpx.Response(200, json={"value": [{"id": "s", "displayName": "Section"}]}),
        httpx.Response(200, json={"value": [{
            "id": "p", "title": "Note", "lastModifiedDateTime": "2026-11-23T12:00:00Z",
        }]}),
        httpx.Response(200, text="<p>Recovered note</p>"),
    ])
    recovered = sync.run("recovered", onenote)
    assert [result.outcome for result in recovered.results] == [Outcome.OK, Outcome.OK]
    assert not sync.responses
    assert state()["consecutive_failures"] == 0
    assert state()["last_error"] is None


def test_identity_retry_after_does_not_block_a_healthy_source(sync):
    for run_id in ("identity-outage", "identity-deferred"):
        result = sync.run(run_id)
        assert result.identity.error
        assert [source.outcome for source in result.results] == [Outcome.OK]
        assert len(sync.calls) == 1
    assert sync.healthy.calls == 2


@pytest.mark.parametrize("connector", [OutlookMailConnector, OutlookCalendarConnector])
def test_account_auth_probe_cannot_hide_the_original_outage(sync, connector):
    source = AccountConnector(
        connector(sync.graph), "work", "id", "me@example.com", binding="test",
        on_expired=lambda: pytest.fail("a temporary outage cannot expire the account"),
    )
    assert sync.run("outage", source).results[0].outcome is Outcome.FAILED
    assert sync.run("deferred", source).results[0].outcome is Outcome.SKIPPED
    assert len(sync.calls) == 1
