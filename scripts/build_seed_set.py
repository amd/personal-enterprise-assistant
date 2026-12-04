# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Build a retrieval seed set from the real item store.

Why this exists: the committed fixture is 10 queries over 32 synthetic items,
and on it `fts5`, `vector` and `hybrid` all score 0.90 and tie. A tie on a
hand-built fixture is not evidence about which backend to ship -- `cos eval`
picks the first of equal values, which is how `fts5` came to be the default for
months while the vector index was rebuilt on every sync and never queried.

**The output is deliberately not committed.** It is written to the data
directory, beside `cos.db`. A seed set derived from a real mailbox carries
colleague names, project names and mail subjects, and this repository is not
private on the enterprise instance -- every authenticated user can read it.
`corpus.load` already supports a queries-only file scored against the live
database (see its docstring), so nothing real has to enter the repo for the
eval to run. Only this generator does.

Method, and its one known weakness:

Each query is generated *from* one item by a model, and that item is recorded
as the expected answer. The weakness is incomplete relevance judgment, which is
the standard problem with any automatically-labelled IR set: a 1,161-item store
of real mail contains near-duplicates and follow-ups, so a backend can return a
genuinely good answer that is not the labelled one and be scored wrong. The
numbers are therefore a *floor*, and are meaningful for comparing backends
against each other -- every backend is penalised by the same mislabels -- and
not as an absolute measure of quality. `--judge` re-checks the misses with a
model to estimate how much of the gap is mislabelling rather than failure.

Usage:
    python scripts/build_seed_set.py --count 60
    python scripts/build_seed_set.py --judge          # re-score misses
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chief_of_staff.config import Tag, get_settings
from chief_of_staff.storage.db import connect

OUT_NAME = "eval-seeds.json"

# Below this there is nothing to ask about: "ok sounds good" cannot generate a
# question whose answer is uniquely that message.
MIN_BODY = 220

# Both prompts run on Tag.CHAT, and the two tags it is not are worth recording.
# SUMMARIZE is `instinct-coder.glm-5.2` here, and it answers any prompt of this
# size with `HTTP 500 [json.exception.type_error.302] type must be string, but
# is null` -- reproducibly, on every item, while a one-line prompt to the same
# tag succeeds. CLASSIFY is local Qwen3, which spends the whole completion
# budget thinking and returns empty content with finish_reason "length" (hard
# constraint #7). CHAT is `amdoai.gpt-6-sol` and handles both.
GENERATE = """\
You are building a retrieval test set. Below is one item from a work inbox.

Write ONE question the owner of this inbox might realistically ask, whose
answer is this specific item.

Rules:
- Do not reuse more than two consecutive words from the item. Paraphrase.
- Be specific enough that this item answers it and a generic item does not.
- Ask it the way a person types into a chat box -- short, no preamble.
- Output only the question. No quotes, no explanation.

ITEM
source: {source}
title: {title}
body: {body}
"""

JUDGE = """\
Does the item below answer the question? Reply with exactly one word: YES or NO.

QUESTION: {query}

ITEM
title: {title}
body: {body}
"""


def router(settings: Any) -> Any:
    from chief_of_staff.api.paths import bundle_root
    from chief_of_staff.auth.secrets import SecretStore
    from chief_of_staff.models.lemonade import Bundle, LemonadeSupervisor
    from chief_of_staff.models.router import ModelRouter

    supervisor = LemonadeSupervisor(
        Bundle(bundle_root()),
        api_key=SecretStore().ensure_random("lemonade.api_key"),
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
    )
    existing = supervisor.find_existing()
    if existing is None or not existing.base_url:
        raise SystemExit("Lemonade is not running.")
    return ModelRouter(
        existing.base_url, settings.models, api_key=SecretStore().get("lemonade.api_key")
    ), existing.base_url


def sample(conn: Any, count: int, seed: int) -> list[Any]:
    """Stratified across sources, and across length within each source.

    Proportional sampling would make this 54% GitHub and 2% Jira, which would
    measure GitHub retrieval and call it retrieval. Length matters as much:
    long items are the ones chunking changed, so a set drawn only from short
    ones cannot see the thing it was built to measure.
    """
    # Repeatability, not secrecy: the same --seed must select the same items
    # so two runs of the eval are comparable.
    rng = random.Random(seed)  # noqa: S311
    rows = conn.execute(
        "SELECT item_key, cluster_key, source, title, body, LENGTH(body) AS n FROM items "
        "WHERE LENGTH(body) >= ? ORDER BY item_key",
        (MIN_BODY,),
    ).fetchall()

    # One item per cluster. A recurring meeting is ~15 near-identical invites
    # and the first version of this sampled them independently, which produced
    # two queries with byte-identical text ("How do I join the Lemonade standup
    # on Teams?") from two different items. Every backend was then guaranteed
    # to "miss" at least one of them however well it worked, because only one
    # item per query could be labelled correct. `cluster_key` is the store's
    # own notion of "the same thing", so it is the right axis to thin on.
    seen_clusters: set[str] = set()
    unique: list[Any] = []
    for row in rows:
        key = str(row["cluster_key"] or row["item_key"])
        if key in seen_clusters:
            continue
        seen_clusters.add(key)
        unique.append(row)

    by_source: dict[str, list[Any]] = {}
    for row in unique:
        by_source.setdefault(str(row["source"]), []).append(row)

    picked: list[Any] = []
    sources = sorted(by_source)
    per = max(1, count // max(1, len(sources)))
    for source in sources:
        pool = sorted(by_source[source], key=lambda r: int(r["n"]))
        if not pool:
            continue
        # Half from the long tail, half from the rest, so the set spans the
        # chunking boundary instead of landing on one side of it.
        cut = len(pool) // 2
        short, long_ = pool[:cut], pool[cut:]
        take = min(per, len(pool))
        half = take // 2
        picked += rng.sample(short, min(half, len(short)))
        picked += rng.sample(long_, min(take - half, len(long_)))

    rng.shuffle(picked)
    return picked[:count]


def build(count: int, seed: int) -> Path:
    settings = get_settings()
    conn = connect(settings.db_path)
    model, _ = router(settings)

    items = sample(conn, count, seed)
    print(f"sampled {len(items)} items; generating questions...")

    queries: list[dict[str, Any]] = []
    for n, row in enumerate(items, 1):
        prompt = GENERATE.format(
            source=row["source"],
            title=str(row["title"] or "")[:200],
            body=str(row["body"] or "")[:3000],
        )
        try:
            reply = model.complete(Tag.CHAT, prompt, max_tokens=512)
        except Exception as exc:
            print(f"  [{n}/{len(items)}] skipped: {str(exc)[:90]}")
            continue
        question = reply.text.strip().strip('"').splitlines()[0].strip()
        if len(question) < 12:
            continue
        # Every item in the cluster is a correct answer, not just the one the
        # question was written from. Clustering is precisely the store's
        # judgement that these are the same thing, so scoring a backend wrong
        # for returning a sibling would be penalising it for agreeing with the
        # deduplication the app already does. `score_one` counts a hit when
        # any expected key appears.
        siblings = [
            str(r["item_key"])
            for r in conn.execute(
                "SELECT item_key FROM items WHERE cluster_key = ? ORDER BY item_key",
                (str(row["cluster_key"] or row["item_key"]),),
            )
        ] or [str(row["item_key"])]
        queries.append(
            {
                "id": f"real-{n:03d}-{row['source']}",
                "query": question,
                "expected": siblings,
                "note": (
                    f"{row['source']}, body {int(row['n'])} chars"
                    + (f", {len(siblings)} items in cluster" if len(siblings) > 1 else "")
                ),
            }
        )
        print(f"  [{n}/{len(items)}] {row['source']}: ok")

    out = settings.data_dir / OUT_NAME
    out.write_text(
        json.dumps(
            {
                "name": "real-store-v1",
                "note": (
                    "Generated from the live item store by scripts/build_seed_set.py. "
                    "Not committed: it carries real subjects and names. Labels are "
                    "single-item and therefore incomplete -- read the numbers as a "
                    "floor and as a comparison between backends, not as absolute "
                    "quality."
                ),
                "queries": queries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"\nwrote {len(queries)} queries -> {out}")
    return out


def judge(k: int) -> None:
    """Re-check every miss: did the backend return something that also answers?

    This is what separates "the backend failed" from "the label was incomplete".
    Without it a set labelled one-item-per-query systematically understates
    every backend, and understates whichever backend is best at finding
    near-duplicates most of all.
    """
    from chief_of_staff import evals, search
    from chief_of_staff.cli import _embedder

    settings = get_settings()
    conn = connect(settings.db_path)
    seeds = evals.load(settings.data_dir / OUT_NAME)
    model, _ = router(settings)
    embed, embed_model = _embedder()

    for name in ("fts5", "vector", "hybrid"):
        backend = search.build(name, embed=embed, model=embed_model)
        report = evals.run(conn, backend, seeds.queries, k=k)
        rescued = 0
        checked = 0
        for score in report.misses:
            for key in score.top[:3]:
                row = conn.execute(
                    "SELECT title, body FROM items WHERE item_key = ?", (key,)
                ).fetchone()
                if row is None:
                    continue
                checked += 1
                prompt = JUDGE.format(
                    query=score.query,
                    title=str(row["title"] or "")[:200],
                    body=str(row["body"] or "")[:1500],
                )
                try:
                    verdict = model.complete(Tag.CHAT, prompt, max_tokens=512)
                except Exception as exc:
                    print(f"    judgment failed: {str(exc)[:80]}")
                    continue
                if "YES" in verdict.text.upper()[:40]:
                    rescued += 1
                    break
        total = len(seeds.queries)
        hits = report.hit_rate * total
        print(
            f"{name:7} labelled hit-rate {report.hit_rate:.2f}  "
            f"+{rescued} of {len(report.misses)} misses answered by something else "
            f"-> true hit-rate ~{(hits + rescued) / total:.2f}  ({checked} judgments)"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=60)
    parser.add_argument("--seed", type=int, default=7, help="RNG seed, for a repeatable sample.")
    parser.add_argument("--judge", action="store_true", help="Re-score misses instead of building.")
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()

    if args.judge:
        judge(args.k)
    else:
        build(args.count, args.seed)


if __name__ == "__main__":
    main()
