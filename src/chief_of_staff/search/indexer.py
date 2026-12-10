# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keeping the vector store level with the item store.

This is the "index just keeps updating" half of retrieval. It is incremental by
construction: ``ItemVectorsRepo.pending`` asks only for items with no vector
for this model or one built from content that has since changed, so a pass over
an unchanged corpus embeds nothing and costs one query.

Failure is per batch, not per pass. A briefing that dies because one mail made
the embedding server unhappy would be a worse outcome than an index that is
short a few vectors -- the same reasoning that makes ``Connector.fetch`` unable
to raise and ``_router`` return None rather than failing a run.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..errors import CosError, UpstreamError
from ..events import emit
from ..storage.vectors_repo import ItemVectorsRepo, Pending, VectorWrite
from .vector import Embedder

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..connectors.files_images import Picture

#: Given an item, the pictures inside it. Injected, so this module never
#: learns that a `files` item key encodes a path.
PictureSource = Callable[[Pending], "list[Picture]"]

#: Given picture bytes, vectors in the same space as the text ones.
ImageEmbedder = Callable[[Sequence[bytes]], list[list[float]]]

# The binding limit is llama-server's *physical batch*, 512 tokens by default,
# and it applies per input rather than per request -- so a single long mail
# fails a request of one just as surely as a request of thirty-two. It arrives
# as HTTP 500 from Lemonade with llama-server's message nested two levels deep,
# not as a 4xx naming the offending input.
#
# Measured on the real corpus, because character-to-token density varies more
# than it seems: the same 2000 characters came to 938 tokens in one mail and
# 533 in another (2.1 vs 3.8 chars per token). The budget below is set against
# the *dense* end, so that prose, code and quoted headers all clear the limit.
#
# 3,000 rather than the 900 this was for most of its life. 900 was sized for
# llama-server's 512-token physical batch (#22); raising that batch per model
# -- `cos lemonade embed-setup` -- moves the wall to the model's 2048-token
# context window, and that is where it stops. The ceiling cannot be raised from
# here: `-c` is on Lemonade's reserved-argument list, and `lemonade load
# --ctx-size 8192` is accepted and then ignored, because the catalogue reports
# `max_context_window: 2048` for this model and Lemonade enforces that.
#
# So the budget is 2048 tokens' worth of the *densest* content, and prose is
# not the dense end. GitHub bodies carry code, URLs and diffs: the worst
# measured here was 3,757 characters in 2,317 tokens -- 1.62 chars per token,
# against 2.1 for dense mail. 2048 x 1.62 is ~3,300, so 3,000 keeps about 10%
# margin. Checked by embedding the 40 densest chunks in the real store at 3,400,
# 3,000 and 2,800; all three passed, and 4,000 did not.
#
# Too high and nothing errors. `index_vectors` catches the over-long input,
# halves the text and retries, so the index quietly rebuilds at reduced
# coverage -- which is what `cos doctor`'s embedding-capacity row exists to
# catch. At 4,000 that cost 225 items their full text, and only three inputs
# were genuinely too long: one bad input fails its whole batch of 32.
#
# This is a *chunk* budget now, not a truncation point. Text past it is
# embedded as the next chunk rather than discarded, which is what took the
# corpus from 34% embedded to all of it.
EMBED_CHARS = 3_000

# Carried from the end of one chunk into the start of the next, so a sentence
# straddling a boundary is intact in one of them. Cheap insurance: 200 chars
# is 5% more vectors.
CHUNK_OVERLAP = 200

# What `cos lemonade embed-setup` sets llama-server's logical and physical
# batch to. Well above anything EMBED_CHARS can produce -- the point is to stop
# the batch being the binding constraint at all, leaving the model's 2048-token
# context window as the only limit, which is where it belongs.
EMBED_BATCH = 8192

# A dense outlier can still exceed it. Rather than lose the batch, the texts
# are halved and retried once: an item embedded from less text is worth far
# more than an item with no vector at all.
RETRY_DIVISOR = 2

# Leave room below llama-server's 512-token physical batch for special
# tokens. A UTF-8 byte budget also bounds input that tokenizes one byte at a time.
PHYSICAL_BATCH_RETRY_BYTES = 480

# Large enough that request overhead stops mattering, small enough that one
# failure does not cost a hundred items' work.
BATCH = 32

# Images are batched far smaller than text. A picture costs roughly seven times
# a text chunk to embed (DigUp's reference figures: 0.32s against 0.045s), and
# the payload is base64 rather than prose -- a batch of 32 pictures is tens of
# megabytes of JSON against a few tens of kilobytes for 32 chunks.
IMAGE_BATCH = 4

# Where image chunk numbers start, keeping them in a numbering space of their
# own. `(item_key, chunk_index)` is unique, so images and text cannot both
# count from zero; offsetting rather than continuing after the text chunks
# means an image's ordinal stays the same when the document's prose is edited,
# and that a row's index alone says which kind it is -- a cross-check on
# `modality` rather than a second source of truth for it.
IMAGE_CHUNK_BASE = 100_000


@dataclass(frozen=True, slots=True)
class IndexOutcome:
    embedded: int = 0
    failed: int = 0
    batches: int = 0
    shortened: int = 0
    #: Vectors written. Larger than ``embedded`` whenever anything was long
    #: enough to split, and the ratio is the cheapest read on how much of the
    #: corpus the old single-vector scheme was dropping.
    chunks: int = 0
    #: How many of ``chunks`` were pictures. Reported separately because they
    #: cost about seven times a text chunk, so a pass that looks slow is
    #: usually explained by this number rather than by the item count.
    images: int = 0
    # Carried rather than only emitted. `events.emit` is a no-op when nothing
    # is subscribed, so a CLI run reported "663 failed" with the reason going
    # nowhere at all -- the same trap that cost `model_routes` a table.
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.failed == 0


def text_for(title: str, body: str) -> str:
    """The first chunk. Kept as the one-chunk case of ``chunks_for``."""
    return chunks_for(title, body)[0]


def chunks_for(title: str, body: str, *, budget: int = EMBED_CHARS) -> list[str]:
    """What actually gets embedded, as one or more chunks.

    **The title is repeated on every chunk**, not just the first. On a long
    mail thread the subject is often the only text that names the topic, so
    chunk 7 of a quoted reply chain is otherwise a context-free slab of prose
    that matches nothing a user would ask. Repeating it costs a few tokens per
    chunk and makes every chunk independently answerable, which is the whole
    point of chunking.

    Short items produce exactly one chunk, byte-identical to what the
    pre-chunking indexer stored. That is deliberate and is what answers
    migration 006's objection to chunking: a 69-character Teams message -- the
    median for that source -- must not become several near-duplicate hits.
    Only text that genuinely exceeds the budget is split.

    Splits on a paragraph or sentence boundary where one exists near the end of
    the budget, because a chunk that starts mid-clause embeds badly: the vector
    is dominated by a fragment whose meaning depends on text in the previous
    chunk.
    """
    head = title.strip()
    text = body.strip()
    prefix = f"{head}\n\n" if head else ""

    if not text:
        return [prefix.strip() or ""]

    room = max(budget - len(prefix), budget // 4)
    if len(text) <= room:
        return [f"{prefix}{text}"]

    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + room, len(text))
        if end < len(text):
            end = _boundary(text, start, end)
        chunks.append(f"{prefix}{text[start:end].strip()}")
        if end >= len(text):
            break
        # Overlap backwards from the cut, never past the start of this chunk --
        # a budget smaller than the overlap would otherwise loop forever.
        start = max(end - CHUNK_OVERLAP, start + 1)
    return chunks


def has_words(text: str) -> bool:
    """Whether a passage is prose, as opposed to a machine's output.

    At least one letter, and letters at least a quarter of all non-whitespace.
    A compile log, a base64 blob and a CSV of floats all fail; a meeting
    transcript passes. Ported from DigUp's ``SearchText.hasWords``
    (SearchText.swift:37), which exists for the same reason.

    Measured need: one real OneDrive tree held 2,746 ``.txt`` files that were
    ML compile logs, and the *same extension* held ``meeting_transcripts/``.
    Nothing about the file separates them -- name, folder and size are no help
    -- but the text itself is unmistakable.
    """
    letters = others = 0
    for char in text:
        if char.isspace():
            continue
        if char.isalpha():
            letters += 1
        else:
            others += 1
    return letters > 0 and letters * 4 >= others


#: ``[slide 12]`` and ``[page 7]``, written inline by the document extractors.
#: Parsed back out here rather than threaded through as metadata: the marker
#: travels with the text through chunking for free, and a chunk that spans a
#: slide boundary is correctly attributed to the slide it *starts* on.
_LOCATION = re.compile(r"\[(slide|page|sheet) ([^\]]{1,24})\]")


def location_of(chunk: str, index: int) -> str:
    """Display-ready position of a chunk: "slide 12", "page 7", "chunk 3".

    Falls back to the ordinal because every chunk can be cited to *something*
    -- a mail has no pages, and "chunk 3 of 14" is still more use to someone
    checking a claim than the bare filename.
    """
    found = _LOCATION.search(chunk)
    if found is not None:
        return f"{found.group(1)} {found.group(2)}"
    return f"chunk {index + 1}"


def embeddable_chunks(title: str, body: str, *, budget: int = EMBED_CHARS) -> list[tuple[int, str]]:
    """``(chunk_index, text)`` for the chunks worth a vector.

    Chunking says where a document divides; this says which of the pieces are
    *prose*. A local document is routinely both at once -- a specification with
    a thousand-row appendix, a report ending in raw measurements -- and the
    numeric half embeds to a vector that means nothing while still competing
    for every query. ``has_words`` is the test, and the dropped chunks remain
    keyword-searchable: FTS5 indexes ``items`` directly by trigger, with no
    opinion about what is prose.

    Indices are the *original* positions, so a surviving chunk still says where
    in the document it came from even when earlier ones were dropped.

    **At least one chunk always survives.** ``ItemVectorsRepo.pending`` asks for
    items with no vector at the current hash, so an item that embedded nothing
    would be handed back on every pass forever -- re-extracted, re-chunked,
    re-rejected. Keeping the first chunk (which carries the title) costs one
    vector and makes the pass converge.
    """
    parts = chunks_for(title, body, budget=budget)
    kept = [(index, text) for index, text in enumerate(parts) if has_words(text)]
    return kept or [(0, parts[0])]


def _boundary(text: str, start: int, end: int) -> int:
    """The nicest split point at or before ``end``, preferring a paragraph."""
    window = max(start + 1, end - 400)
    for marker in ("\n\n", ". ", "\n", " "):
        cut = text.rfind(marker, window, end)
        if cut > start:
            return cut + len(marker)
    return end


def capacity_error(embed: Embedder, *, chars: int = EMBED_CHARS) -> str:
    """Embed one full-size chunk. Returns "" on success, else the reason.

    This exists because the alternative failure is *silent*. ``index_vectors``
    catches an over-long input and retries with the text halved, counting it in
    ``shortened`` -- the right call during a build, since a shorter vector
    beats no vector. But on a machine where the batch option was never applied,
    every long item takes that path and the corpus quietly returns to the 34%
    coverage this whole change was made to fix, with no error anywhere.

    So the capacity is asserted up front, against a chunk of exactly the size
    the indexer will really send, and reported by ``cos doctor`` as a row with
    a remedy. A probe of a smaller string would pass on a machine the real
    build then degrades on, which is worse than not probing.
    """
    probe = "lemonade " * (chars // 9 + 1)
    try:
        vectors = embed([probe[:chars]])
    except (CosError, ValueError) as exc:
        return str(exc)[:300]
    if not vectors or not vectors[0]:
        return "the embedding model returned no vector"
    return ""


def _embed_text_batch(
    embed: Embedder, texts: list[str], model: str
) -> tuple[list[list[float]], list[str]]:
    try:
        return embed(texts), texts
    except (CosError, ValueError) as exc:
        emit("index.batch_retrying", model=model, size=len(texts), error=str(exc)[:200])

    halved = [text[: len(text) // RETRY_DIVISOR] for text in texts]
    try:
        return embed(halved), halved
    except UpstreamError as exc:
        if exc.status != 500 or "physical batch size" not in exc.body.casefold():
            raise

    # Retry from the original chunks so a short sibling keeps its full text.
    # Dropping an incomplete UTF-8 code point keeps each prefix valid.
    capped = [
        text.encode("utf-8")[:PHYSICAL_BATCH_RETRY_BYTES].decode("utf-8", errors="ignore")
        for text in texts
    ]
    return embed(capped), capped


def index_vectors(
    conn: sqlite3.Connection,
    embed: Embedder,
    model: str,
    *,
    batch_size: int = BATCH,
    limit: int = 0,
    on_progress: Callable[[int, int, int], None] | None = None,
    pictures: PictureSource | None = None,
    embed_images: ImageEmbedder | None = None,
) -> IndexOutcome:
    """Embed everything that needs it. Returns what happened.

    ``on_progress(embedded, failed, total)`` runs after every batch.

    ``pictures`` and ``embed_images`` are **injected rather than imported**,
    and both must be present for any image to be indexed. That keeps this
    module source-agnostic: it has no idea that a `files` item key encodes a
    path, and gains none -- the caller that knows about documents supplies the
    function that knows how to open one. Omitting them is the ordinary case
    for a corpus of mail and chat, where there is nothing to open.
    """
    repo = ItemVectorsRepo(conn)
    pending = repo.pending(model, limit=limit)
    if not pending:
        emit("index.vectors_current", model=model)
        return IndexOutcome()

    emit("index.vectors_started", model=model, pending=len(pending))
    embedded = failed = batches = shortened = chunks = images = 0
    last_error = ""

    # Batches are packed by *chunk* count but never split an item, because
    # `put_many` deletes every existing chunk of an item before inserting.
    # Writing an item's chunks across two calls would make the second call
    # delete what the first just wrote, leaving only the final chunk.
    for group in _batches(pending, batch_size):
        batches += 1
        plans = [(p, embeddable_chunks(p.title, p.body)) for p in group]
        texts = [text for _, parts in plans for _, text in parts]
        try:
            vectors, embedded_texts = _embed_text_batch(embed, texts, model)
        except (CosError, ValueError) as exc:
            failed += len(group)
            last_error = str(exc)[:300]
            emit("index.batch_failed", model=model, size=len(texts), error=last_error[:200])
            if on_progress is not None:
                on_progress(embedded, failed, len(pending))
            continue

        writes: list[VectorWrite] = []
        cursor = 0
        for item, parts in plans:
            shortened += any(
                chunk_text != embedded_texts[cursor + offset]
                for offset, (_, chunk_text) in enumerate(parts)
            )
            for offset, (chunk_index, chunk_text) in enumerate(parts):
                writes.append(
                    VectorWrite(
                        item_key=item.item_key,
                        content_hash=item.content_hash,
                        values=vectors[cursor + offset],
                        chunk_index=chunk_index,
                        loc=location_of(chunk_text, chunk_index),
                    )
                )
            cursor += len(parts)
            # Pictures last, and inside the same `put_many` as the item's
            # text. `put_many` deletes an item's existing rows before
            # inserting, so writing images in a second call would delete the
            # text that was just written.
            if pictures is not None and embed_images is not None:
                drawn = _picture_writes(item, pictures, embed_images)
                writes.extend(drawn)
                images += len(drawn)

        repo.put_many(writes, model=model)
        embedded += len(group)
        chunks += len(writes)
        if on_progress is not None:
            on_progress(embedded, failed, len(pending))

    outcome = IndexOutcome(
        embedded=embedded,
        failed=failed,
        batches=batches,
        shortened=shortened,
        chunks=chunks,
        images=images,
        error=last_error,
    )
    emit(
        "index.vectors_finished",
        model=model,
        embedded=embedded,
        failed=failed,
        batches=batches,
        shortened=shortened,
        chunks=chunks,
        images=images,
    )
    return outcome


def _picture_writes(
    item: Pending, pictures: PictureSource, embed_images: ImageEmbedder
) -> list[VectorWrite]:
    """Vectors for one item's pictures, or none if anything goes wrong.

    **Never raises, and never costs the item its text.** A picture is a bonus
    on top of a document that is already indexed; an unreadable container, a
    model that cannot see, or a server that times out on a 4 MB payload must
    all end with the text vectors still written. This is the same reasoning
    that makes a failed batch cost one batch rather than the pass.

    Embedded in small batches because a picture costs about seven times a text
    chunk and carries a base64 payload; a failure inside one batch forfeits
    only that batch's pictures.
    """
    try:
        found = pictures(item)
    except Exception:
        return []
    if not found:
        return []

    writes: list[VectorWrite] = []
    for start in range(0, len(found), IMAGE_BATCH):
        group = found[start : start + IMAGE_BATCH]
        try:
            vectors = embed_images([picture.data for picture in group])
        except Exception as exc:
            emit("index.images_failed", item=item.item_key, error=str(exc)[:200])
            continue
        if len(vectors) != len(group):
            emit("index.images_failed", item=item.item_key, error="vector count mismatch")
            continue
        for picture, vector in zip(group, vectors, strict=True):
            writes.append(
                VectorWrite(
                    item_key=item.item_key,
                    content_hash=item.content_hash,
                    values=vector,
                    chunk_index=IMAGE_CHUNK_BASE + picture.ordinal,
                    loc=picture.loc,
                    modality="image",
                )
            )
    return writes


def _batches(pending: list[Pending], budget: int) -> Iterator[list[Pending]]:
    """Group items so each batch holds roughly ``budget`` chunks.

    By chunk rather than by item because the request size that matters to the
    embedding server is the number of texts. One 14-chunk mail is as much work
    as fourteen Teams messages, and batching by item would send wildly uneven
    requests. An item whose chunk count alone exceeds the budget still goes in
    a batch of its own rather than being split.
    """
    group: list[Pending] = []
    size = 0
    for item in pending:
        count = len(embeddable_chunks(item.title, item.body))
        if group and size + count > budget:
            yield group
            group, size = [], 0
        group.append(item)
        size += count
    if group:
        yield group
