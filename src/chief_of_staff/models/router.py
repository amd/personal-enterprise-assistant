# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The single place the application calls a model.

Every stage names its model directly -- ``target_for(settings, tag)``, the
registry name config already holds -- and dispatches straight to
``/chat/completions``. There used to be a layer in front of this: every call
named ``user.cos-router`` and carried its task tag as metadata, and Lemonade's
policy router matched the tag and picked the model. That layer is gone.

It earned its removal rather than being simplified away on a whim. Changing a
tag's model meant generating a policy, installing it with
``POST /api/v1/pull``, and reading it back to confirm Lemonade actually held
it -- and that install call routinely took over a minute for a large model
(154s measured for a 22GB one), well past the assignment endpoint's old 60s
timeout. The UI's "move this tag to a bigger model" silently rolled back every
time, because the install request simply hadn't finished within the window
anyone had thought to give it. Direct dispatch doesn't have an install step to
time out: naming a model and calling it either works immediately or fails with
an ordinary HTTP error on that same request, confirmed by asking Lemonade for a
model that does not exist (``404 model_not_found``, not a silent substitution).

That confirmation is what makes this safe to simplify. The router's entire
reason for existing was constraint #16 (a policy change invisible to the
dispatcher) and the fall-through it could produce -- a tag's metadata failing
to match a rule, served instead by whatever ``default_model`` happened to be,
a perfectly fluent answer from a model nobody chose. Direct dispatch cannot
fall through: there is no second model to fall through *to*. A wrong or
unavailable name is a loud failure on the spot, which is strictly better than
the thing being guarded against.

Two things here still exist because the failure they prevent is *silent*:

**``Tag`` stays a ``StrEnum``.** It is written to ``token_usage`` and
``model_routes`` and compared against stored strings throughout, so a tag that
silently became something else there would be a silent miss, independent of
how a completion is dispatched.

**Empty content is an error, not an answer.** Qwen3 spends the completion
budget on thinking; too small a budget returns ``""`` with
``finish_reason: "stop"``, which is indistinguishable from success unless
something looks. ``complete()`` looks.
"""

from __future__ import annotations

import base64
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx

from ..config import ModelSettings, Provider, Settings, Tag
from ..diagnostics import detail, failure
from ..errors import ConfigError, UpstreamError
from ..events import emit
from ..net.tls import ssl_context
from ..storage.stage_log import measure_inference
from .catalogue import CatalogueEntry, read_managed_catalogue, target_of
from .lemonade import LemonadeEndpoint, endpoint_resolver

SERVICE = "lemonade"

# The placeholder an image occupies in a multimodal embedding request. It must
# match what the server was started with: llama-server randomises its marker
# per process unless `LLAMA_MEDIA_MARKER` pins it, precisely so that untrusted
# text cannot forge an image slot. `<__media__>` is llama.cpp's documented
# default (`mtmd_default_marker()`), which is what to pin it to.
MEDIA_MARKER = "<__media__>"
TIMEOUT_S = 300.0

# What `route_to` is set to on every completion. Not read from a trace --
# there is no trace -- it is simply the name this call dispatched to, which is
# also the name a direct call fails loudly on if it is wrong. Kept as a named
# constant rather than inlined at each of the two call sites that build a
# `Completion`, so both agree on what "dispatched successfully" is called.
DIRECT = "direct"


@dataclass(frozen=True, slots=True)
class Completion:
    """One model response, naming what served it.

    ``matched_rule``/``default_used`` are carried for compatibility with
    ``model_routes``, ``token_usage`` and the UI panels built on them -- all
    of which still make sense to keep, they just can no longer report
    anything other than good news. ``matched_rule`` is always ``DIRECT`` and
    ``default_used`` is always ``False``, because a call that could not be
    dispatched as asked raises before a ``Completion`` exists to report
    otherwise (see this module's docstring). ``routed_correctly`` is kept for
    the same reason and is therefore always ``True``.
    """

    text: str
    tag: Tag
    route_to: str = ""
    matched_rule: str = ""
    default_used: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    # Input tokens the upstream served from its prompt cache, when it says so.
    # Kept beside ``input_tokens`` rather than subtracted from it, because zero
    # means "not reported" at least as often as it means "nothing was cached":
    # ``prompt_tokens_details`` is an OpenAI-wire extension and neither
    # Lemonade's local backends nor every gateway deployment echoes it. It is
    # worth carrying because it is not a rounding error -- Lemonade's own usage
    # log recorded 153,996 of 260,046 input tokens as cache reads across one
    # seven-round chat turn on this machine.
    cached_input_tokens: int = 0
    finish_reason: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def routed_correctly(self) -> bool:
        """Always true. See the class docstring."""
        return bool(self.matched_rule) and not self.default_used


class ModelRouter:
    """Calls a tag's assigned model directly through Lemonade.

    Named ``ModelRouter`` still, though it no longer routes: every caller
    throughout this codebase and its tests constructs this class by that
    name, and the dispatch mechanism changing is not a reason to also rename
    the thing that has not -- one object, built once per call site, that
    knows how to turn a tag into a completion.
    """

    def __init__(
        self,
        base_url: str,
        settings: ModelSettings,
        *,
        api_key: str | None = None,
        timeout: float = TIMEOUT_S,
        on_complete: Callable[[Completion], None] | None = None,
        prepare_models: bool = False,
        settings_context: Settings | None = None,
    ) -> None:
        if not base_url:
            raise ConfigError("No Lemonade base URL. Is the sidecar running?")
        self._base_url = base_url.rstrip("/")
        self._settings = settings
        self._api_key = api_key
        self._timeout = timeout
        # A callable, not a repo: the router reports what it did and has no
        # opinion about where that goes. Passing storage in here would make
        # every caller that just wants a completion carry a database.
        self._on_complete = on_complete
        self._prepare_models = prepare_models
        # Only managed callers pass the top-level settings. They resolve a
        # fresh process-wide default at each logical operation; static callers
        # retain the URL they deliberately constructed the router with.
        self._settings_context = settings_context

    # -- calling ----------------------------------------------------------

    def complete(
        self,
        tag: Tag,
        prompt: str,
        *,
        system: str = "",
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> Completion:
        """One completion, dispatched directly to the tag's assigned model."""
        from .profile_routing import ensure_ready

        configured = self._settings.assignments[tag]
        endpoint = self._default_endpoint() if not configured.host else None
        default_base = endpoint.base_url if endpoint is not None else self._base_url
        reader: Callable[[str], tuple[str, dict[str, CatalogueEntry]]] | None = None
        if endpoint is not None and self._settings_context is not None:
            settings_context = self._settings_context

            def read_catalogue(_: str) -> tuple[str, dict[str, CatalogueEntry]]:
                nonlocal endpoint

                assert endpoint is not None
                endpoint, entries = read_managed_catalogue(
                    settings_context, endpoint, self._api_key,
                )
                return endpoint.base_url, {entry.name: entry for entry in entries}

            reader = read_catalogue
        spec = ensure_ready(
            self._settings, tag, default_base, api_key=self._api_key, read_catalogue=reader,
        )
        # One read of the assignment table, not two. A reassignment landing
        # between reading the spec and deriving the target would send the new
        # model with the old `budget_param` and `tool_params` -- a 426, or the
        # tool-shape 400 issue #69 is about. The window was always narrow;
        # `reassign` now asks the deployment a question on the way through,
        # which makes it wider.
        target = target_of(self._settings, spec)
        if spec.host:
            endpoint = None
        elif endpoint is not None:
            default_base = endpoint.base_url
        base = (spec.host or default_base).rstrip("/")
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        # `spec.tool_params` is deliberately NOT splatted here. It used to be,
        # unconditionally, which made #17's claim that those fields apply only
        # to tool-bearing calls true by luck rather than by construction --
        # every tag but `chat` simply happened to carry an empty dict. This
        # body never sends tools (the token does not appear anywhere in this
        # module), so the fields have nothing to qualify; splatting them would
        # put `reasoning_effort: "none"` on `rank` and `summarize` the moment
        # any tag ever carried one, silently disabling the reasoning they are
        # on a reasoning model for. `models/chat_model.py` is the only place
        # they belong.
        body: dict[str, Any] = {
            "model": target,
            "messages": messages,
            "temperature": temperature,
        }
        if tag is Tag.DICTATE:
            from .dictation import cleanup_parameters

            body["temperature"] = 0.0
            body.update(cleanup_parameters(
                spec.model, local=spec.provider is Provider.LEMONADE
            ))
        # Newer gateway deployments reject max_tokens with HTTP 426 and want
        # max_completion_tokens; which one is per-model, so it is carried.
        body[spec.budget_param] = max_tokens or spec.max_tokens

        # A bad or unavailable `target` fails right here, inside `_post`, as an
        # ordinary HTTP error -- confirmed empirically: an unknown model name
        # gets `404 model_not_found` naming the problem, never a response from
        # something else. There is nothing to check the dispatch against after
        # this point, which is the whole simplification direct calling buys.
        if self._prepare_models:
            from ..config import get_settings
            from .activities import activities_for, job_requirement

            activities_for(base, api_key=self._api_key).wait(
                job_requirement(
                    target, spec, self._settings.assignments[Tag.CHAT], tag,
                    get_settings().lemonade.chat_context_size,
                ),
                timeout=self._timeout,
                on_transport_failure=(
                    (lambda _: self._handle_endpoint_failure(endpoint))
                    if endpoint is not None else None
                ),
            )

        def request() -> Completion:
            payload = self._post(
                "/api/v1/chat/completions", body, base_url=base, endpoint=endpoint,
            )
            return _parse(payload, tag, target)

        completion = measure_inference(request)
        self._report(completion)

        if tag is Tag.DICTATE and completion.finish_reason == "length":
            raise UpstreamError(
                SERVICE, 0, "Transcript cleanup was truncated; no text was inserted."
            )

        if not completion.text.strip():
            raise UpstreamError(
                SERVICE,
                0,
                f"{tag.value} returned empty content with finish_reason="
                f"{completion.finish_reason!r}. A reasoning model can spend the "
                f"whole budget on thinking; try a larger max_tokens.",
            )

        emit(
            "router.completed",
            tag=tag.value,
            route_to=completion.route_to,
            output_tokens=completion.output_tokens,
        )
        return completion

    def complete_json(
        self,
        tag: Tag,
        prompt: str,
        *,
        system: str = "",
        max_tokens: int | None = None,
    ) -> Any:
        """A completion parsed as JSON, tolerating how models actually reply.

        Not ``response_format``: local GGUF models served through Lemonade do
        not reliably honour it, and a hard failure there would take out the
        extraction stage for every item. Recovering the JSON from prose is
        cheaper and more robust than insisting the model behave.
        """
        completion = self.complete(tag, prompt, system=system, max_tokens=max_tokens)
        return extract_json(completion.text)

    # -- embeddings -------------------------------------------------------

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Vectors for a batch of texts, from the configured embedding model.

        Two things make this unlike every other call on this class, and both
        are deliberate:

        * **It reports no ``Completion``.** There is no tag behind an
          embedding call -- ``embedding_model`` is not in ``assignments`` for
          the same reason it is not a ``Tag`` at all, see ``config.py`` -- so
          there is nothing to write to ``model_routes`` or ``token_usage``
          attributed by tag.
        * **It batches.** ``input`` takes an array, and the indexer embeds in
          batches, so a per-text call would pay the request overhead hundreds
          of times over.

        Order is asserted rather than assumed: the response carries an
        ``index`` per row, and pairing vectors to inputs by position without
        checking it would mis-assign every embedding if a backend ever replied
        out of order.
        """
        return self._embed([t for t in texts])

    def embed_images(self, images: Sequence[bytes]) -> list[list[float]]:
        """Vectors for a batch of pictures, in the same space as ``embed``.

        The same model and the same endpoint. EmbeddingGemma 2's projector
        maps an image into the text embedding space, so a picture and a
        sentence about it are comparable -- which is the whole point, and why
        this is a sibling of ``embed`` rather than a separate index.

        **The media marker has to be pinned on the server.** llama-server
        generates a random per-process marker unless ``LLAMA_MEDIA_MARKER`` is
        set in its environment, so that untrusted text cannot forge an image
        slot. Unpinned, this fails -- and the way it fails is the dangerous
        part: with some versions the request returns **HTTP 200 and a
        correctly-shaped vector** which is the embedding of the marker
        *string*, identical for every picture. A caller that checks the status
        code and the dimension sees success while the feature is entirely
        broken (`AGENTS.md` #32). Anything verifying this must assert that two
        different images give two different vectors.
        """
        if not images:
            return []
        return self._embed(
            [
                {
                    "prompt_string": MEDIA_MARKER,
                    "multimodal_data": [base64.b64encode(blob).decode("ascii")],
                }
                for blob in images
            ]
        )

    def _embed(self, batch: Sequence[str | dict[str, object]]) -> list[list[float]]:
        """Post a prepared batch and return the vectors in the order sent.

        Shared by ``embed`` and ``embed_images`` because everything after the
        request shape is identical -- the ordering assertion and the dimension
        check are exactly as load-bearing for pictures as for text.
        """
        if not batch:
            return []

        host = self._settings.embedding_host
        endpoint = self._default_endpoint() if not host else None
        base = (host or (endpoint.base_url if endpoint else self._base_url)).rstrip("/")
        if self._prepare_models:
            from .activities import ModelRequirement, activities_for

            activities_for(base, api_key=self._api_key).wait(
                ModelRequirement(self._settings.embedding_model, "embedding"),
                timeout=self._timeout,
                on_transport_failure=(
                    (lambda _: self._handle_endpoint_failure(endpoint))
                    if endpoint is not None else None
                ),
            )
        payload = self._post(
            "/api/v1/embeddings",
            {
                "model": self._settings.embedding_model,
                "input": list(batch),
                "encoding_format": "float",
            },
            base_url=base,
            endpoint=endpoint,
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise UpstreamError(
                SERVICE,
                0,
                f"embeddings: sent {len(batch)} inputs, got {len(rows or [])} vectors",
            )

        ordered: list[list[float]] = [[] for _ in batch]
        for position, row in enumerate(rows):
            index = row.get("index", position) if isinstance(row, dict) else position
            vector = row.get("embedding") if isinstance(row, dict) else None
            if not isinstance(vector, list) or not isinstance(index, int):
                raise UpstreamError(SERVICE, 0, "embeddings: malformed row in response")
            if not 0 <= index < len(batch):
                raise UpstreamError(SERVICE, 0, f"embeddings: index {index} out of range")
            ordered[index] = [float(x) for x in vector]

        expected = self._settings.embedding_dim
        got = {len(v) for v in ordered}
        if expected and got != {expected}:
            # A dimension that is not what the store was built for would rank
            # today's query against a differently-shaped space, so this fails
            # rather than reshaping.
            raise UpstreamError(
                SERVICE,
                0,
                f"embeddings: model {self._settings.embedding_model!r} returned "
                f"{sorted(got)} dimensions, expected {expected}",
            )
        return ordered

    # -- provenance -------------------------------------------------------

    def _report(self, completion: Completion) -> None:
        """Hand the route trace to whoever asked for it, and never fail over it.

        Recording which model served a tag is bookkeeping. If the sink cannot
        write -- a locked database, a closed connection -- the right outcome is
        a missing row, not a briefing stage that dies holding a perfectly good
        completion. The failure is emitted rather than swallowed silently.
        """
        if self._on_complete is None:
            return
        try:
            self._on_complete(completion)
        except Exception as exc:
            emit("router.trace_unrecorded", tag=completion.tag.value, error=str(exc)[:200])

    # -- transport --------------------------------------------------------

    def _default_endpoint(self) -> LemonadeEndpoint | None:
        """Capture the current default endpoint for one logical model operation."""
        if self._settings_context is None:
            return None
        from ..sidecar import resolve_endpoint

        endpoint = resolve_endpoint(self._settings_context)
        if endpoint is None:
            raise UpstreamError(
                SERVICE, 0, "No reachable Lemonade. The briefing still works; model work does not."
            )
        return endpoint

    def _handle_endpoint_failure(self, endpoint: LemonadeEndpoint) -> None:
        """Invalidate one captured endpoint without replaying the failed request."""
        endpoint_resolver.invalidate(endpoint)

    def _post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        base_url: str | None = None,
        endpoint: LemonadeEndpoint | None = None,
    ) -> dict[str, Any]:
        base = base_url or self._base_url
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request_id = uuid4().hex
        started = time.monotonic()
        detail(
            "model.request_start", request_id=request_id, endpoint=path,
            model=body.get("model"),
        )
        try:
            response = httpx.post(
                f"{base}{path}",
                json=body,
                headers=headers,
                verify=ssl_context(),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            if endpoint is not None and isinstance(exc, httpx.TransportError):
                self._handle_endpoint_failure(endpoint)
            failure("model.transport_failed", exc, request_id=request_id)
            from .activities import existing_activities

            manager = existing_activities(base)
            if manager and body.get("model"):
                manager.failed(str(body["model"]), str(exc), disconnected=True)
            raise UpstreamError(SERVICE, 0, f"Lemonade unreachable at {base}: {exc}") from exc

        detail(
            "model.response", request_id=request_id, status=response.status_code,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        if response.status_code >= 400:
            from .activities import existing_activities

            manager = existing_activities(base)
            if manager and body.get("model"):
                # Input-size errors also arrive as 500s. Only health evidence
                # may invalidate readiness; the caller can retry shorter input.
                manager.reconcile([])
            raise UpstreamError(SERVICE, response.status_code, response.text[:400])
        try:
            return dict(response.json())
        except ValueError as exc:
            failure("model.invalid_response", exc, request_id=request_id)
            raise UpstreamError(SERVICE, 0, "Lemonade returned a non-JSON body") from exc


# -- parsing --------------------------------------------------------------

# Qwen3 emits its reasoning pass in <think> tags when /no_think is omitted.
# Stripping it is not cosmetic: the JSON we want is after it.
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _parse(payload: dict[str, Any], tag: Tag, target: str) -> Completion:
    choices = payload.get("choices") or [{}]
    first = choices[0] if choices else {}
    message = first.get("message") or {}
    usage = payload.get("usage") or {}
    # Optional and nested, so every level is defended: a backend that omits it
    # must yield 0 rather than raise inside a successful completion.
    prompt_details = usage.get("prompt_tokens_details")
    cached = 0
    if isinstance(prompt_details, dict):
        cached = int(prompt_details.get("cached_tokens") or 0)

    return Completion(
        text=str(message.get("content") or ""),
        tag=tag,
        # `target` -- what we asked for -- not `payload.get("model")`, which is
        # the deployment's own version string (e.g. "gpt-6-sol-2026-09-22" for
        # a request naming "amdoai.gpt-6-sol"). Token accounting and the model
        # panel group by the registry name, so this is the one that keeps
        # matching the convention `target_for` already set. A response reaching
        # this line in the first place already proves `target` is what served
        # it -- a wrong or unavailable name is the HTTP error `_post` raises,
        # never a successful reply naming something else.
        route_to=target,
        matched_rule=DIRECT,
        default_used=False,
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
        cached_input_tokens=cached,
        finish_reason=str(first.get("finish_reason") or ""),
        raw=payload,
    )


def extract_json(text: str) -> Any:
    """Recover a JSON value from a model's reply.

    Models wrap JSON in prose, in ``` fences, and -- for reasoning models -- in
    a <think> block. Each of those is stripped in turn before falling back to
    locating the outermost bracketed span, because "almost JSON" is the common
    case and re-prompting for it is slow and not obviously more reliable.
    """
    cleaned = _THINK.sub("", text or "").strip()

    if fenced := _FENCE.search(cleaned):
        cleaned = fenced.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Outermost object or array. Tried in the order the span starts, so a reply
    # of "Here is the list: [...]" finds the array rather than a stray brace.
    candidates = [
        (cleaned.find(open_char), open_char, close_char)
        for open_char, close_char in (("{", "}"), ("[", "]"))
        if cleaned.find(open_char) != -1
    ]
    for start, _open, close_char in sorted(candidates):
        end = cleaned.rfind(close_char)
        if end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                continue

    raise ValueError(f"No JSON found in model reply: {cleaned[:200]!r}")
