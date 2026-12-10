# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Generate the Tauri update feed from an uploaded release installer."""

from __future__ import annotations

import argparse
import base64
import json
import re
from pathlib import Path
from urllib.parse import urlsplit


def _target(url: str, signature: str) -> dict[str, str]:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Update downloads require HTTPS without embedded credentials")
    signature = signature.strip()
    if not signature:
        raise ValueError("An update signature is required")
    try:
        base64.b64decode(signature, validate=True)
    except ValueError as exc:
        raise ValueError("Invalid update signature encoding") from exc
    return {"url": url, "signature": signature}


def build_manifest(
    version: str,
    url: str,
    signature: str,
    notes: str,
) -> dict[str, object]:
    """Only MSI clients may consume this feed; never auto-convert an NSIS install."""
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
        raise ValueError("Expected a semantic version")
    if not urlsplit(url).path.lower().endswith(".msi"):
        raise ValueError("The update target must be an MSI")
    platforms = {"windows-x86_64-msi": _target(url, signature)}
    return {
        "version": version,
        "notes": notes,
        "platforms": platforms,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--signature", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--notes", default="A new Priority release is available.")
    args = parser.parse_args()
    manifest = build_manifest(
        args.version,
        args.url,
        args.signature.read_text(),
        args.notes,
    )
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
