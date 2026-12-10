# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Outlook changes through collection, persistence, and the authenticated agenda API."""

from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from chief_of_staff.api import security
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.auth.graph_auth import GraphAuth
from chief_of_staff.briefing import collect as collector
from chief_of_staff.config import Settings
from chief_of_staff.connectors.outlook_calendar import PREFER, OutlookCalendarConnector
from chief_of_staff.errors import UpstreamError
from chief_of_staff.integrations.graph.client import GraphClient
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo
from chief_of_staff.storage.scopes_repo import ScopesRepo
from chief_of_staff.time_utils import Window, isoformat, parse_iso

NOW = datetime(2026, 11, 18, 18, tzinfo=UTC)
ME = "calendar-owner@example.test"


def event(event_id="appointment", *, hours=1, **overrides):
    start = NOW + timedelta(hours=hours)
    payload = {
        "id": event_id,
        "subject": "Synthetic calendar appointment",
        "start": {"dateTime": isoformat(start), "timeZone": "UTC"},
        "end": {"dateTime": isoformat(start + timedelta(minutes=30)), "timeZone": "UTC"},
        "attendees": [],
        "isOrganizer": True,
        "isCancelled": False,
        "responseStatus": {"response": "organizer"},
        "lastModifiedDateTime": "2026-11-18T16:00:00Z",
        "location": {"displayName": "Original location"},
    }
    payload.update(overrides)
    return payload


class SnapshotGraph(GraphClient):
    def __init__(self):
        auth = Mock(spec=GraphAuth)
        auth.is_authenticated.return_value = True
        super().__init__(auth=auth)
        self.events = []
        self.calls = []
        self.error = None
        self.selected = []

    def request(self, method, path, *, params=None, json_body=None, extra_headers=None):
        assert method == "GET", "Calendar sync must never write to Outlook"
        if path == "/me":
            return {"mail": ME}
        self.calls.append((path, extra_headers))
        if self.error:
            raise self.error
        if params:
            assert path == "/me/calendarView"
            start = parse_iso(params["startDateTime"])
            end = parse_iso(params["endDateTime"])
            self.selected = sorted(
                [
                    deepcopy(row)
                    for row in self.events
                    if parse_iso(row["start"]["dateTime"]) < end
                    and parse_iso(row["end"]["dateTime"]) > start
                ],
                key=lambda row: row["start"]["dateTime"],
            )
        offset = int(parse_qs(urlsplit(path).query).get("offset", ["0"])[0])
        page = {"value": self.selected[offset : offset + 2]}
        if offset + 2 < len(self.selected):
            page["@odata.nextLink"] = f"/me/calendarView?offset={offset + 2}"
        return page


@pytest.fixture
def sync_app(tmp_path, monkeypatch):
    graph = SnapshotGraph()
    connector = OutlookCalendarConnector(graph)
    monkeypatch.setattr(collector, "for_collection", lambda *_: [connector])
    token = "calendar-sync-regression-token"
    monkeypatch.setattr(security, "current_token", lambda: token)
    settings = Settings(data_dir=tmp_path, timezone="America/Los_Angeles", api_port=8765)
    with closing(connect(settings.db_path)) as db:
        migrate(db)
        repo = ItemsRepo(db)
        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        run = 0

        def sync(snapshot, *, max_items=200):
            nonlocal run
            run += 1
            graph.events = snapshot
            result = collector.collect(
                Window(NOW - timedelta(days=1), NOW, 24, "manual"),
                items_repo=repo,
                scopes_repo=ScopesRepo(db),
                runs_repo=RunsRepo(db),
                graph=graph,
                run_id=f"calendar-change-{run}",
                with_chain=False,
                narrate=False,
                review=False,
                max_items=max_items,
            )
            return result

        with (
            freeze_time(NOW),
            TestClient(
                app,
                base_url="http://127.0.0.1:8765",
                headers={"Authorization": f"Bearer {token}"},
            ) as client,
        ):
            yield sync, client, repo, graph


def agenda(client):
    response = client.get("/calendar/events")
    assert response.status_code == 200, response.text
    return {row["event_id"]: row for row in response.json()}


def test_create_then_identical_resync_has_one_api_event_and_no_revision(sync_app):
    sync, client, repo, _ = sync_app
    payload = event()
    sync([payload])
    assert agenda(client)[payload["id"]]["attendees"] == []
    sync([payload])
    assert len(agenda(client)) == repo.count() == 1
    assert repo.revisions_for(f"outlook_calendar:event:{payload['id']}") == []


@pytest.mark.parametrize("change", ["move", "move_next_day", "rename", "location", "cancel"])
def test_outlook_change_refreshes_existing_appointment_without_duplicates(sync_app, change):
    sync, client, repo, _ = sync_app
    original = event()
    control = event("control", hours=5)
    sync([original, control])
    before = agenda(client)
    key = f"outlook_calendar:event:{original['id']}"
    cluster = repo.get(key)["cluster_key"]
    updated = deepcopy(original)
    updated["lastModifiedDateTime"] = "2026-11-18T17:00:00Z"
    if change in {"move", "move_next_day"}:
        moved = event(hours=3 if change == "move" else 27)
        updated.update(start=moved["start"], end=moved["end"])
    elif change == "rename":
        updated["subject"] = "Renamed appointment"
    elif change == "location":
        updated["location"] = {"displayName": "Updated location"}
    else:
        updated["isCancelled"] = True
    sync([updated, control])
    visible = agenda(client)
    assert set(visible) == {original["id"], control["id"]}
    assert visible[control["id"]] == before[control["id"]]
    changed = visible[original["id"]]
    assert changed["subject"] == updated["subject"]
    assert changed["starts_at"] == updated["start"]["dateTime"]
    assert changed["ends_at"] == updated["end"]["dateTime"]
    assert changed["location"] == updated["location"]["displayName"]
    assert changed["is_cancelled"] is updated["isCancelled"]
    assert repo.count() == 2
    assert repo.get(key)["cluster_key"] == cluster
    assert len(repo.revisions_for(key)) == 1
    sync([updated, control])
    assert agenda(client) == visible
    assert repo.count() == 2
    assert len(repo.revisions_for(key)) == 1


def test_pages_preserve_utc_and_recurring_instances_remain_distinct(sync_app):
    sync, client, repo, graph = sync_app
    instances = [
        event(f"occurrence-{n}", hours=n, seriesMasterId="series", type="occurrence")
        for n in range(1, 4)
    ]
    sync(instances)
    assert len(graph.calls) == 2
    assert all(headers == PREFER for _, headers in graph.calls)
    assert set(agenda(client)) == {row["id"] for row in instances}
    assert (
        len({repo.get(f"outlook_calendar:event:{row['id']}")["cluster_key"] for row in instances})
        == 1
    )


def test_fetch_failure_keeps_previous_appointments(sync_app):
    sync, client, repo, graph = sync_app
    sync([event()])
    before = agenda(client)
    graph.error = UpstreamError("graph", 503, "Synthetic outage")
    result = sync([])
    assert not result.results[0].ok
    assert "Synthetic outage" in result.results[0].error
    assert agenda(client) == before
    assert repo.count() == 1


def test_capped_fetch_keeps_appointments_not_returned_in_the_page(sync_app):
    sync, client, repo, _ = sync_app
    snapshot = [event(f"appointment-{n}", hours=n) for n in range(1, 5)]
    sync(snapshot)
    before = agenda(client)
    result = sync(snapshot, max_items=2)
    assert len(result.results[0].items) == 2
    assert agenda(client) == before
    assert repo.count() == 4
