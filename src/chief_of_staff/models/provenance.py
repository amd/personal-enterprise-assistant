# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where a completion's provenance goes.

``ModelRouter`` reports what it did through one callback and has no opinion
about where that goes -- which is right, and also means every caller that
builds a router has to decide again. There were two such callers and they had
already diverged: the scheduler recorded the route trace, and ``cos sync``
recorded nothing at all, so a CLI sync left no evidence that any model had run.

One factory, so the two agree by construction and a third caller inherits both
writes rather than remembering one of them.

Two facts, two tables, on purpose:

* ``model_routes`` is *last used per tag* -- one row per tag, upserted, bounded
  at the size of the tag vocabulary forever.
* ``token_usage`` is a ledger -- one row per unit of work, which is what makes
  "what did today cost" and "which task type is expensive" answerable at all.

Placement is read from the tag's configured provider rather than parsed out of
``route_to``. A namespaced cloud target looks like ``amdoai.gpt-6-sol``, but
the chat path reports the model that ran -- ``gpt-6-sol-2026-09-22`` -- with no
namespace to key off, and a local model is a bare name either way. So the
string cannot be classified reliably. A call that fell through to the policy
default is therefore filed under the placement it was *supposed* to have, and
``default_used`` on the same row is what keeps that visible rather than silent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from ..config import ModelSettings, Provider, Tag
from ..events import emit
from .router import Completion


def placement_of(settings: ModelSettings, tag: Tag) -> str:
    """``"local"`` or ``"cloud"`` for a tag, from config."""
    spec = settings.assignments.get(tag)
    if spec is None:
        return "cloud"
    return "local" if spec.provider is Provider.LEMONADE else "cloud"


def onprem_of(conn: sqlite3.Connection, settings: ModelSettings, tag: Tag) -> bool:
    """Whether a tag's gateway route is declared on-prem rather than cloud."""
    from .configured_gateways import is_onprem

    spec = settings.assignments.get(tag)
    if spec is None or spec.provider is Provider.LEMONADE:
        return False
    return is_onprem(conn, spec.provider_name or settings.cloud_provider_name)


def completion_recorder(
    conn: sqlite3.Connection,
    settings: ModelSettings,
    *,
    run_id: str = "",
) -> Callable[[Completion], None]:
    """A router callback that writes both the route trace and the token ledger.

    ``run_id`` is bound here rather than discovered later because the router is
    built before ``collect`` starts and a completion carries no run of its own.
    Empty is legal and means "not part of a run" -- ``cos models ping`` spends
    real tokens and should still appear in the day's total.

    The caller is expected to be inside its run's transaction, which means a
    run that rolls back takes its ledger rows with it. That is a worse trade
    than it is for ``model_routes`` -- the tokens were spent at the gateway
    whether or not we kept the run -- but the alternative is a second
    connection contending for the write lock that the open transaction already
    holds, which costs every model call a five-second busy timeout. The
    Lemonade usage log is the cross-check that still sees that spend; see
    ``models/usage_log.py``.
    """
    from ..storage.model_routes_repo import ModelRoutesRepo
    from ..storage.stage_log import note_completion
    from ..storage.token_usage_repo import TokenUsageRepo

    routes = ModelRoutesRepo(conn)
    usage = TokenUsageRepo(conn)

    def record(completion: Completion) -> None:
        routes.record(
            completion.tag.value,
            completion.route_to,
            matched_rule=completion.matched_rule,
            default_used=completion.default_used,
        )
        # Attribute this call to whichever pipeline stage is open, if any. A
        # no-op outside one -- `cos models ping` belongs to no stage. Done here
        # rather than at the call sites because this callback is already the
        # one place every routed completion passes through, so `extract_tasks`
        # and friends never have to carry a counter.
        note_completion(completion, placement_of(settings, completion.tag))
        usage.record(
            completion.tag.value,
            placement_of(settings, completion.tag),
            run_id=run_id,
            route_to=completion.route_to,
            input_tokens=completion.input_tokens,
            cached_input_tokens=completion.cached_input_tokens,
            output_tokens=completion.output_tokens,
            default_used=completion.default_used,
            onprem=onprem_of(conn, settings, completion.tag),
        )
        if completion.input_tokens == 0 and completion.output_tokens == 0:
            # Not an error: Lemonade's own log shows `tokens_reported: false`
            # on real requests. But a zero row in the ledger is otherwise
            # indistinguishable from a free call, and the two should not look
            # alike in a cost view that was built to be trusted.
            emit("usage.unreported", tag=completion.tag.value, route_to=completion.route_to)

    return record
