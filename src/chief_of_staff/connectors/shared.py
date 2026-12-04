# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Documents other people shared with this account.

Indexing only what the user created covers half a corporate corpus at best.
The deck that prompted this lives in a
colleague's OneDrive, was shared by link, and is therefore invisible to a
crawler that walks local folders. It is not on this machine at all.

So this is a *source*, a sibling of `outlook_mail`, not a mode of `files`. Its
unit of change is a Graph item rather than a directory entry, and almost all
of its work is deciding what **not** to download.

Measured against the real account (`.dev-docs/survey_shared.py`):

* `/me/drive/sharedWithMe` returned **500 items**, of which **180** were
  documents this codebase can extract -- the same order as the 581 local ones.
* Those 500 totalled **34.5 GB**, nearly all of it 158 video files. Filtering
  by extension *before* downloading is the difference between a few hundred
  megabytes and the lot.
* Every item carried `lastModifiedDateTime` and nearly all carried `size`, so
  "has this changed?" is answerable from the listing, with no download at all.
* Every item carried a `webUrl`, so a citation is an ordinary https link that
  opens through the desktop window's existing grant -- none of the `file://`
  work local documents needed.

**Downloaded files are kept**, not streamed and discarded. Pictures are read
at *index* time (see `files_images`), long after the fetch, so the bytes have
to still exist. Once cached, a shared document is an ordinary file to every
stage downstream.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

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
from .registry import register
from .shared_cache import MAX_DOWNLOAD_BYTES, cache_dir, cached_path

SOURCE = "shared"

#: Only what `files_extract` can read. Checked against the *name* before
#: anything is transferred: the surveyed account shared 158 videos and 51
#: loose images, and a connector that downloads first and filters second moves
#: tens of gigabytes to learn nothing.
EXTRACTABLE = frozenset({"pptx", "pptm", "docx", "pdf", "xlsx", "md", "txt"})

#: How many shared items to list in one pass. Above the 500 observed, so the
#: listing is complete on that account while still bounding an account that
#: shares far more.
MAX_LISTED = 1_000

#: How many documents to *download* in one pass. The listing is cheap and the
#: download is not, so a first run takes the newest few hundred and the next
#: sync continues -- the same shape as `files.MAX_FILES_PER_FETCH`.
MAX_DOWNLOADS_PER_FETCH = 300


def _fingerprint(size: int, modified: str) -> str:
    """What "unchanged" means for a shared document.

    Size and the server's own `lastModifiedDateTime`, both straight from the
    listing. Deliberately not a content hash and not an eTag: a hash means
    downloading the thing this check exists to avoid, and an eTag changes when
    metadata does -- a permission edit would re-download a 40 MB deck whose
    content nobody touched.
    """
    return f"{size}:{modified}"


def _stored_fingerprints() -> dict[str, str]:
    """``external_id -> fingerprint`` for shared documents already indexed.

    Reads the items table directly, for the reasons `files._stored_fingerprints`
    records: `source_state.cursor_json` is the slot the schema intended, and
    nothing in the codebase reads or writes it, so using it would mean
    building that machinery *and* keeping a second copy of state the items
    table already holds authoritatively.
    """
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
        return {}
    return {str(r["external_id"]): str(r["fingerprint"] or "") for r in rows}


def _extension(name: str) -> str:
    return Path(name).suffix.lower().lstrip(".")


def _kind_for(name: str) -> str:
    """The item kind, matching what `files` uses so both sort alike in the UI."""
    suffix = _extension(name)
    return {"pptm": "pptx", "markdown": "md"}.get(suffix, suffix)


def _parse_stamp(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


class SharedConnector:
    name = SOURCE
    credential = "graph"

    def __init__(self, client: Any = None) -> None:
        self._client = client

    def _graph(self) -> Any:
        if self._client is None:
            from ..integrations.graph.client import GraphClient

            self._client = GraphClient()
        return self._client

    # -- contract ---------------------------------------------------------

    def _enabled(self) -> bool:
        from ..config import get_settings
        from ..storage.db import get_connection
        from ..storage.scopes_repo import ScopesRepo

        scopes = ScopesRepo(get_connection(get_settings().db_path)).refs_for(SOURCE)
        return any(scope.kind == "collection" and scope.value == "sharedWithMe" for scope in scopes)

    def is_configured(self) -> bool:
        return self._enabled() and bool(self._graph().auth.is_authenticated())

    def check_auth(self) -> AuthStatus:
        if not self._enabled():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NOT_CONFIGURED,
                detail="Shared file indexing is disabled.",
                remedy="Enable it in Settings > Files.",
            )
        if not self._graph().auth.is_authenticated():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NEEDS_SIGN_IN,
                detail="No Microsoft Graph token.",
                remedy="cos auth graph",
            )
        return AuthStatus(source=SOURCE, state=AuthState.OK, account="Microsoft 365")

    def fetch(self, ctx: FetchContext) -> FetchResult:
        if "sharedWithMe" not in ctx.of_kind("collection"):
            return FetchResult(
                source=SOURCE, outcome=Outcome.SKIPPED, error="Shared file indexing is disabled."
            )
        started = time.monotonic()
        try:
            listed = self._graph().paged("/me/drive/sharedWithMe", max_items=MAX_LISTED)
        except Exception as exc:
            # `fetch` must not raise (connector contract). A Graph outage
            # costs this source one pass, not the whole sync.
            return FetchResult(
                source=SOURCE,
                outcome=Outcome.FAILED,
                error=f"sharedWithMe failed: {exc}"[:200],
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        from ..config import get_settings

        data_dir = Path(get_settings().data_dir)
        cache_dir(data_dir).mkdir(parents=True, exist_ok=True)
        known = _stored_fingerprints()

        candidates = self._candidates(listed)
        # Newest first, so a pass that hits the download cap takes the
        # documents most likely to be asked about and leaves the archive for
        # the next sync.
        candidates.sort(key=lambda c: str(c.get("lastModifiedDateTime") or ""), reverse=True)

        # Partitioned before anything is downloaded, so "48 of 176" has a real
        # denominator from the first document rather than only after the last.
        # The fingerprint check costs nothing here -- both halves of it come
        # from the listing -- which is the whole reason this source can say
        # how much work it has before doing any of it.
        unchanged = 0
        stale: list[tuple[dict[str, Any], str]] = []
        for entry in candidates:
            fingerprint = _fingerprint(
                int(entry.get("size") or 0), str(entry.get("lastModifiedDateTime") or "")
            )
            if known.get(str(entry["id"])) == fingerprint:
                unchanged += 1
                continue
            stale.append((entry, fingerprint))

        items: list[Item] = []
        failed = capped = 0
        reasons: dict[str, int] = {}
        # What this pass will attempt, not what is stale: the rest is left for
        # the next sync and counting it would stall the bar short of its end.
        expected = min(len(stale), MAX_DOWNLOADS_PER_FETCH)
        if expected:
            # Before the first byte moves. A first run is minutes of silence
            # otherwise, and silence and a hang look identical.
            ctx.progress(0, expected)

        for entry, fingerprint in stale:
            item_id = str(entry["id"])
            if len(items) >= MAX_DOWNLOADS_PER_FETCH:
                capped += 1
                continue

            path = cached_path(data_dir, item_id, _extension(str(entry.get("name") or "")))
            try:
                self._download(entry, path)
                text = extract(path)
                reason = ""
            except Unextractable as exc:
                failed += 1
                reason = str(exc)
                reasons[reason] = reasons.get(reason, 0) + 1
                text = ""
                if not exc.permanent:
                    # The rule `files` uses, for the same reason: a missing
                    # library or a half-written download is not a verdict on
                    # the document. Clearing the fingerprint keeps the item --
                    # its title is still worth finding -- while leaving it
                    # stale, so the next pass downloads and reads it again.
                    fingerprint = ""
            except Exception as exc:
                # A single document that will not download or will not open
                # must not cost the pass. No fingerprint is stored, so the
                # next sync tries it again rather than treating it as current.
                failed += 1
                reason = f"{type(exc).__name__}"
                reasons[reason] = reasons.get(reason, 0) + 1
                continue

            items.append(_to_item(entry, path, text, reason, fingerprint))
            # Counted on success, the same rule the cap above uses. A document
            # that would not download produced nothing and is tried again next
            # pass, so crediting it here would report work that did not happen
            # and could push the count past its own denominator.
            ctx.progress(len(items), expected)

        # Named at the end of the run, as `files` does and for the same
        # reason: a package this process cannot import is a fact about the
        # install, and reporting it once per document hides it.
        absent = missing_libraries() if failed else []
        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=Outcome.PARTIAL if absent else Outcome.OK,
            error=(
                f"{', '.join(absent)} not installed -- {failed} documents "
                "indexed as titles with no text. Reinstall the app's "
                "dependencies, then they re-read on the next sync."
                if absent
                else ""
            ),
            duration_ms=int((time.monotonic() - started) * 1000),
            stats={
                "listed": len(listed),
                "extractable": len(candidates),
                "changed": len(items),
                "unchanged": unchanged,
                "failed": failed,
                "over_cap": capped,
                "reasons": reasons,
            },
        )

    def _candidates(self, listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Flatten the listing to extractable files, before any download.

        `sharedWithMe` returns the shared *thing*, which may be a folder, and
        puts the useful metadata on `remoteItem` -- the copy that lives in the
        owner's drive. Reading the outer object alone gives a name but not
        always a size or a modified time.
        """
        out: list[dict[str, Any]] = []
        for raw in listed:
            remote = raw.get("remoteItem") or {}
            entry = {**remote, **{k: v for k, v in raw.items() if k != "remoteItem"}}
            if entry.get("folder") or not entry.get("file"):
                continue
            name = str(entry.get("name") or "")
            if _extension(name) not in EXTRACTABLE:
                continue
            if int(entry.get("size") or 0) > MAX_DOWNLOAD_BYTES:
                continue
            if not entry.get("id"):
                continue
            # The drive the file really lives in, which is the owner's and not
            # this account's -- the download path needs both.
            parent = remote.get("parentReference") or raw.get("parentReference") or {}
            entry["_drive_id"] = parent.get("driveId", "")
            entry["_remote_id"] = remote.get("id") or entry["id"]
            out.append(entry)
        return out

    def _download(self, entry: dict[str, Any], path: Path) -> None:
        """Fetch the bytes into the cache.

        By `driveId` + the *remote* item id rather than by the shared id:
        `/me/drive/items/{id}` addresses this account's drive, where a file
        somebody else owns does not exist.
        """
        drive = entry.get("_drive_id") or ""
        item_id = entry.get("_remote_id") or entry["id"]
        if not drive:
            raise CosError("no driveId for a shared item")
        route = f"/drives/{drive}/items/{item_id}/content"
        path.write_bytes(self._graph().download(route))


def _to_item(
    entry: dict[str, Any], path: Path, text: str, reason: str, fingerprint: str
) -> Item:
    name = str(entry.get("name") or path.name)
    created = _parse_stamp(str(entry.get("createdDateTime") or ""))
    modified = _parse_stamp(str(entry.get("lastModifiedDateTime") or ""))
    by = (entry.get("lastModifiedBy") or {}).get("user") or {}
    return Item(
        source=SOURCE,
        kind=_kind_for(name),
        # The Graph id, not the cache path. It survives a rename upstream and
        # a prune of the cache, and two people can share files with the same
        # name -- none of which a path identity survives.
        external_id=str(entry["id"]),
        title=Path(name).stem,
        # The SharePoint web URL. https, so it opens through the desktop
        # window's existing `opener:default` grant with none of the
        # `reveal_document` machinery local files need.
        url=str(entry.get("webUrl") or ""),
        body=text,
        author=str(by.get("email") or "").lower(),
        created_at=created,
        updated_at=modified or created,
        raw={
            "name": name,
            "path": str(path),
            "size": int(entry.get("size") or 0),
            "fingerprint": fingerprint,
            "unextractable": reason,
            "shared_by": str(by.get("displayName") or ""),
        },
    )


@register(SOURCE)
def _build() -> SharedConnector:
    return SharedConnector()
