# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Local documents: the decks, specs and notes under folders the user picked.

The odd one out in a different way from Hacker News. Every other source is
*fetched* -- an API is asked what changed since a timestamp, and it answers.
A filesystem answers no such question, so this connector asks it itself: walk
the configured folders, compare each file's size and modification time against
what is already stored, and extract text only from what actually moved.

That comparison is the whole performance story. Extracting 464 documents from a
real OneDrive tree took minutes; walking the same tree takes seconds. After the
first crawl almost nothing is new, so a run costs a directory walk and one
query -- which is what makes it safe to do on the ordinary sync schedule
instead of standing up a filesystem watcher.

**Documents are retrieval-only.** ``briefing.extract.is_task_candidate``
requires a personal signal -- someone addressed you, assigned you, invited you
-- and a file on disk carries none. So documents are searchable and citable but
never become tasks and never enter the briefing narrative, which is the right
default: a folder of 800 decks would otherwise manufacture 800 things to do.

Known gap: a file deleted from disk stays in the index. Nothing in the item
store expresses deletion, and inventing it here would mean a connector
reaching past its contract. ``cos docs prune`` is the intended home.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

from ..errors import CosError
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
)
from .files_extract import Unextractable, extract, missing_libraries
from .files_rules import MAX_BYTES, Skipped, walk
from .registry import register

SOURCE = "files"

# Not ``ctx.max_items``. That is sized for API pagination -- 200 is a sensible
# page of mail -- and a first crawl legitimately finds thousands of documents.
# The bound that matters is extraction, and the size/mtime check already means
# only genuinely new or changed files cost anything, so after the first run
# this cap is never reached.
MAX_FILES_PER_FETCH = 2_000


def _kind_for(path: Path) -> str:
    """The item kind, which is also what the UI shows as a type badge."""
    suffix = path.suffix.lower().lstrip(".")
    return {"pptm": "pptx", "markdown": "md"}.get(suffix, suffix)


def _fingerprint(size: int, mtime: float) -> str:
    """What "unchanged" means for a file.

    Size and modification time, never a content hash: hashing means reading,
    and reading is the cost this check exists to avoid. DigUp settled on the
    same pair (Indexer.swift:105) with a millisecond tolerance on the time,
    because filesystems and sync clients disagree in the last decimal place.
    """
    return f"{size}:{mtime:.3f}"


def _stored_fingerprints() -> dict[str, str]:
    """``external_id -> fingerprint`` for documents already indexed.

    A connector reaching into storage is a departure from the usual contract,
    which hands ``fetch`` everything it needs in a ``FetchContext``. The
    precedent is ``hackernews.is_configured`` reading its own scopes, and the
    alternative here is worse: ``source_state.cursor_json`` is the slot the
    schema intended for exactly this, but nothing reads or writes it anywhere
    in the codebase, so using it would mean building that machinery *and*
    keeping a second copy of state that the items table already holds
    authoritatively. Read the authority instead.
    """
    import sqlite3

    from ..config import get_settings
    from ..storage.db import get_connection

    try:
        conn = get_connection(get_settings().db_path)
        rows = conn.execute(
            "SELECT external_id, json_extract(raw_json, '$.fingerprint') AS fingerprint "
            "FROM items WHERE source = ?",
            (SOURCE,),
        ).fetchall()
    except (CosError, sqlite3.Error):
        # A database that does not exist yet, or has no schema, means nothing
        # is indexed -- which is a correct answer to "what is already here",
        # not a failure. The first crawl on a fresh install takes this path.
        return {}
    return {str(r["external_id"]): str(r["fingerprint"] or "") for r in rows}


class FilesConnector:
    name = SOURCE
    # Nothing to sign in to: the files are already on this machine, readable by
    # whoever is running the app. Configuration -- which folders -- is the only
    # question, as with Hacker News.
    credential = "none"

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        from ..config import get_settings
        from ..storage.db import get_connection
        from ..storage.scopes_repo import ScopesRepo

        try:
            repo = ScopesRepo(get_connection(get_settings().db_path))
            return bool([s for s in repo.list(SOURCE, enabled_only=True) if s.kind == "folder"])
        except CosError:
            return False

    def check_auth(self) -> AuthStatus:
        if not self.is_configured():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NOT_CONFIGURED,
                detail="No folders configured.",
                remedy='cos scopes add files folder "C:\\Users\\you\\OneDrive\\Projects"',
            )
        return AuthStatus(source=SOURCE, state=AuthState.OK, account="local disk")

    def fetch(self, ctx: FetchContext) -> FetchResult:
        started = time.monotonic()
        folders = ctx.of_kind("folder")
        if not folders:
            return FetchResult(
                source=SOURCE, outcome=Outcome.SKIPPED, error="No folders configured."
            )

        known = _stored_fingerprints()
        skipped = Skipped()
        candidates: list[tuple[Path, int, float]] = []
        missing_roots: list[str] = []
        cloud: list[Path] = []

        for folder in folders:
            root = Path(folder)
            if not root.is_dir():
                missing_roots.append(folder)
                continue
            for path in walk(root, skipped, cloud=cloud):
                try:
                    stat = path.stat()
                except OSError:
                    skipped.note("unreadable file")
                    continue
                if stat.st_size > MAX_BYTES:
                    skipped.note("too large")
                    continue
                candidates.append((path, stat.st_size, stat.st_mtime))

        # A placeholder's stat is the cloud file's real size and mtime, read
        # without hydrating it -- so the fingerprint check below still works.
        for path in cloud:
            try:
                stat = path.stat()
            except OSError:
                skipped.note("unreadable file")
                continue
            if stat.st_size > MAX_BYTES:
                skipped.note("too large")
                continue
            candidates.append((path, stat.st_size, stat.st_mtime))
        in_cloud = set(cloud)

        # Newest first, so a first crawl that hits the cap indexes the
        # documents most likely to be relevant and leaves the archive for the
        # next run. DigUp orders its queue the same way (IndexStore.swift:326).
        candidates.sort(key=lambda c: c[2], reverse=True)

        items: list[Item] = []
        unchanged = failed = 0
        reasons: dict[str, int] = {}

        # How many files this pass will actually open, counted before it opens
        # any of them. Counted rather than filtered, so the loop below keeps
        # its existing order -- there the cap is checked *before* the
        # fingerprint, which is what makes an unchanged file past the limit
        # count as "over the per-run limit" rather than as unchanged. Reusing
        # a partition here would quietly rewrite that statistic.
        stale = sum(
            1
            for path, size, mtime in candidates
            if known.get(str(path)) != _fingerprint(size, mtime)
        )
        expected = min(stale, MAX_FILES_PER_FETCH)
        if expected:
            ctx.progress(0, expected)

        for path, size, mtime in candidates:
            if len(items) >= MAX_FILES_PER_FETCH:
                skipped.note("over the per-run limit")
                continue
            fingerprint = _fingerprint(size, mtime)
            if known.get(str(path)) == fingerprint:
                unchanged += 1
                continue
            if path in in_cloud and not _hydrate(path, skipped):
                continue
            try:
                text = extract(path)
            except Unextractable as exc:
                failed += 1
                reason = str(exc)
                reasons[reason] = reasons.get(reason, 0) + 1
                # Stored anyway, with empty body and the reason in `raw`: the
                # filename is still worth finding. Whether the *fingerprint* is
                # stored with it is `permanent`'s question -- see `_to_item`.
                text = ""
                remember = exc.permanent
            else:
                reason = ""
                remember = True
            items.append(_to_item(path, size, mtime, text, reason, remember=remember))
            # An unextractable file is still an item here -- the filename is
            # worth finding and the fingerprint stops the next run paying for
            # the same failure -- so this advances on every file opened, not
            # only on the ones that yielded text.
            ctx.progress(len(items), expected)

        outcome = Outcome.OK
        error = ""
        if missing_roots:
            outcome = Outcome.PARTIAL if items else Outcome.FAILED
            error = f"folder not found: {', '.join(missing_roots[:3])}"

        # Said at the end of the run rather than per file, and said as a
        # *failure* rather than a statistic. A reviewer whose virtualenv
        # predated these packages indexed five documents as titles, asked five
        # questions about them, and was told each time that the record held no
        # text -- while every source reported green. One source reporting
        # yellow with the package names in it is the whole fix.
        absent = missing_libraries() if failed else []
        if absent:
            outcome = Outcome.PARTIAL if outcome is Outcome.OK else outcome
            error = "; ".join(
                part
                for part in (
                    error,
                    f"{', '.join(absent)} not installed -- "
                    f"{failed} documents indexed as titles with no text. "
                    "Reinstall the app's dependencies, then they re-read on the "
                    "next sync.",
                )
                if part
            )

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=outcome,
            error=error,
            duration_ms=int((time.monotonic() - started) * 1000),
            stats={
                "found": len(candidates),
                "changed": len(items),
                "unchanged": unchanged,
                "unextractable": failed,
                "reasons": reasons,
                "skipped": skipped.counts,
            },
        )


def _hydrate(path: Path, skipped: Skipped) -> bool:
    """Have the sync client download a cloud-only file into its folder.

    Reading every byte is what makes OneDrive (or any cloud-files provider)
    hydrate it, so the user's folder shows the file as downloaded -- the same
    state a person opening it would leave. A file that cannot be downloaded
    (offline, sync client not running) is skipped and stored nowhere, so the
    next sync tries again rather than caching an empty title as current.
    """
    try:
        with path.open("rb") as handle:
            while handle.read(1 << 20):
                pass
    except OSError as exc:
        from ..events import emit

        skipped.note("in the cloud, download failed")
        emit("files.hydrate_failed", name=path.name, error=str(exc)[:200])
        return False
    return True


def _to_item(
    path: Path, size: int, mtime: float, text: str, reason: str, *, remember: bool = True
) -> Item:
    stamp = datetime.fromtimestamp(mtime, tz=UTC)
    return Item(
        source=SOURCE,
        kind=_kind_for(path),
        # The path is the identity: stable while the file stays put, and a
        # moved file is legitimately a new item here, since nothing on Windows
        # offers a cheap durable id across a OneDrive sync.
        external_id=str(path),
        title=path.stem,
        # A real URI, so the value means something on its own. It is *not*
        # directly clickable -- the desktop window's opener grant covers
        # http/https/mailto/tel only -- which is what `reveal_document` is for.
        url=path.as_uri(),
        body=text,
        # No author: a file on disk carries no "who", the same reason Hacker
        # News leaves it blank. Signals stay at their defaults for the same
        # reason, which is what keeps documents out of the task pipeline.
        created_at=stamp,
        updated_at=stamp,
        raw={
            "path": str(path),
            "folder": str(path.parent),
            "size": size,
            # The skip-list for the next crawl, and therefore a promise that
            # this file has been dealt with. Left empty when it has not: an
            # environmental failure must not be cached as a verdict, or the
            # document is frozen as a title forever -- the next crawl matches
            # the fingerprint, counts it unchanged, and never opens it again.
            # No `--force` exists, so "forever" is the literal duration.
            "fingerprint": _fingerprint(size, mtime) if remember else "",
            "unextractable": reason,
        },
    )


@register(SOURCE)
def _build() -> FilesConnector:
    return FilesConnector()
