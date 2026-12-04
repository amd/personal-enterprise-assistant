# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One-time import of an existing Microsoft Graph token into the OS keychain.

The slai-email / slai-teams Claude Code skills store their device-code token at
``~/.config/microsoft-graph/token.json``. That token comes from the *same*
pre-authorized app registration this application uses, so it can be adopted
directly -- no second sign-in, no re-consent.

This exists purely to save a round trip on a machine that already has one. The
device-code flow in ``auth.graph_auth`` remains the real onboarding path for a
user who has no such file, which is every user who does not run Claude Code.

Nothing secret is printed: only expiry, scope names, and a fingerprint.

    python scripts/import_graph_token.py [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chief_of_staff.auth.graph_auth import (
    CLIENT_ID,
    CREDENTIAL_NAME,
    GraphAuth,
    _decode_claims,
)
from chief_of_staff.auth.secrets import SecretStore

SKILL_TOKEN = Path.home() / ".config" / "microsoft-graph" / "token.json"


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Overwrite an existing token.")
    args = parser.parse_args()

    if not SKILL_TOKEN.is_file():
        print(f"No token at {SKILL_TOKEN}.", file=sys.stderr)
        print("Run `cos auth graph` to sign in instead.", file=sys.stderr)
        return 1

    try:
        raw = json.loads(SKILL_TOKEN.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"Could not read {SKILL_TOKEN}: {exc}", file=sys.stderr)
        return 1

    access = raw.get("access_token", "")
    refresh = raw.get("refresh_token", "")
    if not access and not refresh:
        print("That file holds neither an access nor a refresh token.", file=sys.stderr)
        return 1

    claims = _decode_claims(access)
    if claims.get("appid") and claims["appid"] != CLIENT_ID:
        # Adopting a token from a different registration would appear to work
        # and then fail on refresh, because our client_id would not match.
        print(
            f"Refusing: that token was issued to app {claims['appid']}, "
            f"not {CLIENT_ID}. Refresh would fail.",
            file=sys.stderr,
        )
        return 1

    store = SecretStore()
    if store.has(CREDENTIAL_NAME) and not args.force:
        print("A Graph token is already stored. Re-run with --force to replace it.")
        return 0

    # The skill stores an absolute expiry; fall back to "already expired" so the
    # first call refreshes rather than trusting a stale access token.
    expires_at = float(raw.get("expires_at") or 0)

    store.set_json(
        CREDENTIAL_NAME,
        {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": expires_at,
            "tenant": claims.get("tid") or raw.get("tenant_id") or "organizations",
            "scope": raw.get("scope", ""),
        },
    )

    scopes = sorted(claims.get("scp", "").split())
    remaining = expires_at - time.time()
    print(f"Imported into Credential Manager as {CREDENTIAL_NAME!r}")
    print(f"  source      : {SKILL_TOKEN}")
    print(f"  account     : {claims.get('upn') or claims.get('preferred_username') or 'unknown'}")
    print(f"  app id      : {claims.get('appid', 'unknown')}  (matches ours)")
    print(f"  refresh tok : {'yes' if refresh else 'NO -- will need re-auth'} "
          f"(sha256[:12]={fingerprint(refresh) if refresh else 'n/a'})")
    if expires_at:
        when = datetime.fromtimestamp(expires_at, tz=UTC).isoformat()
        state = "valid" if remaining > 0 else "expired, will refresh on first use"
        print(f"  access tok  : {state}, expiry {when}")
    print(f"  scopes      : {len(scopes)} granted")
    for interesting in ("Mail.ReadWrite", "Calendars.ReadWrite", "User.ReadBasic.All"):
        print(f"      {'yes' if interesting in scopes else 'NO '}  {interesting}")

    auth = GraphAuth()
    print(f"\nGraphAuth.is_authenticated() -> {auth.is_authenticated()}")
    print("No token value was printed. `cos auth status` will now report this source.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
