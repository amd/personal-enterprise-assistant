# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Legacy Jira credential routing only adopts the previously trusted endpoint."""

import hashlib
import json

from chief_of_staff.auth.connect import token_header
from chief_of_staff.integrations.jira import mcp_client


def test_legacy_target_bound_to_historical_endpoint(tmp_path, monkeypatch):
    original = "https://example.test/old"
    new = "https://other.example.test/new"
    profile = tmp_path / "deployment.json"
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(profile))
    monkeypatch.setattr(
        mcp_client, "_LEGACY_TARGET_SHA256", hashlib.sha256(original.encode()).hexdigest()
    )

    def write(url):
        profile.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "connections": [
                        {
                            "id": "jira",
                            "type": "jira",
                            "label": "Jira",
                            "authMethod": "mcp-basic",
                            "endpoint": url,
                        }
                    ],
                }
            )
        )

    write(original)
    assert mcp_client.legacy_default_url() == original
    write(new)
    assert mcp_client.legacy_default_url() == ""


class TestTheOnPremScheme:
    def test_it_is_token_not_bearer(self):
        assert token_header("abc") == "Token abc"

    def test_bearer_would_be_wrong(self):
        """Stated as its own assertion because the mistake is specific: this
        is the value prior knowledge about Jira Server/DC argues for, and it
        is refused at the endpoint."""
        assert not token_header("abc").startswith("Bearer")
