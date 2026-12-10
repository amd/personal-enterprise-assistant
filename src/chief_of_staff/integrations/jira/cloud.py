# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Read a customer's Jira Cloud site directly with a classic Atlassian API token."""

from __future__ import annotations

import re
from typing import Any

import httpx

from ...errors import AuthError, ConfigError, JiraToolError, UpstreamError
from ...net.tls import ssl_context

_SITE = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.atlassian\.net", re.ASCII)


def cloud_site(value: str) -> str:
    site = value.strip().lower().removesuffix("/")
    if not _SITE.fullmatch(site):
        raise ConfigError("Enter your Jira Cloud site, such as https://example.atlassian.net.")
    return site


def _description(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return str(node.get("text", ""))
    if node.get("type") == "hardBreak":
        return "\n"
    text = "".join(_description(child) for child in node.get("content", []))
    return text + "\n" if node.get("type") in {"paragraph", "heading"} else text


def _issue(site: str, issue: dict[str, Any]) -> dict[str, Any]:
    fields = dict(issue.get("fields") or {})
    key = issue["key"]
    fields.update(
        key=key,
        browse_url=f"{site}/browse/{key}",
        description=_description(fields.get("description")).strip(),
        issue_type=fields.get("issuetype"),
    )
    for role in ("assignee", "reporter"):
        person = fields.get(role) or {}
        fields[role] = {
            "email": person.get("emailAddress"),
            "display_name": person.get("displayName"),
        }
    status = fields.get("status") or {}
    fields["status"] = {
        "name": status.get("name"),
        "category": (status.get("statusCategory") or {}).get("key"),
    }
    if due := fields.get("duedate"):
        fields["duedate"] = f"{due}T00:00:00Z"
    return fields


def search(
    site: str,
    authorization: str,
    arguments: dict[str, Any],
    *,
    expected_principal: str | None = None,
) -> tuple[str, dict[str, Any]]:
    site = cloud_site(site)
    try:
        with httpx.Client(
            base_url=site + "/rest/api/3/",
            verify=ssl_context(),
            timeout=60,
            follow_redirects=False,
            headers={"Authorization": authorization, "Accept": "application/json"},
        ) as client:
            # Search can return HTTP 200 for anonymous users on public projects.
            me = client.get("myself")
            me.raise_for_status()
            account_id = me.json()["accountId"]
            if not isinstance(account_id, str) or not account_id.strip():
                raise ValueError("Missing account ID.")
            principal = site + "/" + account_id
            if expected_principal is not None and expected_principal != principal:
                raise AuthError("jira", "The Jira account changed. Reconnect the original account.")
            permissions = client.get("mypermissions", params={"permissions": "BROWSE_PROJECTS"})
            permissions.raise_for_status()
            if permissions.json()["permissions"]["BROWSE_PROJECTS"]["havePermission"] is not True:
                raise JiraToolError("jira", 403, "No project grants Browse Projects.")
            response = client.get(
                "search/jql",
                params={
                    "jql": arguments["jql"],
                    "fields": arguments.get("fields", "summary"),
                    "maxResults": arguments["limit"],
                },
            )
            response.raise_for_status()
            issues = response.json()["issues"]
            return principal, {"issues": [_issue(site, issue) for issue in issues]}
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 401:
            raise AuthError(
                "jira",
                "Jira Cloud refused the credential.",
                remedy="Reconnect using the email and classic API token for this site.",
            ) from exc
        if status == 403:
            raise JiraToolError(
                "jira", status, "Ask the site administrator for Jira access."
            ) from exc
        raise UpstreamError("jira", status, "Jira Cloud could not complete the search.") from exc
    except (httpx.RequestError, ValueError, KeyError, TypeError) as exc:
        raise UpstreamError("jira", 0, "Could not read the Jira Cloud response.") from exc


class JiraCloudClient:
    def __init__(self, site: str, authorization: str, principal: str) -> None:
        self.site = cloud_site(site)
        self.authorization = authorization
        self.principal = principal

    def is_configured(self) -> bool:
        return bool(self.authorization and self.principal.startswith(self.site + "/"))

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name != "jira_search" or not self.is_configured():
            raise ConfigError("Reconnect this Jira Cloud account before searching.")
        _, payload = search(
            self.site, self.authorization, arguments, expected_principal=self.principal
        )
        return payload
