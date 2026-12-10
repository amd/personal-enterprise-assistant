# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where a downloaded shared document lives on this machine.

Its own module, small on purpose: both the `shared` connector (which writes
the cache) and the picture provider (which reads it, much later) need to agree
on the layout, and neither should import the other to find out.

**Why a cache at all, rather than extracting from the download and discarding
it.** Pictures are read at *index* time, not at fetch time -- the indexer
re-opens a document when it embeds it, which can be minutes or a sync later.
Text could be extracted in the stream and thrown away; images cannot, because
nothing holds the bytes by then. Keeping the file makes a shared document
behave exactly like a local one for everything downstream: the same
extractors, the same picture reader, the same chunking.
"""

from __future__ import annotations

import re
from pathlib import Path

#: Graph item ids are opaque and long, and they are the only durable name a
#: shared document has. Everything outside this set is replaced, so the id can
#: never climb out of the cache directory or collide with a path separator.
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")

#: A ceiling on one download. The surveyed account shared 34.5 GB in total,
#: nearly all of it video; the extractable documents were a small fraction of
#: that, and anything approaching this size is not a document whose text is
#: worth the transfer.
MAX_DOWNLOAD_BYTES = 80_000_000


def cache_dir(data_dir: Path) -> Path:
    """The folder holding downloaded shared documents.

    Under ``data_dir`` rather than a temp directory, because it has to survive
    a restart: the fingerprint check that decides *not* to download again is
    only honest if the file from last time is still there.
    """
    return Path(data_dir) / "shared"


def cached_path(data_dir: Path, item_id: str, extension: str) -> Path:
    """Where the document with this Graph id is kept.

    Named by id rather than by filename. Two people can share documents with
    the same name, a name can contain anything, and a rename upstream should
    not orphan the copy we already hold -- the id survives all three.
    """
    suffix = extension.lower().lstrip(".")
    safe = _UNSAFE.sub("_", item_id)[:120]
    return cache_dir(data_dir) / f"{safe}.{suffix}" if suffix else cache_dir(data_dir) / safe
