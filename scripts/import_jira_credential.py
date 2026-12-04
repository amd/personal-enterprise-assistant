# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Adopt the Jira MCP credential Claude Code already holds.

On a machine where the ``xilinx-atlassian`` MCP server is connected, the same
Authorization header this application needs is already in ``~/.claude.json``.
Copying it is not a second credential -- it is the same token, against the same
server, moved into storage this application owns.

Second users without Claude Code use ``cos auth jira`` instead.

The value is never printed, only its length and a fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.integrations.jira.mcp_client import (
    CREDENTIAL_NAME,
    URL_NAME,
)

CLAUDE_JSON = Path.home() / ".claude.json"
SERVER_NAME = "xilinx-atlassian"


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def main() -> int:
    if not CLAUDE_JSON.exists():
        print(f"No {CLAUDE_JSON}. Use `cos auth jira` instead.")
        return 1

    config = json.loads(CLAUDE_JSON.read_text(encoding="utf-8"))
    entry = (config.get("mcpServers") or {}).get(SERVER_NAME)
    if not entry:
        print(f"No {SERVER_NAME!r} server in {CLAUDE_JSON}.")
        return 1

    headers = entry.get("headers") or {}
    authorization = headers.get("Authorization") or headers.get("authorization")
    if not authorization:
        print(f"{SERVER_NAME!r} has no Authorization header.")
        return 1
    if "${input:" in authorization:
        print("The header still holds an unresolved ${input:...} placeholder.")
        print("Connect the server once via /mcp in Claude Code, then retry.")
        return 1

    url = entry.get("url") or ""
    store = SecretStore()
    store.set(CREDENTIAL_NAME, authorization)
    if url:
        store.set(URL_NAME, url)

    print(
        f"Imported Authorization: {len(authorization)} chars, "
        f"sha256[:12]={fingerprint(authorization)}"
    )
    print(f"Endpoint: {url or '(default)'}")
    print("Verify with: cos auth status")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
