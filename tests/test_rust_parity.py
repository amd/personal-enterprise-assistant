# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Compare a built Rust service with the reference API on identical synthetic inboxes."""

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from chief_of_staff.api import deps, security
from chief_of_staff.api.app import create_app
from chief_of_staff.config import Settings
from test_outlook_mail_sync import seed_inbox

TOKEN = "synthetic-parity-test"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ORIGIN = {"Origin": "http://tauri.localhost"}
PREFLIGHT = {
    **ORIGIN,
    "Access-Control-Request-Method": "PUT",
    "Access-Control-Request-Headers": "authorization,content-type",
}


@pytest.fixture
def servers(tmp_path, monkeypatch):
    binary = os.environ.get("COS_PARITY_SERVER")
    if not binary:
        pytest.skip("Set COS_PARITY_SERVER to the built Rust parity_server executable")
    settings = Settings(data_dir=tmp_path)
    seed_inbox(settings.db_path, monkeypatch)
    candidate = tmp_path / "rust.db"
    shutil.copyfile(settings.db_path, candidate)
    monkeypatch.setattr(deps, "get_settings", lambda: settings)
    monkeypatch.setattr(security, "current_token", lambda: TOKEN)
    command = [str(Path(binary).resolve()), "--database", str(candidate), "--port", "0"]
    with (
        subprocess.Popen(
            command,
            env={**os.environ, "COS_PARITY_TOKEN": TOKEN},
            stdout=subprocess.PIPE,
            text=True,
        ) as proc,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        try:
            url = pool.submit(proc.stdout.readline).result(timeout=15).strip()
            address = urlsplit(url)
            assert address.hostname == "127.0.0.1" and address.port
            settings.api_port = address.port
            app = create_app(settings, with_scheduler=False)
            with (
                TestClient(app, base_url=url) as reference,
                httpx.Client(base_url=url, trust_env=False) as rust,
            ):
                yield reference, rust
        finally:
            proc.terminate()


@pytest.mark.parametrize(
    ("method", "path", "headers", "status"),
    [
        ("GET", "/health", {}, 200),
        ("GET", "/health", {"Host": "external.example"}, 403),
        ("GET", "/tasks", ORIGIN, 401),
        ("GET", "/tasks", {"Authorization": "Bearer wrong"}, 401),
        ("GET", "/tasks", {**AUTH, "Origin": "https://external.example"}, 403),
        ("OPTIONS", "/tasks", PREFLIGHT, 200),
        ("OPTIONS", "/tasks", {**PREFLIGHT, "Access-Control-Request-Method": "PATCH"}, 400),
        ("OPTIONS", "/tasks", {**PREFLIGHT, "Access-Control-Request-Headers": "x-other"}, 400),
        ("OPTIONS", "/tasks", {**PREFLIGHT, "Origin": "https://external.example"}, 400),
        ("GET", "/tasks", {**AUTH, **ORIGIN}, 200),
        ("GET", "/tasks?limit=1", AUTH, 200),
        ("GET", "/tasks?limit=bad", AUTH, 422),
        ("GET", "/tasks?max_age_days=0", AUTH, 422),
        ("GET", "/tasks?status_filter=done", AUTH, 200),
        ("GET", "/tasks?status_filter=invalid", AUTH, 422),
    ],
)
def test_rust_matches_reference(servers, method, path, headers, status):
    reference, rust = servers
    expected = reference.request(method, path, headers=headers)
    assert expected.status_code == status
    if path == "/tasks" and method == "GET" and status == 200:
        assert len(expected.json()) == 2
        assert all(row["context"]["source"] == "outlook_mail" for row in expected.json())
    actual = rust.request(method, path, headers=headers)
    assert actual.status_code == status
    for name in (
        "vary",
        "access-control-max-age",
        "access-control-allow-origin",
        "access-control-allow-credentials",
        "access-control-allow-methods",
        "access-control-allow-headers",
    ):
        assert actual.headers.get(name) == expected.headers.get(name)
    if method == "OPTIONS":
        assert actual.text == expected.text
    else:
        # Python treats True and 1 as equal, but the desktop distinguishes them.
        assert json.dumps(actual.json(), sort_keys=True) == json.dumps(
            expected.json(), sort_keys=True
        )


def test_cli_migration_and_reopen(tmp_path, monkeypatch):
    """The reference can reopen a Rust-created database and vice versa."""
    import sqlite3
    import sys

    from chief_of_staff.storage.db import connect
    from chief_of_staff.storage.migrate import migrate

    binary = os.environ.get("COS_PARITY_CLI")
    if not binary:
        pytest.skip("Set COS_PARITY_CLI to the built Rust cos executable")
    reference = tmp_path / "reference"
    candidate = tmp_path / "candidate"
    paths = [Settings(data_dir=folder).db_path for folder in (reference, candidate)]
    python = Path(sys.executable).with_name("cos.exe")

    def run(program, folder, *args):
        result = subprocess.run(
            [str(Path(program).resolve()), *args],
            env={**os.environ, "COS_DATA_DIR": str(folder), "NO_COLOR": "1", "COLUMNS": "120"},
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        output = result.stdout
        if args == ("db", "status"):
            heading, border, table = output.partition("┌")
            assert "".join(line.strip() for line in heading.splitlines()) == str(
                Settings(data_dir=folder).db_path
            )
            return border + table
        if args[:2] == ("tasks", "history"):
            return re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", "<time>", output)
        return output

    for args in (
        ("version",),
        ("db", "migrate"),
        ("db", "migrate"),
        ("db", "status"),
        ("tasks", "list"),
    ):
        assert run(python, reference, *args) == run(binary, candidate, *args)

    def schema(path):
        from contextlib import closing

        with closing(sqlite3.connect(path)) as db:
            return (
                db.execute(
                    "SELECT version, name FROM schema_migrations ORDER BY version"
                ).fetchall(),
                db.execute(
                    "SELECT type, name, tbl_name FROM sqlite_schema ORDER BY type, name"
                ).fetchall(),
            )

    assert schema(paths[0]) == schema(paths[1])
    db = connect(paths[1])
    try:
        assert migrate(db) == []
    finally:
        db.close()
    assert run(binary, reference, "db", "migrate") == "Schema is up to date.\n"
    seed_inbox(paths[0], monkeypatch)
    shutil.copyfile(paths[0], paths[1])
    db = connect(paths[0])
    try:
        key = db.execute("SELECT task_key FROM tasks ORDER BY task_key").fetchone()[0][:8]
    finally:
        db.close()
    for args in (
        ("list",),
        ("edit", key, "--value", "Review plan ✓"),
        ("list", "--limit", "1"),
        ("done", key),
        ("history", key),
        ("list", "--all"),
        ("list",),
    ):
        assert run(python, reference, "tasks", *args) == run(binary, candidate, "tasks", *args)


def test_edit_complete_and_reopen(servers):
    from chief_of_staff.time_utils import parse_iso

    reference, rust = servers
    key = reference.get("/tasks", headers=AUTH).json()[0]["task_key"]
    path = f"/tasks/{key}"
    for action, payload, status in (
        ("", None, 200),
        ("/edit", {"field": "status", "value": "done"}, 422),
        ("/edit", {"field": "title", "value": "Review plan ✓"}, 200),
        ("", None, 200),
        ("/unlock", {"field": "title"}, 200),
        ("/status", {"status": "done"}, 200),
        ("/status", {"status": "open"}, 200),
        ("", None, 200),
    ):
        results = []
        for client in (reference, rust):
            response = client.request(
                "POST" if action else "GET", path + action, headers=AUTH, json=payload
            )
            assert response.status_code == status, response.text
            data = response.json()
            # Independent commits have different wall times. Check UTC before normalizing.
            for row, field in [(data.get("task", {}), "completed_at")] + [
                (entry, "at") for entry in data.get("history", [])
            ]:
                if row.get(field):
                    assert row[field].endswith("Z")
                    parse_iso(row[field])
                    row[field] = "UTC timestamp"
            results.append(json.dumps(data, sort_keys=True, ensure_ascii=False))
        assert results[0] == results[1]
    assert data["task"]["title"] == "Review plan ✓"
    assert data["task"]["title_locked"] == 0
    assert data["task"]["status"] == "open"
    assert len(data["evidence"]) == 1


@pytest.mark.parametrize(
    "raw", [b"", b"{", b'{"field":null}', b'{"field":"status","value":"done"}']
)
def test_edit_validation(servers, raw):
    responses = [
        client.post(
            "/tasks/absent/edit",
            content=raw,
            headers={**AUTH, "Content-Type": "application/json"},
        )
        for client in servers
    ]
    assert [r.status_code for r in responses] == [422, 422]
    assert responses[0].json() == responses[1].json()


def test_project_lifecycle(servers):
    from chief_of_staff.time_utils import parse_iso

    for method, path, payload, status in (
        ("GET", "/projects", None, 200),
        ("POST", "/projects", {"name": "First project", "instructions": " guide "}, 200),
        ("POST", "/projects", {"name": "FIRST PROJECT"}, 422),
        ("POST", "/projects", {"name": "Second"}, 200),
        ("PUT", "/projects/first-project", {"name": "Renamed", "instructions": ""}, 200),
        ("POST", "/projects/reorder", {"project_keys": ["second", "first-project"]}, 200),
        ("POST", "/projects/administrative/delete", None, 409),
        ("POST", "/projects/first-project/delete", None, 200),
        ("POST", "/projects", {"name": "Reorder"}, 200),
        ("PUT", "/projects/reorder", {"name": "Ordered", "instructions": ""}, 200),
        ("GET", "/projects", None, 200),
    ):
        results = []
        for client in servers:
            response = client.request(method, path, headers=AUTH, json=payload)
            assert response.status_code == status, (path, response.text)
            data = response.json()
            for row in data.get("projects", [data]):
                if "updated_at" in row and not row["is_default"]:
                    for field in ("created_at", "updated_at"):
                        assert row[field].endswith("Z")
                        parse_iso(row[field])
                        row[field] = "UTC timestamp"
            results.append(json.dumps(data, sort_keys=True))
        assert results[0] == results[1]


def test_two_syncs_from_empty_databases(tmp_path, monkeypatch):
    """Replay normalized connector output. No database content is copied between backends."""
    from contextlib import closing
    from dataclasses import asdict

    from chief_of_staff.config import Tag
    from chief_of_staff.connectors.outlook_mail import OutlookMailConnector
    from chief_of_staff.storage.db import connect
    from chief_of_staff.storage.tasks_repo import TasksRepo
    from chief_of_staff.time_utils import isoformat
    from test_outlook_mail_sync import FIRST_SYNC, SECOND_SYNC, DeterministicRouter

    binary = os.environ.get("COS_PARITY_INGEST")
    cli = os.environ.get("COS_PARITY_CLI")
    if not binary or not cli:
        pytest.skip("Set COS_PARITY_INGEST and COS_PARITY_CLI to the built executables")
    rounds = []
    fetch = OutlookMailConnector.fetch

    def capture(connector, ctx):
        result = fetch(connector, ctx)
        rounds.append([asdict(item) for item in result.items])
        return result

    monkeypatch.setattr(OutlookMailConnector, "fetch", capture)
    reference = tmp_path / "reference.db"
    candidate = Settings(data_dir=tmp_path).db_path
    seed_inbox(reference, monkeypatch, edit_and_repeat=True)
    assert [len(items) for items in rounds] == [1, 1, 2]
    model = DeterministicRouter()
    proposal = json.loads(model.complete(Tag.EXTRACT, "").text)[0]
    assignment = json.loads(model.complete(Tag.ASSOCIATE, "").text)["1"]

    def replay(messages, run_id, at):
        payload = {
            "source": "outlook_mail",
            "messages": messages,
            "run_id": run_id,
            "now": isoformat(at),
            "proposal": {
                "intent": proposal["intent"],
                "title": proposal["title"],
                "detail": proposal["why"],
                "project_key": assignment,
            },
        }
        subprocess.run(
            [binary, str(candidate)],
            input=json.dumps(payload, default=isoformat),
            text=True,
            check=True,
            timeout=20,
        )

    replay(rounds[0], "first-sync", FIRST_SYNC)
    with closing(connect(candidate)) as db:
        repo = TasksRepo(db)
        assert repo.count() == 1
        key = repo.open_tasks()[0]["task_key"]
        assert len(repo.evidence_for(key)) == 1
    subprocess.run(
        [cli, "tasks", "edit", key, "--value", "User wording"],
        env={**os.environ, "COS_DATA_DIR": str(tmp_path)},
        check=True,
        timeout=20,
    )
    replay(rounds[1], "repeat", FIRST_SYNC)
    with closing(connect(candidate)) as db:
        assert TasksRepo(db).count() == 1
        assert TasksRepo(db).get(key)["title"] == "User wording"
    replay(rounds[2], "second-sync", SECOND_SYNC)
    with closing(connect(reference)) as ref, closing(connect(candidate)) as rust:
        assert TasksRepo(ref).get(key)["title"] == "User wording"
        for query in (
            "SELECT item_key, cluster_key, content_hash, revision FROM items ORDER BY item_key",
            "SELECT task_key, item_key, role FROM task_evidence ORDER BY task_key",
            "SELECT task_key, cluster_key, intent, title, title_locked, detail, priority, "
            "project_key, status, evidence_hash FROM tasks ORDER BY task_key",
        ):
            assert list(map(tuple, rust.execute(query))) == list(map(tuple, ref.execute(query)))


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/projects", {}),
        ("/projects", {"name": 7}),
        ("/projects", {"name": "Valid", "instructions": None}),
        ("/projects/reorder", {"project_keys": [1]}),
        ("/projects/reorder", {"project_keys": "not a list"}),
    ],
)
def test_project_validation(servers, path, payload):
    reference, rust = (client.post(path, headers=AUTH, json=payload) for client in servers)
    assert reference.status_code == rust.status_code == 422
    assert rust.json() == reference.json()
