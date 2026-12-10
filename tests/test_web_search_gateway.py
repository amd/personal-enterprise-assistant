# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Gateway search proves completion rather than trusting answer-shaped output."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from chief_of_staff.web_search import gateway


class Store:
    def __init__(self, key: str = "test-subscription") -> None:
        self.key = key

    def get(self, name: str) -> str | None:
        assert name == "cloud.amd-gateway.key"
        return self.key or None


@pytest.fixture(autouse=True)
def no_environment_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    from chief_of_staff.config import Settings

    settings = Settings(models={"cloud_base_url": "https://llm-api.example.test/OpenAI"})
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    monkeypatch.delenv("LEMONADE_AMDOAI_API_KEY", raising=False)
    monkeypatch.delenv("AMD_LLM_USER_NTID", raising=False)


def response() -> dict[str, Any]:
    return {
        "status": "completed",
        "model": "gpt-4.1",
        "output": [
            {"type": "web_search_call", "status": "completed",
             "action": {"type": "search", "queries": ["Lemonade Server website"]}},
            {"type": "message", "role": "assistant", "status": "completed", "content": [
                {"type": "output_text", "text": "The official site is Lemonade Server.",
                 "annotations": [{"type": "url_citation", "title": "Lemonade Server",
                                  "url": "https://lemonade-server.ai/"}]}]},
        ],
        "usage": {"input_tokens": 14, "output_tokens": 12,
                  "input_tokens_details": {"cached_tokens": 3}},
    }


def run(body: Any, *, status: int = 200, model: str = "gpt-4.1") -> dict[str, Any]:
    return gateway.search(
        "Lemonade Server website", model=model, store=Store(),
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body)),
    )


def test_sends_only_explicit_query_with_existing_key_and_user_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []
    monkeypatch.setenv("AMD_LLM_USER_NTID", "test-ntid")

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=response())

    result = gateway.search("Lemonade Server website", model="alternative-model", store=Store(),
                            transport=httpx.MockTransport(handle))
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == (
        "https://llm-api.example.test/openai/responses?api-version=2025-04-01-preview"
    )
    assert request.headers["Ocp-Apim-Subscription-Key"] == "test-subscription"
    assert request.headers["user"] == "test-ntid"
    assert request.extensions["timeout"] == {
        "connect": 15.0, "read": 15.0, "write": 15.0, "pool": 15.0,
    }
    assert json.loads(request.content) == {
        "model": "alternative-model", "input": "Lemonade Server website",
        "tools": [{"type": "web_search"}], "tool_choice": "required",
        "max_output_tokens": 4096,
        "instructions": "Answer concisely in at most 300 words, with source citations.",
    }
    assert result["status"] == "ok"
    assert result["answer"] == "The official site is Lemonade Server."
    assert result["citations"] == [{"title": "Lemonade Server",
                                   "url": "https://lemonade-server.ai/"}]
    assert result["completed_searches"] == [{
        "type": "web_search_call", "status": "completed",
        "action": {"type": "search", "queries": ["Lemonade Server website"]},
    }]
    assert result["usage"] == {"input_tokens": 14, "output_tokens": 12,
                               "cached_input_tokens": 3}
    assert result["retrieved_at"].endswith("Z")


def test_research_answer_has_room_to_complete_without_retry() -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = response()
        if json.loads(request.content)["max_output_tokens"] < 4096:
            body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        return httpx.Response(200, json=body)

    result = gateway.search("security architecture reference examples", store=Store(),
                            transport=httpx.MockTransport(handle))
    assert result["status"] == "ok"
    assert len(calls) == 1


def test_output_limit_failure_explains_the_limit_without_exposing_partial_answer() -> None:
    body = response()
    body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    result = run(body)
    assert result["status"] == "incomplete"
    assert "output limit" in result["error"]
    assert result["answer"] == ""


@pytest.mark.parametrize("mutate, expected", [
    (lambda body: body.update(status="incomplete"), "incomplete"),
    (lambda body: body["output"].pop(0), "no_search"),
    (lambda body: body["output"][0].update(status="in_progress"), "no_search"),
    (lambda body: body["output"][0]["action"].update(type="open_page"), "no_search"),
    (lambda body: body["output"][1].update(status="in_progress"), "empty"),
    (lambda body: body["output"][1]["content"][0].update(text=""), "empty"),
])
def test_does_not_claim_search_backing_without_completed_search_and_answer(
    mutate: Any, expected: str,
) -> None:
    body = response()
    mutate(body)
    result = run(body)
    assert result["status"] == expected
    assert result["answer"] == ""
    assert result["citations"] == []


@pytest.mark.parametrize("status, expected", [
    (401, "authentication"), (403, "authentication"), (429, "rate_limited"),
    (400, "unsupported"), (404, "unsupported"), (426, "unsupported"),
    (500, "unsupported"), (502, "network"), (302, "network"),
])
def test_errors_are_distinct_and_never_expose_gateway_body(status: int, expected: str) -> None:
    result = run({"error": "test-subscription confidential query"}, status=status)
    assert result["status"] == expected
    assert "test-subscription" not in json.dumps(result)
    assert "confidential query" not in json.dumps(result)


def test_missing_credentials_never_sends_request() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        pytest.fail("No request is allowed without credentials")

    assert gateway.search("test", store=Store(""), transport=httpx.MockTransport(handle))[
        "status"
    ] == "missing_credentials"


@pytest.mark.parametrize("exception, expected", [
    (httpx.ReadTimeout("secret"), "timeout"),
    (httpx.ConnectError("secret"), "network"),
])
def test_network_failures_make_one_attempt(exception: Exception, expected: str) -> None:
    count = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        raise exception

    result = gateway.search("test", store=Store(), transport=httpx.MockTransport(handle))
    assert result["status"] == expected
    assert count == 1
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize("body", [None, [], {}, {"status": "completed", "output": "bad"}])
def test_malformed_response_is_visible(body: Any) -> None:
    assert run(body)["status"] == "malformed"


def test_bad_json_is_not_an_empty_search() -> None:
    result = gateway.search("test", store=Store(), transport=httpx.MockTransport(
        lambda _: httpx.Response(200, text="<html>private error</html>")))
    assert result["status"] == "malformed"
    assert "private error" not in json.dumps(result)


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "file:///C:/private", "/relative", "https://u:p@example.org/",
    "https://example.org/\nsecret", "https:///missing", "https://example.org:bad/",
])
def test_unsafe_citation_links_are_excluded(url: str) -> None:
    body = response()
    body["output"][1]["content"][0]["annotations"][0]["url"] = url
    result = run(body)
    assert result["status"] == "ok"
    assert result["citations"] == []


def test_citations_deduplicate_and_bound_provider_content() -> None:
    body = response()
    content = body["output"][1]["content"][0]
    content["text"] = "x" * 20_000
    content["annotations"] = [{"type": "url_citation", "title": "y" * 500,
                               "url": f"https://example.org/{i}"} for i in range(10)] * 2
    result = run(body)
    assert len(result["answer"]) == 12_000
    assert len(result["citations"]) == 5
    assert all(len(citation["title"]) <= 300 for citation in result["citations"])
    assert result["truncated"] is True


def test_user_header_is_not_inferred_from_os_username() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert "user" not in request.headers
        return httpx.Response(200, json=response())

    assert gateway.search("test", store=Store(), transport=httpx.MockTransport(handle))[
        "status"
    ] == "ok"


@pytest.mark.parametrize("outcome", ["incomplete", "no_search", "empty", "malformed"])
def test_unverified_responses_preserve_spend_without_displaying_answer(outcome: str) -> None:
    body = response()
    if outcome == "incomplete":
        body["status"] = "incomplete"
    elif outcome == "no_search":
        body["output"].pop(0)
    elif outcome == "empty":
        body["output"][1]["content"][0]["text"] = ""
    else:
        body["output"] = "invalid output shape"
    result = run(body)
    assert result["status"] == outcome
    assert result["answer"] == ""
    assert result["citations"] == []
    assert result["usage"] == {
        "input_tokens": 14, "output_tokens": 12, "cached_input_tokens": 3,
    }


def test_invalid_usage_is_not_reported_as_measured_spend() -> None:
    body = response()
    body["status"] = "incomplete"
    body["usage"] = {"input_tokens": "secret", "output_tokens": -3,
                     "input_tokens_details": {"cached_tokens": True}}
    result = run(body)
    assert result["usage"] == {
        "input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0,
    }
    assert "secret" not in json.dumps(result)
