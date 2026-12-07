# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import httpx
import pytest
import respx

from chief_of_staff.auth.connect import Verdict, store_jira
from chief_of_staff.integrations.jira.mcp_client import CREDENTIAL_NAME, JiraMCPClient

SITE = "https://example.atlassian.net"
API = SITE + "/rest/api/3/"


class Store(dict):
    set = dict.__setitem__


def connect(store, site=SITE):
    return store_jira(site=site, email="tester@example.com", token="test-token", store=store)


# A non-empty mock store keeps it truthy just like SecretStore.
@respx.mock
def test_verify_then_search_through_saved_customer_site():
    store = Store(unrelated="unchanged")
    respx.get(API + "myself").respond(json={"accountId": "tester"})
    respx.get(API + "mypermissions").respond(
        json={"permissions": {"BROWSE_PROJECTS": {"havePermission": True}}}
    )
    route = respx.get(API + "search/jql").mock(
        side_effect=[
            httpx.Response(200, json={"issues": []}),
            httpx.Response(
                200,
                json={
                    "issues": [
                        {
                            "key": "DEMO-4",
                            "fields": {
                                "summary": "Known issue",
                                "reporter": {"displayName": "Tester"},
                                "status": {"name": "Closed", "statusCategory": {"key": "done"}},
                                "description": {
                                    "type": "doc",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "Known description"}
                                            ],
                                        }
                                    ],
                                },
                            },
                        }
                    ]
                },
            ),
        ]
    )
    assert connect(store).verdict is Verdict.VERIFIED
    assert JiraMCPClient(store).account() == SITE
    result = JiraMCPClient(store).call_tool("jira_search", {"jql": "key = DEMO-4", "limit": 1})
    issue = result["issues"][0]
    assert issue["browse_url"] == SITE + "/browse/DEMO-4"
    assert issue["description"] == "Known description"
    assert issue["status"]["category"] == "done"
    assert route.calls.last.request.url.params["jql"] == "key = DEMO-4"
    assert all(call.request.method == "GET" for call in respx.calls)
    assert all(call.request.headers["Authorization"].startswith("Basic ") for call in respx.calls)


@respx.mock
def test_lack_of_project_permission_preserves_previous_credential():
    store = Store({CREDENTIAL_NAME: "previous"})
    respx.get(API + "myself").respond(json={"accountId": "tester"})
    respx.get(API + "mypermissions").respond(
        json={"permissions": {"BROWSE_PROJECTS": {"havePermission": False}}}
    )
    result = connect(store)
    assert result.verdict is Verdict.REJECTED
    assert "administrator" in result.remedy
    assert store[CREDENTIAL_NAME] == "previous"


@pytest.mark.parametrize(
    "site",
    [
        "http://example.atlassian.net",
        SITE + ".elsewhere.com",
        SITE + "/rest",
        "https://user@example.atlassian.net",
    ],
)
@respx.mock
def test_rejects_an_invalid_customer_site_without_contact(site):
    store = Store(unrelated="unchanged")
    assert connect(store, site).verdict is Verdict.REJECTED
    assert not respx.calls


def test_switch_to_configured_cloud_replaces_previous_endpoint(monkeypatch):
    from chief_of_staff.integrations.jira.mcp_client import DEFAULT_URL, URL_NAME

    store = Store({URL_NAME: "https://previous.example.test"})
    monkeypatch.setattr(JiraMCPClient, "call_tool", lambda self, name, arguments: {})
    result = store_jira(email="tester@example.com", token="test-token", store=store)
    assert result.verdict is Verdict.VERIFIED
    assert JiraMCPClient(store).url() == DEFAULT_URL
