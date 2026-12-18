# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise account lifecycle through its HTTP API and real SQLite with an isolated vault."""

import base64
import json
from types import SimpleNamespace

import httpx
import keyring
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chief_of_staff.api.deps import db_dep
from chief_of_staff.api.routes import connections as api
from chief_of_staff.auth.graph_auth import GraphAuth
from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.connectors.account_factory import build_scoped_connector
from chief_of_staff.deployment import load_deployment
from chief_of_staff.storage.connection_accounts import AccountRepo
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    data = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: data.get((service, name)))
    monkeypatch.setattr(
        keyring, "set_password", lambda service, name, value: data.update({(service, name): value})
    )
    monkeypatch.setattr(
        keyring, "delete_password", lambda service, name: data.pop((service, name), None)
    )
    path = tmp_path / "deployment.json"
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(path))
    db = connect(tmp_path / "db")
    migrate(db)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[db_dep] = lambda: db
    with TestClient(app) as client:
        yield client, db, path
    db.close()


def spec(kind, method, name=None, **extra):
    return {"id": name or kind, "type": kind, "label": name or kind, "authMethod": method, **extra}


def profile(path, *entries):
    path.write_text(json.dumps({"schemaVersion": 1, "connections": list(entries)}))


def new(client, cid):
    base = f"/connections/{cid}/accounts"
    response = client.post(base)
    assert response.status_code == 201, response.text
    return base + "/" + response.json()["id"]


def test_personal_outlook_does_not_create_a_work_account(fixture):
    client, _db, path = fixture
    profile(path, spec("outlook", "unavailable"), spec("microsoft", "device-code"))
    personal, work = client.get("/connections").json()["connections"]
    assert personal["accounts"] == []
    assert client.post(f"/connections/{personal['id']}/accounts").status_code == 400
    assert client.post(f"/connections/{work['id']}/accounts").status_code == 201


def test_gmail_restart_rotation_and_sibling(fixture, monkeypatch):
    from chief_of_staff.errors import AuthError
    from chief_of_staff.integrations import gmail_imap

    client, _db, path = fixture
    original = spec("gmail", "app-password")
    profile(path, original)

    def validate(email, key):
        if key == "b" * 16:
            raise AuthError("gmail", "invalid")

    monkeypatch.setattr(gmail_imap, "verify_mailbox", validate)
    first, second = new(client, "gmail"), new(client, "gmail")
    for address, url in (("first@gmail.com", first), ("second@gmail.com", second)):
        assert (
            client.post(
                url + "/verify", json={"email": address, "credential": "a" * 16}
            ).status_code
            == 200
        )
    assert (
        client.post(
            first + "/verify", json={"email": "first@gmail.com", "credential": "b" * 16}
        ).status_code
        == 400
    )
    assert (
        client.post(
            first + "/verify", json={"email": "other@gmail.com", "credential": "a" * 16}
        ).status_code
        == 409
    )
    reopened = connect(path.parent / "db")
    repo = AccountRepo(reopened)
    acc = repo.account("gmail", first.split("/")[-1])
    assert acc.store().get_json("gmail.personal.imap")["app_password"] == "a" * 16
    assert SecretStore().get_json("gmail.personal.imap") is None
    profile(path, spec("microsoft", "device-code"), dict(original, label="Renamed"))
    current = load_deployment().connections[-1]
    assert build_scoped_connector(acc, current, "gmail").is_configured()
    repo.mark_expired(acc)
    rows = client.get("/connections").json()["connections"][1]["accounts"]
    assert [r["status"] for r in rows] == ["reauth_required", "connected"]
    assert client.delete(first).status_code == 204
    assert not acc.store().has("gmail.personal.imap")
    assert len(repo.accounts_for("gmail")) == 1
    reopened.close()


def test_jira_endpoint_change_refuses_stale_submission_and_old_credential(fixture, monkeypatch):
    from chief_of_staff.integrations.jira.mcp_client import JiraMCPClient

    client, db, path = fixture
    old, new_endpoint = "https://one.example.test/jira", "https://two.example.test/jira"
    profile(path, spec("jira", "mcp-basic", endpoint=old))
    calls = []

    def probe(self, name, args):
        calls.append((self.url(), self.authorization()))
        return {"issues": []}

    monkeypatch.setattr(JiraMCPClient, "call_tool", probe)
    url = new(client, "jira")
    body = {"email": "test@example.test", "credential": "demo", "expected_endpoint": old}
    assert client.post(url + "/verify", json=body).status_code == 200
    assert calls[-1][0] == old
    account = AccountRepo(db).accounts_for("jira")[0]
    profile(path, spec("jira", "mcp-basic", endpoint=new_endpoint))
    with pytest.raises(ValueError, match="Reconnect"):
        build_scoped_connector(account, load_deployment().connections[0], "jira")
    assert client.post(url + "/verify", json=body).status_code == 409
    assert len(calls) == 1
    assert (
        client.get("/connections").json()["connections"][0]["accounts"][0]["status"]
        == "reauth_required"
    )
    assert (
        client.post(
            url + "/verify", json=dict(body, expected_endpoint=new_endpoint, credential="fresh")
        ).status_code
        == 200
    )
    assert calls[1][0] == new_endpoint and calls[0][1] != calls[1][1]
    assert not account.store().has("jira.mcp_authorization")


def test_adoption_and_disconnect_do_not_resurrect_legacy_account(fixture):
    client, _db, path = fixture
    spec1 = spec("gmail", "app-password", "gmail-1")
    spec2 = spec("gmail", "app-password", "gmail-2")
    profile(path, spec1, spec2)
    SecretStore().set_json(
        "gmail.personal.imap", {"email": "legacy@gmail.com", "app_password": "z" * 16}
    )
    rows = client.get("/connections").json()["connections"]
    a = rows[0]["accounts"][0]
    assert a["legacy"] and a["identity"] == "legacy@gmail.com"
    assert not rows[1]["accounts"]
    profile(path, spec2, dict(spec1, label="Changed label"))
    assert client.get("/connections").json()["connections"][1]["accounts"] == [a]
    assert client.delete("/connections/gmail-1/accounts/" + a["id"]).status_code == 204
    assert not SecretStore().has("gmail.personal.imap")
    assert all(not row["accounts"] for row in client.get("/connections").json()["connections"])


def test_ms_accounts_have_separate_device_flows_and_principals(fixture, monkeypatch):
    from chief_of_staff.auth.graph_auth import DeviceCode

    client, db, path = fixture
    tenant = "21f5d44e-0d74-4d52-a8c8-477d1fd9ab42"
    profile(path, spec("microsoft", "device-code", tenantId=tenant))
    current = {"subject": "one", "email": "first@org.test"}

    def start(self):
        self._store.set("graph.devicecode", "pending")
        return DeviceCode("user", "https://example.test", "device", 5, 900, "message")

    def finish(self):
        assert self._store.get("graph.devicecode") == "pending"
        payload = {
            "upn": current["email"],
            "tid": tenant,
            "oid": current["subject"],
            "scp": "Mail.Read",
        }
        jwt = (
            "x."
            + base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
            + ".x"
        )
        self._store.set_json("graph.token", {"access_token": jwt, "refresh_token": "test"})
        self._store.delete("graph.devicecode")
        return self.identity()

    monkeypatch.setattr(GraphAuth, "start", start)
    monkeypatch.setattr(GraphAuth, "poll_once", finish)
    monkeypatch.setattr(
        api.GraphClient,
        "me",
        lambda self: {"id": current["subject"], "userPrincipalName": current["email"]},
    )
    first, second = new(client, "microsoft"), new(client, "microsoft")
    for url in (first, second):
        assert client.post(url + "/start", json={"expected_tenant_id": tenant}).status_code == 200
    assert client.post(first + "/finish").status_code == 200
    current.update(subject="two", email="second@org.test")
    assert client.post(second + "/finish").status_code == 200
    current.update(subject="other", email="first@org.test")
    assert client.post(first + "/start", json={"expected_tenant_id": tenant}).status_code == 200
    assert client.post(first + "/finish").status_code == 409
    left, right = AccountRepo(db).accounts_for("microsoft")
    assert left.store().get("graph.token") != right.store().get("graph.token")
    assert GraphAuth(left.store()).principal() == tenant + "/one"
    assert GraphAuth(right.store()).principal() == tenant + "/two"
    assert client.delete(first).status_code == 204
    assert GraphAuth(right.store()).is_authenticated()


def test_reconnecting_adopted_accounts_refreshes_only_their_health(fixture, monkeypatch):
    from chief_of_staff.api.routes import auth
    from chief_of_staff.connectors.base import AuthState

    client, _db, path = fixture
    endpoint = "https://models.example.test/v1"
    profile(path, spec("microsoft", "device-code"), spec("gateway", "api-key", endpoint=endpoint))
    monkeypatch.setattr(
        AccountRepo,
        "_legacy_identity",
        staticmethod(lambda spec, store: spec.endpoint or "reader@example.test"),
    )
    monkeypatch.setattr(AccountRepo, "_legacy_principal", staticmethod(lambda spec, store: None))
    entries = client.get("/connections").json()["connections"]
    urls = {
        row["type"]: f"/connections/{row['id']}/accounts/{row['accounts'][0]['id']}"
        for row in entries
    }
    graph = client.app.state.graph_health_cache = auth._HealthCache()
    gateway = client.app.state.gateway_health_cache = auth._GatewayHealthCache()
    graph.state(lambda: AuthState.EXPIRED)
    gateway.result(frozenset(), lambda: {"state": "needs_key"})

    def verify(spec, key, stage):
        stage.store().set("gateway.key", key)
        return endpoint

    monkeypatch.setattr(api, "_verify_gateway", verify)
    monkeypatch.setattr("chief_of_staff.models.configured_gateways.refresh_running", lambda _: None)
    response = client.post(
        urls["gateway"] + "/verify", json={"expected_endpoint": endpoint, "credential": "test-key"}
    )
    assert response.status_code == 200
    assert gateway.result(frozenset(), lambda: {"state": "ok"})["state"] == "ok"
    assert graph.state(lambda: AuthState.OK) == AuthState.EXPIRED

    def finish(self):
        self._store.set("graph.token", "test-token")
        return SimpleNamespace(tenant_id="tenant", upn="reader@example.test", scopes=[])

    monkeypatch.setattr(GraphAuth, "poll_once", finish)
    monkeypatch.setattr(api.GraphClient, "me", lambda self: {"id": "reader"})
    assert client.post(urls["microsoft"] + "/finish").status_code == 200
    assert graph.state(lambda: AuthState.OK) == AuthState.OK


def test_gateway_verifies_key_before_activation(fixture, monkeypatch):
    client, db, path = fixture
    endpoint = "https://llm.example.test/v1"
    profile(path, spec("gateway", "bearer-key", endpoint=endpoint))
    calls = []

    class Gateway:
        def __init__(self, **kw):
            assert kw["follow_redirects"] is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, headers=None):
            calls.append(url)
            return (
                httpx.Response(200, json={"data": []})
                if headers == {"Authorization": "Bearer valid"}
                else httpx.Response(401)
            )

    monkeypatch.setattr(api.httpx, "Client", Gateway)
    url = new(client, "gateway")
    assert (
        client.post(
            url + "/verify", json={"expected_endpoint": endpoint, "credential": "valid"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            url + "/verify", json={"expected_endpoint": endpoint, "credential": "bad"}
        ).status_code
        == 400
    )
    assert calls == [endpoint + "/models"] * 4
    account = AccountRepo(db).accounts_for("gateway")[0]
    assert account.store().get("gateway.key") == "valid"
    account.store().delete("gateway.key")
    entry = client.get("/connections").json()["connections"][0]
    assert entry["accounts"][0]["status"] == "reauth_required"


def test_legacy_jira_preserves_subject_and_auth_method(fixture, monkeypatch):
    from chief_of_staff.auth.connect import basic_header
    from chief_of_staff.integrations.jira.mcp_client import JiraMCPClient

    client, _db, path = fixture
    endpoint = "https://jira.example.test/mcp"
    profile(
        path,
        spec("jira", "mcp-pat", "pat", endpoint=endpoint),
        spec("jira", "mcp-basic", "cloud", endpoint=endpoint),
    )
    old = SecretStore()
    old.set("jira.mcp_url", endpoint)
    old.set("jira.mcp_authorization", basic_header("person@example.test", "old"))
    rows = client.get("/connections").json()["connections"]
    assert rows[0]["accounts"] == []
    account = rows[1]["accounts"][0]
    assert account["identity"] == "person@example.test"
    url = "/connections/cloud/accounts/" + account["id"] + "/verify"
    monkeypatch.setattr(JiraMCPClient, "call_tool", lambda *args: {"issues": []})
    body = {"expected_endpoint": endpoint, "email": "other@example.test", "credential": "new"}
    assert client.post(url, json=body).status_code == 409
    assert old.get("jira.mcp_authorization") == basic_header("person@example.test", "old")
    assert client.post(url, json=dict(body, email="person@example.test")).status_code == 200
    assert old.get("jira.mcp_authorization") == basic_header("person@example.test", "new")


def test_jira_cloud_accounts_verify_fetch_and_keep_site_and_subject(fixture):
    from datetime import UTC, datetime

    import respx

    from chief_of_staff.connectors.base import FetchContext, Outcome
    from chief_of_staff.time_utils import Window

    client, db, path = fixture
    profile(path, spec("jira", "cloud-api-token", "cloud"))
    one, two = new(client, "cloud"), new(client, "cloud")
    alpha = "https://alpha.atlassian.net"
    beta = "https://beta.atlassian.net"
    email = "tester@example.test"
    body = {"site_url": alpha, "email": email, "credential": "example-token"}

    with respx.mock(assert_all_called=False) as mock:
        assert (
            client.post(one + "/verify", json=dict(body, site_url=alpha + "/x")).status_code == 422
        )
        assert not mock.calls
        me = mock.get(alpha + "/rest/api/3/myself").respond(json={"accountId": "alpha-id"})
        mock.get(beta + "/rest/api/3/myself").respond(json={"accountId": "beta-id"})
        for site in [alpha, beta]:
            mock.get(site + "/rest/api/3/mypermissions").respond(
                json={"permissions": {"BROWSE_PROJECTS": {"havePermission": True}}}
            )
            mock.get(site + "/rest/api/3/search/jql").respond(
                json={"issues": [{"key": "DEMO-4", "fields": {"summary": "Known " + site}}]}
            )
        for site, url in [(alpha, one), (beta, two)]:
            response = client.post(url + "/verify", json=dict(body, site_url=site))
            assert response.status_code == 200, response.text
            assert response.json()["site_url"] == site
            assert response.json()["identity"] == email
        # An existing account can never forward its replacement token to another site.
        count = len(mock.calls)
        assert client.post(one + "/verify", json=dict(body, site_url=beta)).status_code == 409
        assert len(mock.calls) == count
        now = datetime.now(UTC)
        ctx = FetchContext(window=Window(now, now, 1, "manual"), me=email)
        for account, site in zip(AccountRepo(db).accounts_for("cloud"), (alpha, beta), strict=True):
            connector = build_scoped_connector(account, load_deployment().connections[0], "jira")
            result = connector.fetch(ctx)
            assert result.outcome == Outcome.OK
            assert [(i.external_id, i.title, i.url) for i in result.items] == [
                ("DEMO-4", "DEMO-4: Known " + site, site + "/browse/DEMO-4")
            ]
        account = AccountRepo(db).accounts_for("cloud")[0]
        initial = account.store().get("jira.mcp_authorization")
        me.respond(json={"accountId": "another"})
        assert (
            client.post(one + "/verify", json=dict(body, credential="replacement")).status_code
            == 409
        )
        assert account.store().get("jira.mcp_authorization") == initial
        connector = build_scoped_connector(account, load_deployment().connections[0], "jira")
        assert connector.fetch(ctx).outcome == Outcome.FAILED
        me.respond(401, text="untrusted upstream response prose")
        response = client.post(one + "/verify", json=dict(body, credential="replacement"))
        assert response.status_code == 400
        assert response.json()["detail"] == (
            "Jira Cloud refused the credential. Reconnect using the email and classic API token "
            "for this site."
        )
        assert "untrusted upstream response prose" not in response.text
        assert account.store().get("jira.mcp_authorization") == initial
        me.respond(json={"accountId": "alpha-id"})
        permissions = mock.get(alpha + "/rest/api/3/mypermissions").respond(
            json={
                "permissions": {"BROWSE_PROJECTS": {"havePermission": False}},
                "message": "untrusted upstream response prose",
            }
        )
        response = client.post(one + "/verify", json=dict(body, credential="replacement"))
        assert response.status_code == 400
        assert response.json()["detail"] == (
            "Jira Cloud denied access. Ask your Jira administrator to check site access and the "
            "Browse Projects permission."
        )
        assert "untrusted upstream response prose" not in response.text
        assert account.store().get("jira.mcp_authorization") == initial
        permissions.respond(403, text="untrusted upstream response prose")
        response = client.post(one + "/verify", json=dict(body, credential="replacement"))
        assert response.status_code == 400
        assert response.json()["detail"] == (
            "Jira Cloud denied access. Ask your Jira administrator to check site access and the "
            "Browse Projects permission."
        )
        assert "untrusted upstream response prose" not in response.text
        assert account.store().get("jira.mcp_authorization") == initial
        me.respond(302, headers={"Location": "https://other.example.test/"})
        response = client.post(one + "/verify", json=body)
        assert response.status_code == 400
        assert response.json()["detail"] == (
            "Could not verify the credential with the configured service."
        )
        assert all(
            call.request.url.host in {"alpha.atlassian.net", "beta.atlassian.net"}
            for call in mock.calls
        )


def test_reporting_chain_follows_each_work_account_in_full_and_targeted_sync(fixture, monkeypatch):
    from collections import Counter

    from chief_of_staff.api.routes import system
    from chief_of_staff.briefing import collect as collector
    from chief_of_staff.connectors import account_collection, registry
    from chief_of_staff.errors import AuthError, UpstreamError
    from chief_of_staff.integrations.graph.client import GraphClient
    from chief_of_staff.integrations.teams.skype_client import MessageHistory, SkypeClient
    from chief_of_staff.scheduler import jobs
    from chief_of_staff.storage.items_repo import ItemsRepo
    from chief_of_staff.storage.org_chain_repo import OrgChainRepo
    from chief_of_staff.storage.scopes_repo import ScopesRepo
    from test_teams import BOSS_ID, WINDOW, conversation

    client, db, path = fixture
    client.app.include_router(system.router)
    monkeypatch.setattr(jobs, "get_connection", lambda path: db)
    monkeypatch.setattr(jobs, "compute_window", lambda timezone: WINDOW)
    monkeypatch.setattr(jobs, "_lemonade_url", lambda settings: "")
    profile(path, spec("microsoft", "device-code"))
    connection = load_deployment().connections[0]
    repo = AccountRepo(db)
    accounts = {}
    chain_repo = OrgChainRepo(db)
    chain_repo.replace([("legacy@example.test", "Legacy", 1, "peer")])
    for name in ("first", "second"):
        account = repo.create(connection)
        account.store().set_json("graph.token", {"refresh_token": name})
        repo.activate(account, account, f"{name}@example.test")
        accounts[name] = account.id

    # Use the production Microsoft collection paths, with service responses keyed
    # by the credential they actually receive. The app-wide vault is empty.
    monkeypatch.setattr(registry, "build_configured", lambda **kw: [])
    monkeypatch.setitem(account_collection.ACCOUNT_SOURCES, "microsoft", ("outlook_mail", "teams"))
    manager = {"id": BOSS_ID, "mail": "manager@example.test"}
    denied = set()
    lookups = Counter()

    def graph_get(graph, path, **kwargs):
        name = graph.auth._store.get_json("graph.token")["refresh_token"]
        if path == "/me":
            return {"mail": f"{name}@example.test", "id": name}
        if path == "/me/manager":
            lookups[name] += 1
            if name in denied:
                raise AuthError("graph", "Directory access denied")
            if name == "first":
                return manager
        if path.endswith("/manager"):
            raise UpstreamError("graph", 404, "No manager")
        raise AssertionError(path)

    def graph_paged(graph, path, **kwargs):
        name = graph.auth._store.get_json("graph.token")["refresh_token"]
        if path.endswith("/directReports"):
            if name in denied:
                raise AuthError("graph", "Directory access denied")
            return []
        if path == "/me/mailFolders/sentitems/messages":
            return []
        assert path == "/me/mailFolders/inbox/messages"
        return [
            {
                "id": "message-1",
                "subject": "Decision",
                "from": {"emailAddress": {"address": manager["mail"]}},
                "toRecipients": [{"emailAddress": {"address": f"{name}@example.test"}}],
            }
        ]

    monkeypatch.setattr(GraphClient, "get", graph_get)
    monkeypatch.setattr(GraphClient, "paged", graph_paged)
    monkeypatch.setattr(SkypeClient, "conversations", lambda *a, **kw: [conversation(topic="Work")])
    monkeypatch.setattr(SkypeClient, "messages", lambda *a, **kw: MessageHistory([]))
    monkeypatch.setattr(SkypeClient, "self_id", lambda self: None)
    logs = []
    monkeypatch.setattr(collector, "log_line", lambda message, **kw: logs.append(message))

    def full_sync(*, with_chain=True):
        logs.clear()
        lookups.clear()
        result = collector.collect(
            WINDOW,
            items_repo=ItemsRepo(db),
            scopes_repo=ScopesRepo(db),
            chain_repo=chain_repo,
            with_chain=with_chain,
            narrate=False,
            review=False,
        )
        assert not result.failed
        assert set(chain_repo.all()) == {"legacy@example.test"}
        return result

    def sync_account(name):
        logs.clear()
        lookups.clear()
        response = client.post(f"/connections/microsoft/accounts/{accounts[name]}/sync")
        assert response.status_code == 200, response.text
        assert response.json() == {"account_id": accounts[name], "items": 2, "failed": []}
        assert set(chain_repo.all()) == {"legacy@example.test"}

    def distances(name):
        rows = db.execute(
            "SELECT source, signals_json FROM items "
            "WHERE json_extract(raw_json, '$.cos_account_id')=?",
            (accounts[name],),
        )
        result = {}
        for source, signals in rows:
            values = json.loads(signals)
            assert values["from_chain"] == (values["chain_distance"] is not None)
            if source == "outlook_mail":
                assert values["awaiting_me"]
            result[source] = values["chain_distance"]
        return result

    no_chain = {"outlook_mail": None, "teams": None}
    from_manager = {"outlook_mail": 1, "teams": 1}
    assert full_sync(with_chain=False).items == 4
    assert not lookups
    assert distances("first") == distances("second") == no_chain

    assert full_sync().items == 4
    assert lookups == {"first": 1, "second": 1}
    assert distances("first") == from_manager
    assert distances("second") == no_chain

    namespaces = dict(db.execute(
        "SELECT DISTINCT json_extract(raw_json, '$.cos_account_id'), "
        "json_extract(raw_json, '$.cos_namespace') FROM items"
    ))
    first_chain = chain_repo.all(namespaces[accounts["first"]])
    second_chain = chain_repo.all(namespaces[accounts["second"]])
    assert first_chain[manager["mail"]].relation == "manager"
    assert set(second_chain) == {"second@example.test"}

    denied.add("first")
    sync_account("first")
    assert lookups == {"first": 1}
    assert distances("first") == no_chain
    assert any("chain" in line.lower() and "unavailable" in line.lower() for line in logs)
    assert not any("not connected" in line.lower() for line in logs)

    denied.clear()
    first_scope = namespaces[accounts["first"]]
    chain_repo.replace(
        [("old@example.test", "Former manager", 1, "manager")], namespace=first_scope
    )
    sync_account("first")
    assert lookups == {"first": 1}
    assert distances("first") == from_manager
    assert distances("second") == no_chain
    assert chain_repo.all(first_scope) == first_chain
    assert chain_repo.all(namespaces[accounts["second"]]) == second_chain
    assert ItemsRepo(db).count() == 4


def test_connection_failure_is_actionable_without_credentials(fixture, monkeypatch, tmp_path):
    import logging

    from chief_of_staff import logs
    from chief_of_staff.integrations import gmail_imap

    client, _, path = fixture
    profile(path, spec("gmail", "app-password"))
    url = new(client, "gmail") + "/verify"

    def reject(email, key):
        raise httpx.HTTPStatusError(
            f"private {email} {key}", request=httpx.Request("GET", "https://example.org"),
            response=httpx.Response(503),
        )

    monkeypatch.setattr(gmail_imap, "verify_mailbox", reject)
    root = logging.getLogger()
    old_level = root.level
    logs.setup_file_logging(tmp_path)
    handler = next(h for h in root.handlers if isinstance(h, logs._QueuedLog))
    try:
        root.setLevel(logging.INFO)
        response = client.post(url, json={"email": "user@gmail.com", "credential": "a" * 16})
        assert response.status_code == 400
        text = logs.snapshot_logs(tmp_path).decode()
        assert "connection.verify_failed" in text and "provider=gmail" in text
        assert "HTTPStatusError" in text and "status_code=503" in text
        assert "user@gmail.com" not in text and "a" * 16 not in text and "private" not in text
    finally:
        root.setLevel(old_level)
        root.removeHandler(handler)
        handler.close()


def test_selection_logs_pending_and_expired_accounts_without_ids(fixture, monkeypatch):
    from chief_of_staff.connectors import account_collection, registry

    client, db, path = fixture
    profile(path, spec("gmail", "app-password", name="private"))
    monkeypatch.setattr(registry, "build_configured", lambda **kwargs: [])
    events = []
    monkeypatch.setattr(
        account_collection, "record", lambda event, **data: events.append((event, data)),
    )
    assert account_collection.for_collection(db) == []
    assert events[-1][1]["accounts"] == 0
    new(client, "private")
    new(client, "private")
    repo = AccountRepo(db)
    repo.mark_expired(repo.accounts_for("private")[0])
    assert account_collection.for_collection(db) == []
    assert events[-1] == ("fetch.selection", {
        "mode": "full", "connections": 1, "accounts": 2, "pending": 1,
        "reauth_required": 1, "unconfigured": 0, "sources": 0,
    })
