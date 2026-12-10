# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Bounded Gateway Responses API provider for public search.

Only the supplied query is sent: never a task, local evidence or
chat history. A successful answer requires a completed hosted *search*, rather
than merely an HTTP 200 or plausible prose. Hosted search can itself reformulate
the supplied input into multiple queries; one POST is not one underlying search.
"""

from __future__ import annotations

import html
import os
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..config import get_settings
from ..models.configured_gateways import legacy_owner, verified_accounts
from ..models.provider import KeyStore, resolve_key
from ..net.tls import ssl_context
from ..storage.db import get_connection
from ..time_utils import isoformat, utc_now

API_VERSION = "2025-04-01-preview"
DEFAULT_MODEL = "gpt-4.1"
TIMEOUT_S = 15.0
MAX_ANSWER_CHARS = 12_000
MAX_CITATIONS = 5
MAX_OUTPUT_TOKENS = 4096
ANSWER_INSTRUCTIONS = "Answer concisely in at most 300 words, with source citations."

_ERRORS = {
    "missing_credentials": "Connect a web search gateway in Settings before searching.",
    "authentication": "Gateway refused authentication. Check the configured key and user.",
    "rate_limited": "Gateway rate limit reached. Try a new search later.",
    "unsupported": "Gateway could not serve web search with the selected model and tool.",
    "timeout": "Gateway search timed out. No automatic retry was made.",
    "network": "Gateway search could not be reached. No automatic retry was made.",
    "malformed": "Gateway search returned an invalid response or received invalid options.",
    "no_search": "No completed web search was returned; this answer is not web-verified.",
    "empty": "The completed search returned no completed assistant answer.",
    "incomplete": "Gateway did not complete the response; no verified answer is shown.",
}


def _result(model: str, status: str) -> dict[str, Any]:
    return {
        "status": status,
        "error": _ERRORS.get(status, ""),
        "answer": "",
        "citations": [],
        "completed_searches": [],
        "model": model,
        "usage": {},
        "retrieved_at": isoformat(utc_now()),
        "truncated": False,
    }


def _text(value: str, limit: int) -> str:
    """Provider text is data; remove HTML tags and hidden/control characters."""
    value = re.sub(r"<[^>]*>", "", html.unescape(value))
    return "".join(
        char for char in value
        if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    ).strip()[:limit]


def _safe_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 4096 or not value:
        return None
    if any(char.isspace() or unicodedata.category(char).startswith("C") for char in value):
        return None
    if "\\" in value:
        return None
    try:
        url = urlsplit(value)
        # Accessing port also validates it; urlsplit alone accepts ':bad'.
        _ = url.port
        if (url.scheme.lower() not in {"http", "https"} or not url.hostname
                or url.username is not None or url.password is not None):
            return None
    except ValueError:
        return None
    return value


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _response_result(body: object, model: str, status: str) -> dict[str, Any]:
    """Keep measured spend even when the response cannot supply a verified answer."""
    result = _result(model, status)
    if not isinstance(body, dict):
        return result
    served_model = body.get("model")
    if isinstance(served_model, str):
        result["model"] = _text(served_model, 200)
    usage = body.get("usage")
    if isinstance(usage, dict):
        details = usage.get("input_tokens_details")
        result["usage"] = {
            "input_tokens": _count(usage.get("input_tokens")),
            "output_tokens": _count(usage.get("output_tokens")),
            "cached_input_tokens": _count(details.get("cached_tokens"))
            if isinstance(details, dict) else 0,
        }
    return result


def _parse(body: object, model: str) -> dict[str, Any]:
    if not isinstance(body, dict) or not isinstance(body.get("output"), list):
        return _response_result(body, model, "malformed")
    if body.get("status") != "completed":
        result = _response_result(body, model, "incomplete")
        details = body.get("incomplete_details")
        if isinstance(details, dict) and details.get("reason") == "max_output_tokens":
            result["error"] = (
                "Gateway reached the answer output limit; no complete answer is shown."
            )
        return result

    searches: list[dict[str, Any]] = []
    parts: list[str] = []
    citations: list[dict[str, str]] = []
    seen: set[str] = set()
    truncated = False
    for item in body["output"]:
        if not isinstance(item, dict) or item.get("status") != "completed":
            continue
        action = item.get("action")
        if (item.get("type") == "web_search_call" and isinstance(action, dict)
                and action.get("type") == "search"):
            queries = action.get("queries", [])
            # Older Responses deployments emit singular `query` instead.
            if not queries and isinstance(action.get("query"), str):
                queries = [action["query"]]
            search_call: dict[str, Any] = {
                "type": "web_search_call", "status": "completed",
                "action": {"type": "search", "queries": [
                    _text(query, 2000) for query in queries[:10] if isinstance(query, str)
                ] if isinstance(queries, list) else []},
            }
            call_id = item.get("id")
            if isinstance(call_id, str):
                search_call["id"] = _text(call_id, 200)
            searches.append(search_call)
        if item.get("type") != "message" or item.get("role") != "assistant":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "output_text":
                continue
            text = block.get("text")
            if not isinstance(text, str):
                continue
            parts.append(_text(text, MAX_ANSWER_CHARS + 1))
            annotations = block.get("annotations", [])
            if not isinstance(annotations, list):
                continue
            for annotation in annotations:
                if not isinstance(annotation, dict) or annotation.get("type") != "url_citation":
                    continue
                url = _safe_url(annotation.get("url"))
                title = annotation.get("title")
                if url is None or url in seen or not isinstance(title, str):
                    continue
                seen.add(url)
                if len(citations) == MAX_CITATIONS:
                    truncated = True
                    continue
                citations.append({"title": _text(title, 300) or url, "url": url})

    if not searches:
        return _response_result(body, model, "no_search")
    answer = "\n\n".join(part for part in parts if part)
    if not answer:
        return _response_result(body, model, "empty")
    result = _response_result(body, model, "ok")
    result.update(
        answer=answer[:MAX_ANSWER_CHARS], citations=citations,
        completed_searches=searches[:10],
        truncated=truncated or len(answer) > MAX_ANSWER_CHARS or len(searches) > 10,
    )
    return result


def _target(store: KeyStore | None) -> tuple[str, str]:
    settings = get_settings()
    base = settings.models.cloud_base_url
    if not base:
        return "", ""
    # The Responses API uses this exact lower-case path on the original
    # service. Only the pinned legacy registration supports this integration.
    from ..config import validate_cloud_base_url

    validate_cloud_base_url(base)
    endpoint = "https://" + urlsplit(base).netloc + "/openai/responses"
    if store is not None:
        return endpoint, resolve_key("amdoai", store).key
    if settings.db_path.is_file():
        db = get_connection(settings.db_path)
        accounts = verified_accounts(db)
        if accounts:
            owner = legacy_owner(db, accounts)
            for _, account in accounts:
                if account.id == owner:
                    return endpoint, account.store().get("gateway.key") or ""
    # Environment-only legacy installs predate the account registry.
    return endpoint, os.environ.get("LEMONADE_AMDOAI_API_KEY", "")


def search(
    query: str,
    *,
    model: str = DEFAULT_MODEL,
    store: KeyStore | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Execute one query, validating any chosen model with that request.

    No fallback, retry, redirect, chat history or inferred OS identity. The
    optional `AMD_LLM_USER_NTID` is used verbatim as the Gateway's `user` header.
    Provider errors are classified without returning their potentially sensitive
    bodies, request headers or exception messages.
    """
    if (not query.strip() or len(query) > 2000 or not model.strip() or len(model) > 200
            or any(unicodedata.category(char).startswith("C") for char in model)):
        return _result("", "malformed")
    endpoint, key = _target(store)
    if not key or not endpoint:
        return _result(model, "missing_credentials")
    headers = {"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/json"}
    ntid = os.environ.get("AMD_LLM_USER_NTID", "")
    if ntid:
        if not ntid.isascii() or any(char.isspace() or ord(char) < 32 for char in ntid):
            return _result(model, "malformed")
        headers["user"] = ntid
    try:
        with httpx.Client(
            verify=ssl_context(), timeout=TIMEOUT_S, follow_redirects=False, transport=transport,
        ) as client:
            response = client.post(
                endpoint, params={"api-version": API_VERSION}, headers=headers,
                json={"model": model, "input": query, "tools": [{"type": "web_search"}],
                      "tool_choice": "required", "max_output_tokens": MAX_OUTPUT_TOKENS,
                      "instructions": ANSWER_INSTRUCTIONS},
            )
        if response.status_code in {401, 403}:
            return _result(model, "authentication")
        if response.status_code == 429:
            return _result(model, "rate_limited")
        if response.status_code in {400, 404, 405, 422, 426, 500, 501}:
            return _result(model, "unsupported")
        if response.status_code != 200:
            return _result(model, "network")
        try:
            body = response.json()
        except ValueError:
            return _result(model, "malformed")
        return _parse(body, model)
    except httpx.TimeoutException:
        return _result(model, "timeout")
    except (httpx.HTTPError, ValueError, UnicodeError):
        return _result(model, "network")
