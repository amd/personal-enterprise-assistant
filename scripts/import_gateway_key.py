# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One-time import of the AMD gateway subscription key into the OS keychain.

Claude Code stores it in ``~/.claude.json`` under
``env.ANTHROPIC_CUSTOM_HEADERS`` as ``Ocp-Apim-Subscription-Key: <value>``.
This lifts it into Windows Credential Manager under this application's own
service name, so Chief of Staff no longer depends on Claude Code being
installed -- the same portability move already made for Graph and Jira.

The value is never printed. Only its length and a fingerprint are reported, so
the import can be verified without the secret entering a terminal, a log, or a
transcript.

    python scripts/import_gateway_key.py [--from-env]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chief_of_staff.auth.secrets import SecretStore
from chief_of_staff.config import get_settings

CLAUDE_JSON = Path.home() / ".claude.json"
HEADER_NAME = "Ocp-Apim-Subscription-Key"


def parse_custom_headers(raw: str) -> dict[str, str]:
    """Parse the "Name: Value" (comma or newline separated) header string."""
    headers: dict[str, str] = {}
    for part in raw.replace("\n", ",").split(","):
        name, sep, value = part.partition(":")
        if sep and name.strip():
            headers[name.strip()] = value.strip()
    return headers


def from_claude_json() -> tuple[str | None, str | None]:
    """Returns (subscription_key, base_url)."""
    if not CLAUDE_JSON.is_file():
        return None, None
    env = json.loads(CLAUDE_JSON.read_text(encoding="utf-8")).get("env", {})
    headers = parse_custom_headers(env.get("ANTHROPIC_CUSTOM_HEADERS", ""))
    return headers.get(HEADER_NAME), env.get("ANTHROPIC_BASE_URL")


def from_environment() -> tuple[str | None, str | None]:
    headers = parse_custom_headers(os.environ.get("ANTHROPIC_CUSTOM_HEADERS", ""))
    return headers.get(HEADER_NAME), os.environ.get("ANTHROPIC_BASE_URL")


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--from-env",
        action="store_true",
        help="Read the ambient environment instead of ~/.claude.json.",
    )
    args = parser.parse_args()

    key, base_url = from_environment() if args.from_env else from_claude_json()
    source = "environment" if args.from_env else str(CLAUDE_JSON)

    if not key:
        print(f"No {HEADER_NAME} found in {source}.", file=sys.stderr)
        return 1

    settings = get_settings()
    store = SecretStore()
    secret_key = f"cloud.{settings.models.cloud_provider_name}.key"

    existing = store.get(secret_key)
    if existing == key:
        print(f"Already stored, unchanged  (len={len(key)}, sha256[:12]={fingerprint(key)})")
    else:
        store.set(secret_key, key)
        verb = "Updated" if existing else "Imported"
        print(f"{verb} {secret_key}  (len={len(key)}, sha256[:12]={fingerprint(key)})")

    if base_url:
        store.set(f"cloud.{settings.models.cloud_provider_name}.base_url", base_url)
        print(f"Stored base_url: {base_url}")

    print(f"Source: {source}")
    print("The value itself was not printed and is now in Windows Credential Manager.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
