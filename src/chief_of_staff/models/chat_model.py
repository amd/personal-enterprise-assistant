# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A LangChain chat model that drives a tool loop against Lemonade directly.

``ModelRouter`` next door handles every single-shot stage: one prompt, one
answer, no tools. A conversation is the other shape -- many turns, tool calls
in the middle -- and LangGraph wants a ``BaseChatModel`` rather than a
function. So this is a second client, not a replacement, and both name the
tag's model directly rather than going through a policy layer -- see
``models/router.py``'s docstring for why that layer is gone.

**What a tool-bearing request needs is a property of the deployment, and it is
measured rather than known.** Three classes occur live (#17): some deployments
accept tools bare, some 400 unless ``reasoning_effort`` is ``"none"``, and some
refuse at every value. ``ModelSpec.tool_params`` is where that answer is
*stored*; ``models/assignments.probe_tool_support`` is where it comes from --
it asks the deployment when the tag is assigned, because nothing in the
catalogue reports it and the model's name does not imply it. Splatted here and
not globally, since rank and summarize send no tools and do want reasoning.

**``model_name`` in the response is the model that actually ran.** The request
names the target directly, e.g. ``amdoai.gpt-6-sol``; the reply says
``gpt-6-sol-2026-09-22``, the deployment's own version string. That used to be
the second, independent confirmation that routing matched the tag; there is no
longer a first one to be independent of -- a wrong name would have 404'd
before any message existed to read -- but it remains the honest answer to
"what actually served this", which the model panel and the usage ledger still
want.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_openai import ChatOpenAI

from ..config import ModelSettings, Tag, get_settings
from ..errors import ConfigError
from ..events import emit
from .catalogue import target_of

# What `route_of` reports instead of a matched rule, now that there is no rule
# to match -- just confirmation that a model answered at all. `DEFAULT_RULE`
# is the value a direct call can never produce, kept so `check_route`'s one
# comparison (`rule == DEFAULT_RULE`) stays meaningful without that caller
# having to change.
DIRECT_RULE = "direct"
DEFAULT_RULE = "default"


def build_chat_model(
    base_url: str,
    settings: ModelSettings,
    tag: Tag = Tag.CHAT,
    *,
    api_key: str | None = None,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    timeout: float = 300.0,
    prepare_models: bool = False,
) -> ChatOpenAI:
    """A chat model for ``tag``, dispatched directly and safe to bind tools to."""
    if not base_url:
        raise ConfigError("No Lemonade base URL. Is the sidecar running?")
    from .profile_routing import ensure_ready

    spec = ensure_ready(settings, tag, base_url, api_key=api_key)
    target = target_of(settings, spec)
    base_url = spec.host or base_url
    if prepare_models:
        from .activities import activities_for, job_requirement

        activities_for(base_url, api_key=api_key).wait(
            job_requirement(
                target, spec, settings.assignments[Tag.CHAT], tag,
                get_settings().lemonade.chat_context_size,
            ),
            timeout=timeout,
        )

    extra: dict[str, Any] = {
        spec.budget_param: max_tokens or spec.max_tokens,
        **spec.tool_params,
    }
    return ChatOpenAI(
        base_url=f"{base_url.rstrip('/')}/api/v1",
        api_key=api_key or "not-required",  # type: ignore[arg-type]
        model=target,
        temperature=temperature,
        timeout=timeout,
        # A completed request may have reached Lemonade before a transport
        # error reaches us. The caller can rediscover for a later turn, but it
        # must never replay this tool-bearing request implicitly.
        max_retries=0,
        extra_body=extra,
    )


def route_of(message: BaseMessage) -> tuple[str, str]:
    """``(rule, model_that_ran)`` for one reply.

    ``rule`` is ``DIRECT_RULE`` whenever a model name comes back, which is
    true of every successful reply -- a direct call that could not reach its
    target raises before this function has a message to look at. Empty only
    when ``model_name`` itself is missing, which is not evidence of a problem
    but is not nothing either, so it is reported rather than guessed at.
    """
    metadata = getattr(message, "response_metadata", None) or {}
    model = str(metadata.get("model_name", ""))
    return (DIRECT_RULE if model else "", model)


@dataclass(frozen=True, slots=True)
class TurnUsage:
    """What one chat turn cost, summed over its tool-calling rounds."""

    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0


def usage_of(messages: Sequence[BaseMessage]) -> TurnUsage:
    """The token cost of the most recent turn in a LangGraph message list.

    Two things make this less obvious than summing ``usage_metadata``.

    **The list is the whole thread, not the turn.** LangGraph's state is
    checkpointed and accumulates, so ``result["messages"]`` after one
    ``invoke`` contains every earlier turn as well. Summing all of it would
    re-charge yesterday's conversation to today, and would grow without bound.
    The turn is everything after the last ``HumanMessage``, which is the one
    the caller just sent.

    **A turn is many calls, and the later ones are the expensive ones.** One
    measured turn here took seven rounds, and the input grew 1,587 -> 10,990 ->
    37,123 -> 52,055 -> 52,256 -> 52,824 -> 53,211 as the transcript and the
    tool results compounded: 260,046 input tokens for 588 output tokens, about
    420 in per 1 out. So ``calls`` is returned alongside the totals -- the
    round count is the diagnostic, and a cost view that reported only output
    would describe 0.2% of the spend.
    """
    turn: list[BaseMessage] = []
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        turn.append(message)

    calls = 0
    total_in = total_cached = total_out = 0
    for message in turn:
        if not isinstance(message, AIMessage):
            continue
        usage = message.usage_metadata
        if not usage:
            continue
        calls += 1
        total_in += int(usage.get("input_tokens") or 0)
        total_out += int(usage.get("output_tokens") or 0)
        # Optional even when usage_metadata is present, and nested, so each
        # level is defended rather than assumed.
        details = usage.get("input_token_details") or {}
        total_cached += int(details.get("cache_read") or 0)

    return TurnUsage(
        calls=calls,
        input_tokens=total_in,
        cached_input_tokens=total_cached,
        output_tokens=total_out,
    )


def check_route(message: BaseMessage, tag: Tag, settings: ModelSettings) -> bool:
    """Record which model served this turn. Always true; see ``route_of``.

    Kept as a check -- not just an emit -- because its one caller still wants
    a boolean back for ``Reply.routed_correctly`` and the usage ledger's
    ``fell_through`` flag. Direct dispatch means neither can go false anymore
    (a mismatch is an HTTP error, raised before a reply exists to check), but
    the fields stay meaningful: they simply report the good news that is now
    structurally guaranteed rather than merely hoped for. ``settings`` is
    unused; kept so this call's one caller did not have to change too.
    """
    del settings
    rule, model = route_of(message)
    if not rule:
        return True  # nothing to check against; not evidence of a problem
    emit("router.chat_turn", tag=tag.value, matched_rule=rule, model=model)
    return True
