# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Issue #185: a deleted Outlook appointment must not linger in Agenda."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from chief_of_staff.api import security
from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, settings_dep
from chief_of_staff.api.routes import calendar
from chief_of_staff.auth.graph_auth import GraphAuth
from chief_of_staff.briefing import collect as collector
from chief_of_staff.config import Settings
from chief_of_staff.connectors.base import Outcome
from chief_of_staff.connectors.outlook_calendar import OutlookCalendarConnector
from chief_of_staff.errors import UpstreamError
from chief_of_staff.integrations.graph.client import GraphClient
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.runs_repo import RunsRepo
from chief_of_staff.storage.scopes_repo import ScopesRepo
from chief_of_staff.time_utils import Window

DELETED = "deleted-appointment"
KEPT = "unrelated-appointment"
ME = "calendar-owner@example.test"
EVENTS = {
    DELETED: {
        "id": DELETED,
        "subject": "Dentist",
        "start": {"dateTime": "2026-11-18T15:00:00", "timeZone": "UTC"},
        "end": {"dateTime": "2026-11-18T15:30:00", "timeZone": "UTC"},
    },
    KEPT: {
        "id": KEPT,
        "subject": "Project check-in",
        "start": {"dateTime": "2026-11-18T16:00:00", "timeZone": "UTC"},
        "end": {"dateTime": "2026-11-18T16:30:00", "timeZone": "UTC"},
    },
}


class FakeCalendarGraph(GraphClient):
    """Serve the current calendar view; deletion changes only the upstream data."""

    def __init__(self):
        auth = Mock(spec=GraphAuth)
        auth.is_authenticated.return_value = True
        super().__init__(auth=auth)
        self.events = EVENTS.copy()
        self.lookup_status = 404
        self.lookup_code = "ErrorItemNotFound"
        self.lookup_paths = []
        self.view_status = 200
        self.cap_view = False

    def request(self, method, path, *, params=None, json_body=None, extra_headers=None):
        assert method == "GET"
        if path == "/me":
            return {"mail": ME}
        if path.startswith("/me/events/"):
            self.lookup_paths.append(path)
            assert path == f"/me/events/{DELETED}"
            if DELETED in self.events:
                return self.events[DELETED]
            if self.lookup_status == 200:
                # The event exists, but it no longer falls in the snapshot window.
                return {
                    **EVENTS[DELETED],
                    "start": {"dateTime": "2026-12-18T15:00:00", "timeZone": "UTC"},
                    "end": {"dateTime": "2026-12-18T15:30:00", "timeZone": "UTC"},
                    "lastModifiedDateTime": "2026-11-18T12:15:00Z",
                }
            raise UpstreamError("graph", self.lookup_status, code=self.lookup_code)
        if self.view_status != 200:
            raise UpstreamError("graph", self.view_status)
        if self.cap_view and path == "/me/issue185-next-page":
            raise AssertionError("Calendar source was expected to stop at the item cap")
        assert path == "/me/calendarView"
        assert params is not None
        start = datetime.fromisoformat(params["startDateTime"])
        end = datetime.fromisoformat(params["endDateTime"])
        # Both original slots must still be covered, even after the deletion.
        for event in EVENTS.values():
            assert start < datetime.fromisoformat(event["start"]["dateTime"] + "Z")
            assert datetime.fromisoformat(event["end"]["dateTime"] + "Z") < end
        # One complete page, well below the collector cap. A deleted event is
        # absent from this view, not returned as an isCancelled event.
        page = {"value": list(self.events.values())}
        if self.cap_view:
            page["@odata.nextLink"] = "https://graph.microsoft.com/v1.0/me/issue185-next-page"
        return page


@pytest.mark.parametrize(
    "mode",
    [
        "deleted",
        "lookup_forbidden",
        "unknown_404",
        "moved",
        "failed_view",
        "capped_view",
        "declined",
        "unrelated_declined",
    ],
)
def test_reconcile_missing_appointment_after_sync(tmp_path, monkeypatch, mode):
    graph = FakeCalendarGraph()
    connector = OutlookCalendarConnector(client=graph)
    monkeypatch.setattr(collector, "for_collection", lambda *_: [connector])
    token = "test-token-for-calendar-issue-185"
    monkeypatch.setattr(security, "current_token", lambda: token)
    settings = Settings(data_dir=tmp_path, timezone="UTC", api_port=8765)

    with closing(connect(settings.db_path)) as db:
        migrate(db)
        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings

        def sync(now, run_id, expected_ids, *, max_items=1000):
            window = Window(now - timedelta(days=1), now, 24, "manual")
            result = collector.collect(
                window,
                items_repo=ItemsRepo(db),
                scopes_repo=ScopesRepo(db),
                runs_repo=RunsRepo(db),
                graph=graph,
                run_id=run_id,
                with_chain=False,
                review=False,
                max_items=max_items,
            )
            (calendar_result,) = result.results
            if expected_ids is None:
                assert calendar_result.outcome is not Outcome.OK
                return
            assert calendar_result.outcome is Outcome.OK
            assert {item.external_id for item in calendar_result.items} == expected_ids

        def agenda_ids(client, now):
            monkeypatch.setattr(calendar, "utc_now", lambda: now)
            monkeypatch.setattr(calendar, "local_now", lambda _timezone: now)
            response = client.get("/calendar/events", params={"days": 1})
            assert response.status_code == 200, response.text
            return [row["event_id"] for row in response.json()]

        with TestClient(
            app, base_url="http://127.0.0.1:8765", headers={"Authorization": f"Bearer {token}"}
        ) as client:
            before = datetime(2026, 11, 18, 12, tzinfo=UTC)
            sync(before, "before-deletion", {DELETED, KEPT})
            assert sorted(agenda_ids(client, before)) == sorted([DELETED, KEPT])
            if mode == "declined":
                graph.events[DELETED] = {
                    **graph.events[DELETED],
                    "responseStatus": {"response": "declined"},
                }
            else:
                del graph.events[DELETED]
            if mode == "unrelated_declined":
                graph.events["unrelated-declined"] = {
                    **EVENTS[KEPT],
                    "id": "unrelated-declined",
                    "responseStatus": {"response": "declined"},
                }
            if mode == "lookup_forbidden":
                graph.lookup_status = 403
            elif mode == "unknown_404":
                graph.lookup_code = "UnknownResource"
            elif mode == "moved":
                graph.lookup_status = 200
            elif mode == "failed_view":
                graph.view_status = 500
            elif mode == "capped_view":
                graph.cap_view = True
            after = before + timedelta(minutes=30)
            expected_fetched = None if mode == "failed_view" else {KEPT}
            sync(after, "after-deletion", expected_fetched, max_items=1 if graph.cap_view else 1000)
            if mode in {"deleted", "unrelated_declined"}:
                assert agenda_ids(client, after) == [KEPT]
                revisions = db.execute("SELECT COUNT(*) FROM item_revisions").fetchone()[0]
                sync(after, "repeat-sync", {KEPT})
                assert agenda_ids(client, after) == [KEPT]
                assert db.execute("SELECT COUNT(*) FROM item_revisions").fetchone()[0] == revisions
            elif mode == "declined":
                assert agenda_ids(client, after) == [KEPT]
                cached = ItemsRepo(db).get(f"outlook_calendar:event:{DELETED}")
                assert cached["calendar_deleted"] == 0
                assert '"declined"' in cached["raw_json"]
                sync(after, "repeat-declined-sync", {KEPT})
                assert agenda_ids(client, after) == [KEPT]
                graph.events[DELETED] = {
                    **graph.events[DELETED],
                    "responseStatus": {"response": "accepted"},
                }
                sync(after, "accepted-again", {DELETED, KEPT})
                assert sorted(agenda_ids(client, after)) == sorted([DELETED, KEPT])
            elif mode == "moved":
                assert agenda_ids(client, after) == [KEPT]
                cached = ItemsRepo(db).get(f"outlook_calendar:event:{DELETED}")
                assert cached["occurs_at"] == "2026-12-18T15:00:00Z"
                assert cached["calendar_deleted"] == 0
                assert len(ItemsRepo(db).revisions_for(cached["item_key"])) == 1
                sync(after, "repeat-move-sync", {KEPT})
                assert len(ItemsRepo(db).revisions_for(cached["item_key"])) == 1
            else:
                assert sorted(agenda_ids(client, after)) == sorted([DELETED, KEPT])
            if mode in {"failed_view", "capped_view"}:
                assert graph.lookup_paths == []
            else:
                assert graph.lookup_paths == [f"/me/events/{DELETED}"]
