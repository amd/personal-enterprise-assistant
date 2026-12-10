# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Back up the user's projects to a temporary JSON file, and restore them.

The installed app does the same through ``cos backup`` (and the installer runs it
on every update); see ``chief_of_staff.storage.user_backup``.

A development aid for testing database changes -- a new migration, a deleted or
recreated ``cos-v2.db`` -- without retyping projects afterwards. Projects are
the one thing in that database a sync cannot rebuild (#22).

What a snapshot holds:

* **Projects** -- key, title, instructions, priority order. Administrative is
  recorded for reference but never restored: every migrated database seeds it,
  and its instructions are fixed.
* **Manual moves** -- tasks the user moved by hand (``project_locked = 1``).
  Model assignments are not saved; the next sync recomputes them.

Restoring is additive and keeps keys. A project already present under the same
key is updated to the snapshot's title, instructions and position; projects not
in the snapshot are left alone. A snapshot project whose title now belongs to a
different project is skipped and reported, since titles must be unique.

Manual moves are matched by ``task_key``, which is derived from the source
thread and the task's intent -- not from wording -- so a task rebuilt by a
resync gets the same key. Right after recreating the database there are no
tasks yet: restore the projects, run a sync, then restore again to put the
moves back. Restore is safe to repeat.

Stop the app's sync first (or close the app); a restore during a sync waits on
the database lock but may race the association stage.

Usage:
    python scripts/projects_snapshot.py backup                 # to %TEMP%
    python scripts/projects_snapshot.py restore                # newest backup
    python scripts/projects_snapshot.py restore FILE --dry-run
    python scripts/projects_snapshot.py list
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chief_of_staff.config import get_settings
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.user_backup import (
    FORMAT,
    RestoreReport,
    restore_snapshot,
    take_snapshot,
    write_snapshot_to,
)
from chief_of_staff.time_utils import utc_now

# The snapshot logic lives in the app (`storage/user_backup.py`), shared with
# `cos backup` and the installer; this script only keeps a developer's copies
# in a temporary directory, apart from the installer's own backups.
__all__ = ["FORMAT", "RestoreReport", "restore_snapshot", "take_snapshot"]

SNAPSHOT_DIR = Path(tempfile.gettempdir()) / "cos-projects"
PREFIX = "projects-"


def write_snapshot(snapshot: dict[str, Any], out: Path | None = None) -> Path:
    if out is None:
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        out = SNAPSHOT_DIR / f"{PREFIX}{stamp}.json"
    return write_snapshot_to(snapshot, out)


def newest_snapshot(directory: Path = SNAPSHOT_DIR) -> Path | None:
    found = sorted(directory.glob(f"{PREFIX}*.json")) if directory.is_dir() else []
    return found[-1] if found else None


# -- CLI ------------------------------------------------------------------------


def _open(db: Path | None) -> tuple[sqlite3.Connection, Path]:
    path = db or get_settings().db_path
    if not path.exists():
        raise SystemExit(f"No database at {path}.")
    return connect(path), path


def cmd_backup(args: argparse.Namespace) -> int:
    conn, path = _open(args.db)
    snapshot = take_snapshot(conn, db_path=path)
    out = write_snapshot(snapshot, args.out)
    users = [p for p in snapshot["projects"] if not p["is_default"]]
    print(f"Backed up {len(users)} project(s) and {len(snapshot['moves'])} manual move(s)")
    print(f"  from {path} (schema {snapshot['schema_version']})")
    print(f"  to   {out}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    source = args.file or newest_snapshot()
    if source is None:
        print(f"No snapshot given and none in {SNAPSHOT_DIR}.", file=sys.stderr)
        return 1
    snapshot = json.loads(Path(source).read_text(encoding="utf-8"))
    conn, path = _open(args.db)
    # The app migrates on start; doing it here means a restore into a freshly
    # created or older database has the tables and columns it writes to.
    applied = migrate(conn)
    if applied:
        print(f"Migrated {path} through {applied[-1].version:03d}.")
    report = restore_snapshot(conn, snapshot, dry_run=args.dry_run)

    verb = "Would restore" if args.dry_run else "Restored"
    print(f"{verb} from {source} into {path}")
    print(f"  projects created: {', '.join(report.created) or 'none'}")
    print(f"  projects updated: {', '.join(report.updated) or 'none'}")
    for skipped in report.skipped:
        print(f"  project skipped:  {skipped}")
    missing_projects = (
        f", {report.moves_missing_project} project(s) missing"
        if report.moves_missing_project
        else ""
    )
    print(
        f"  manual moves: {report.moves_restored} restored, {report.moves_unchanged} already "
        f"in place, {report.moves_missing_task} task(s) not found{missing_projects}"
    )
    if report.moves_missing_task:
        print("  Tasks not found yet: run a sync, then restore again to put those moves back.")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    found = sorted(SNAPSHOT_DIR.glob(f"{PREFIX}*.json")) if SNAPSHOT_DIR.is_dir() else []
    if not found:
        print(f"No snapshots in {SNAPSHOT_DIR}.")
        return 0
    for path in found:
        data = json.loads(path.read_text(encoding="utf-8"))
        users = sum(1 for p in data.get("projects", []) if not p.get("is_default"))
        print(f"{path.name}  {users} project(s), {len(data.get('moves', []))} move(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path, help="database to use (default: the app's cos-v2.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("backup", help="write projects and manual moves to a JSON file")
    backup.add_argument("--out", type=Path, help=f"file to write (default: {SNAPSHOT_DIR})")
    backup.set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="put projects and manual moves back")
    restore.add_argument("file", nargs="?", type=Path, help="snapshot (default: newest)")
    restore.add_argument("--dry-run", action="store_true", help="report, change nothing")
    restore.set_defaults(func=cmd_restore)

    listing = sub.add_parser("list", help=f"list snapshots in {SNAPSHOT_DIR}")
    listing.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
