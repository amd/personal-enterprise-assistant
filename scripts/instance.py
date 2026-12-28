# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Give this worktree its own name and ports so it can run beside the others.

Several worktrees of this repo run the app at once. They collide on three
things, all of which are hardcoded rather than configurable:

* ``desktop/src/lib/api.ts`` -- ``BASE_URL`` names the backend port, so a
  second instance silently talks to the *first* instance's backend. This is
  the dangerous one: nothing fails, the window just shows another branch's
  data.
* ``desktop/vite.config.ts`` -- ``server.port`` with ``strictPort: true``, so
  Vite exits rather than falling back. Tauri starts Vite itself as
  ``beforeDevCommand``, so an occupied port kills the dev build and the error
  reads like a Tauri failure.
* ``desktop/src-tauri/tauri.conf.json`` -- ``build.devUrl`` must match that
  port, and the window ``title`` is the only way to tell two instances apart
  on screen. ``tauri.macos.conf.json`` replaces the window list on macOS, so it
  carries the same title.

Instances are named for Greek letters in order -- Alpha, Beta, Gamma -- and
this script takes the first name not already claimed by a sibling worktree.

**These edits are environment, not product, and must never be committed.**
The script marks these files ``--skip-worktree`` so an absent-minded
``git add -A`` cannot pick them up. To change a window title *as a product
change*, run ``--release`` first, make the edit, and commit it.

    python scripts/instance.py            # claim a name and ports, show the plan
    python scripts/instance.py --apply    # write the files and protect them
    python scripts/instance.py --status   # what this worktree is, and its siblings
    python scripts/instance.py --release  # unprotect the files to commit a real change
"""

from __future__ import annotations

import argparse
import re
import socket
import subprocess
import sys
from pathlib import Path

# Enough names that running out means something is wrong, not that we were stingy.
LETTERS = [
    "Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta",
    "Eta", "Theta", "Iota", "Kappa", "Lambda", "Mu",
]

# The unnamed primary keeps the defaults every fresh clone has; named instances
# start past them so a clone that has never run this script is never disturbed.
BACKEND_BASE = 8770
VITE_BASE = 1440

ROOT = Path(__file__).resolve().parents[1]
API_TS = ROOT / "desktop" / "src" / "lib" / "api.ts"
VITE_TS = ROOT / "desktop" / "vite.config.ts"
TAURI_JSON = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
TAURI_MACOS_JSON = TAURI_JSON.with_name("tauri.macos.conf.json")
MANAGED = (API_TS, VITE_TS, TAURI_JSON, TAURI_MACOS_JSON)
COS = ".venv/Scripts/cos.exe" if sys.platform == "win32" else ".venv/bin/cos"

TITLE_RE = re.compile(
    r'"title"\s*:\s*"(?P<product>Personal Enterprise Assistant|Chief of Staff)'
    r'(?: - (?P<name>[A-Za-z]+))?"'
)


def port_is_free(port: int) -> bool:
    """True if nothing is listening. Binds rather than connects.

    A connect-probe cannot distinguish "free" from "bound but not yet
    accepting", which is exactly the state a sibling instance is in while its
    Vite child starts up.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def sibling_worktrees() -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    prefix = "worktree "
    paths = [Path(ln[len(prefix) :]) for ln in out.splitlines() if ln.startswith(prefix)]
    return [p for p in paths if p.resolve() != ROOT]


def claimed_names() -> dict[str, Path]:
    """Which Greek names sibling worktrees have already taken."""
    taken: dict[str, Path] = {}
    for wt in sibling_worktrees():
        conf = wt / "desktop" / "src-tauri" / "tauri.conf.json"
        if not conf.is_file():
            continue
        match = TITLE_RE.search(conf.read_text(encoding="utf-8"))
        if match and match.group("name"):
            taken[match.group("name")] = wt
    return taken


def this_name() -> str | None:
    if not TAURI_JSON.is_file():
        return None
    match = TITLE_RE.search(TAURI_JSON.read_text(encoding="utf-8"))
    return match.group("name") if match else None


def allocate() -> tuple[str, int, int]:
    """First unclaimed name, then the first genuinely free port pair past it.

    The name and the ports are allocated separately on purpose: a name can be
    free while its nominal ports are held by something unrelated, and silently
    reusing a busy port is the failure this script exists to prevent.
    """
    taken = claimed_names()
    mine = this_name()
    name = next((n for n in LETTERS if n not in taken or n == mine), None)
    if name is None:
        raise SystemExit(f"All {len(LETTERS)} instance names are claimed: {', '.join(taken)}")

    # Ports this worktree already holds count as available TO IT, even though
    # they are bound. Otherwise re-running --apply while the stack is up walks
    # the instance onto a fresh pair, and the running app -- still on the old
    # one -- quietly stops matching its own config. Whether the occupant is us
    # is the whole difference between "taken" and "already ours".
    mine_backend, mine_vite = backend_port(), vite_port()

    def available(port: int, ours: int | None) -> bool:
        return port == ours or port_is_free(port)

    for offset in range(len(LETTERS) * 2):
        backend, vite = BACKEND_BASE + offset, VITE_BASE + offset
        if available(backend, mine_backend) and available(vite, mine_vite):
            return name, backend, vite
    raise SystemExit("No free backend/Vite port pair found -- is something leaking ports?")


def skip_worktree(enable: bool) -> None:
    flag = "--skip-worktree" if enable else "--no-skip-worktree"
    for path in MANAGED:
        subprocess.run(
            ["git", "-C", str(ROOT), "update-index", flag, str(path.relative_to(ROOT))],
            check=True,
        )


def apply(name: str, backend: int, vite: int) -> None:
    # Unprotect first: git refuses to update the index for a skip-worktree file,
    # so a re-run would otherwise fail on the second invocation rather than the first.
    skip_worktree(False)

    api = API_TS.read_text(encoding="utf-8")
    api = re.sub(r'(const BASE_URL = "http://127\.0\.0\.1:)\d+(")', rf"\g<1>{backend}\g<2>", api)
    API_TS.write_text(api, encoding="utf-8")

    cfg = VITE_TS.read_text(encoding="utf-8")
    cfg = re.sub(r"(\bport:\s*)\d+(,\s*\n\s*strictPort)", rf"\g<1>{vite}\g<2>", cfg)
    VITE_TS.write_text(cfg, encoding="utf-8")

    conf = TAURI_JSON.read_text(encoding="utf-8")
    conf = re.sub(
        r'("devUrl"\s*:\s*"http://localhost:)\d+(")', rf"\g<1>{vite}\g<2>", conf
    )
    conf = TITLE_RE.sub(rf'"title": "\g<product> - {name}"', conf, count=1)
    TAURI_JSON.write_text(conf, encoding="utf-8")

    macos = TAURI_MACOS_JSON.read_text(encoding="utf-8")
    macos = TITLE_RE.sub(rf'"title": "\g<product> - {name}"', macos, count=1)
    TAURI_MACOS_JSON.write_text(macos, encoding="utf-8")

    skip_worktree(True)


def status() -> None:
    name = this_name()
    label = name or "unnamed (primary)"
    print(f"this worktree : {ROOT.name}  ->  {label}")
    if API_TS.is_file():
        found = re.search(r"127\.0\.0\.1:(\d+)", API_TS.read_text(encoding="utf-8"))
        if found:
            port = int(found.group(1))
            print(f"  backend     : {port} ({'free' if port_is_free(port) else 'in use'})")
    if VITE_TS.is_file():
        text = VITE_TS.read_text(encoding="utf-8")
        found = re.search(r"\bport:\s*(\d+),\s*\n\s*strictPort", text)
        if found:
            port = int(found.group(1))
            print(f"  vite        : {port} ({'free' if port_is_free(port) else 'in use'})")
    protected = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-v", *(str(p.relative_to(ROOT)) for p in MANAGED)],
        capture_output=True, text=True, check=True,
    ).stdout
    guarded = [ln.split(" ", 1)[1] for ln in protected.splitlines() if ln.startswith("S ")]
    print(f"  protected   : {len(guarded)}/{len(MANAGED)} files held from commits")
    siblings = claimed_names()
    named = ", ".join(f"{n} ({p.name})" for n, p in siblings.items())
    print("siblings      : " + (named or "none named"))
    print()
    print("launch backend with BOTH -- the second is not optional:")
    print(
        f"  COS_API_PORT={backend_port()} COS_DEV_VITE_PORT={vite_port()}"
        f" {COS} serve"
    )
    print("  (without COS_DEV_VITE_PORT the backend admits only Vite 1420 and")
    print("   rejects this instance's own UI with 400 Disallowed CORS origin)")


def backend_port() -> int | None:
    if not API_TS.is_file():
        return None
    found = re.search(r"127\.0\.0\.1:(\d+)", API_TS.read_text(encoding="utf-8"))
    return int(found.group(1)) if found else None


def vite_port() -> int | None:
    if not VITE_TS.is_file():
        return None
    found = re.search(r"\bport:\s*(\d+),\s*\n\s*strictPort", VITE_TS.read_text(encoding="utf-8"))
    return int(found.group(1)) if found else None


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--apply", action="store_true", help="write the files and protect them"
    )
    group.add_argument(
        "--status", action="store_true", help="show this worktree's name and ports"
    )
    group.add_argument(
        "--release", action="store_true", help="unprotect the files to commit"
    )
    args = parser.parse_args()

    if args.status:
        status()
        return 0
    if args.release:
        skip_worktree(False)
        print("Released. These files are now committable:")
        for path in MANAGED:
            print(f"  {path.relative_to(ROOT)}")
        print("Re-run with --apply afterwards to protect them again.")
        return 0

    name, backend, vite = allocate()
    if args.apply:
        apply(name, backend, vite)
        print(f"This worktree is now {name}: backend {backend}, Vite {vite}.")
        print("The edited files are held from commits; --release to change one.")
    else:
        print(f"Would claim {name}: backend {backend}, Vite {vite}.  Re-run with --apply.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
