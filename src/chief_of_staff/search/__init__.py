# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Retrieval over stored items.

One import site for every way of finding something, so the agent's tool and the
eval harness exercise the same code. Before this package there was exactly one
retrieval implementation and it lived inside a LangChain tool closure, which is
why nobody could say whether it was any good.

``build`` is the only entry point callers should need. The vector backends need
an embedder and the keyword ones do not, so asking for ``vector`` without one
is a configuration error rather than a silent downgrade to keyword search --
"semantic search is on" quietly meaning BM25 is the sort of plausible-looking
failure this codebase keeps writing constraints about.
"""

from __future__ import annotations

from ..config import Settings
from ..errors import ConfigError
from .anchored import AnchoredBackend, strong_count
from .base import MAX_LIMIT, Backend, Hit, clamp, normalise, reciprocal_rank_fusion
from .dates import DateRange
from .keyword import Fts5Backend, LikeBackend, match_expression, row_to_hit
from .vector import Embedder, HybridBackend, VectorBackend, cosine

# `like` first because it is the baseline the others have to beat, and naming
# it in the same list is what keeps it honest -- it is a real option, not a
# deprecated one hidden behind a flag.
NAMES = ("like", "fts5", "vector", "hybrid", "anchored")

#: What the agent's `search_items` gets when nobody says otherwise.
#:
#: `hybrid`, on 120 questions generated from the live store across two
#: independent samples (`scripts/build_seed_set.py`, k=5):
#:
#:     backend   sample A            sample B
#:               hit   MRR   cov     hit   MRR   cov
#:     fts5      0.93  0.84  0.79    0.93  0.81  0.73
#:     vector    0.92  0.81  0.77    0.93  0.82  0.74
#:     hybrid    0.97  0.88  0.82    0.97  0.87  0.77
#:     like      0.00  0.00  0.00    0.00  0.00  0.00
#:
#: This value moved twice, and the reason is worth keeping, because the first
#: move was made on a broken measurement.
#:
#: It was `fts5` for most of this project's life on the strength of a *tie* on
#: a 32-item synthetic fixture -- `cos eval` reported the first of three equal
#: values as "best". Meanwhile the vector index was rebuilt on every sync and
#: queried by nothing but the eval.
#:
#: It was then measured against a real seed set and `fts5` appeared to win
#: clearly, 0.95 coverage to hybrid's 0.90. That result was an artefact of how
#: the set was labelled: each query named exactly one correct item, while the
#: store holds ~15 near-identical invites for a recurring meeting. A backend
#: returning a *sibling* of the labelled item -- an equally correct answer to
#: "how do I join the Lemonade standup" -- was scored wrong, and `hybrid` was
#: penalised hardest because it surfaced those siblings most. Sampling one item
#: per `cluster_key` and accepting any item in the cluster as correct reversed
#: the ranking.
#:
#: Note `coverage` fell for every backend when the labels were fixed, and that
#: is arithmetic rather than regression: coverage is `found / expected`, so a
#: query with 15 valid answers caps at k/15. Hit rate is the metric that means
#: the same thing under both labellings, which is why `cos eval` now ranks by
#: it.
#:
#: One caveat that survives: the questions were written by a model *from* each
#: item, so they carry its distinctive proper nouns -- model names, repository
#: names, build flags. Real users do search that way, but it is BM25's best
#: case, so if anything this set still flatters `fts5`. Hand-written conceptual
#: questions are the next thing worth building.
#:
#: Chunking (migration 010) is what makes the `vector` half worth fusing: it
#: covered 34% of the corpus before and covers all of it now.
DEFAULT = "hybrid"

#: Where `build` falls back when `DEFAULT` needs an embedder and Lemonade is
#: unreachable. Keyword-only retrieval is a real degradation and an honest one;
#: a chat agent that cannot construct its tools at all is not.
FALLBACK = "fts5"


def build(
    name: str = DEFAULT,
    *,
    embed: Embedder | None = None,
    model: str = "",
) -> Backend:
    """A backend by name. ``vector`` and ``hybrid`` require an embedder."""
    if name == "like":
        return LikeBackend()
    if name == "fts5":
        return Fts5Backend()

    if name in ("vector", "hybrid", "anchored"):
        if embed is None or not model:
            raise ConfigError(
                f"Backend {name!r} needs an embedding model. Is Lemonade running, "
                f"and has `cos index build` been run?"
            )
        vector = VectorBackend(embed, model)
        if name == "vector":
            return vector
        if name == "anchored":
            return AnchoredBackend(Fts5Backend(), vector)
        return HybridBackend(Fts5Backend(), vector)

    raise ConfigError(f"Unknown search backend {name!r}. Choose from: {', '.join(NAMES)}")


def embedder_for(
    settings: object,
    base_url: str,
    *,
    managed_default: bool = False,
) -> tuple[Embedder, str]:
    """(embed callable, model name) against a Lemonade already known to be up.

    Manual callers supply their own URL. Managed callers share discovery for
    the default host. ``build_safe`` uses keyword search when the embedder
    cannot be built.
    """
    from ..auth.secrets import SecretStore
    from ..models.router import ModelRouter

    models = getattr(settings, "models", None)
    if models is None:
        raise ConfigError("No Lemonade base URL for the embedding model.")
    settings_context: Settings | None = None
    if managed_default:
        if not isinstance(settings, Settings):
            raise ConfigError("A managed embedding endpoint needs application settings.")
        settings_context = settings
        if models.embedding_host:
            base_url = models.embedding_host
        else:
            from ..sidecar import resolve_endpoint

            endpoint = resolve_endpoint(settings)
            if endpoint is None:
                raise ConfigError("No Lemonade base URL for the embedding model.")
            base_url = endpoint.base_url
    if not base_url:
        raise ConfigError("No Lemonade base URL for the embedding model.")
    router = ModelRouter(
        base_url,
        models,
        api_key=SecretStore().get("lemonade.api_key"),
        prepare_models=True,
        settings_context=settings_context,
    )
    return router.embed, str(models.embedding_model)


def build_safe(
    settings: object,
    base_url: str,
    *,
    name: str = DEFAULT,
    managed_default: bool = False,
) -> tuple[Backend, str]:
    """``build`` that degrades to keyword search instead of raising.

    Returns the backend and the name actually used, so a caller can report the
    downgrade rather than silently serving BM25 while believing it is serving
    hybrid -- the exact confusion this package's docstring warns about. The
    agent uses this; the eval does not, because an eval that quietly measured a
    different backend than it was asked for would be worthless.
    """
    if name in ("like", "fts5"):
        return build(name), name
    try:
        embed, model = embedder_for(settings, base_url, managed_default=managed_default)
        return build(name, embed=embed, model=model), name
    except Exception:
        # Deliberately broad. Every reason the embedder cannot be built --
        # Lemonade down, no API key, a transport error inside the client -- has
        # the same correct answer here, and the one outcome that is not
        # acceptable is the chat tools failing to construct.
        return build(FALLBACK), FALLBACK


__all__ = [
    "DEFAULT",
    "FALLBACK",
    "MAX_LIMIT",
    "NAMES",
    "AnchoredBackend",
    "Backend",
    "DateRange",
    "Embedder",
    "Fts5Backend",
    "Hit",
    "HybridBackend",
    "LikeBackend",
    "VectorBackend",
    "build",
    "build_safe",
    "clamp",
    "cosine",
    "embedder_for",
    "match_expression",
    "normalise",
    "reciprocal_rank_fusion",
    "row_to_hit",
    "strong_count",
]
