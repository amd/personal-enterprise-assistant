# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Jira endpoints, pinned across the two surfaces that name them.

The backend knows both MCP endpoints by name; so does the onboarding wizard,
because the screen has to send one. Two copies of a URL drift, and the way
this one drifts is silent: the wizard would keep accepting a credential and
storing it against an endpoint the backend no longer considers current, and
the only symptom would be Jira quietly returning nothing.

So the TypeScript is read as text and compared. Parsing a constant out of a
source file is ugly; it is less ugly than the failure it prevents, and the
alternative -- generating the frontend constant from Python, like
`openapi.json` -- is a build step's worth of machinery for two strings.

The *scheme* is pinned here too. `Token` versus `Bearer` is not a preference:
at `xilinx_atlassian`, a valid PAT presented as `Bearer` answers HTTP 401
before Jira sees it, and Jira Server/DC PATs are conventionally `Bearer`
everywhere else -- so this is precisely the value a well-informed reader would
"fix" in the wrong direction.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from chief_of_staff.auth.connect import token_header
from chief_of_staff.integrations.jira.mcp_client import DEFAULT_URL, ONPREM_URL

STEP = Path(__file__).resolve().parents[1] / "desktop/src/components/onboarding/JiraStep.tsx"


@pytest.fixture(scope="module")
def step_source() -> str:
    return STEP.read_text(encoding="utf-8")


def _const(source: str, name: str) -> str:
    match = re.search(rf'const {name}\s*=\s*"([^"]+)"', source)
    assert match, f"{name} is not declared in {STEP.name}"
    return match.group(1)


class TestTheTwoSurfacesAgree:
    def test_the_wizard_sends_the_endpoint_the_backend_knows(self, step_source: str):
        assert _const(step_source, "ONPREM_URL") == ONPREM_URL

    def test_the_two_endpoints_are_not_the_same_server(self):
        """A copy-paste that pointed on-prem at the Cloud endpoint would make
        the new screen look like it worked and fetch nothing."""
        assert ONPREM_URL != DEFAULT_URL

    def test_both_are_https(self):
        """`_call` ships the Authorization header to whatever URL is stored, so
        a plain-HTTP endpoint here would put a credential on the wire in
        cleartext. `store_jira` refuses one, and these must never be the thing
        it has to refuse."""
        assert ONPREM_URL.startswith("https://")
        assert DEFAULT_URL.startswith("https://")


class TestTheOnPremScheme:
    def test_it_is_token_not_bearer(self):
        assert token_header("abc") == "Token abc"

    def test_bearer_would_be_wrong(self):
        """Stated as its own assertion because the mistake is specific: this
        is the value prior knowledge about Jira Server/DC argues for, and it
        is refused at the endpoint."""
        assert not token_header("abc").startswith("Bearer")
