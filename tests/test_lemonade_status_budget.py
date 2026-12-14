# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The bounded, retrying read path used by model-activity snapshots."""

from __future__ import annotations

import asyncio
import ssl
import threading
import time
from functools import partial
from typing import Any

import anyio
import httpx
import pytest

from chief_of_staff.models import lemonade as module


class ScriptedClient:
    def __init__(self, outcomes: list[httpx.Response | Exception]) -> None:
        self.outcomes = iter(outcomes)
        self.calls: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.closed = True

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append(url)
        self.requests.append(kwargs)
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def in_api_worker(call: Any, /, *args: Any, **kwargs: Any) -> Any:
    """Run sync API code through the server loop's AnyIO worker bridge."""
    return await anyio.to_thread.run_sync(partial(call, *args, **kwargs))


@pytest.fixture
def immediate_retries(monkeypatch):
    async def sleep(_: float) -> None:
        return None

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    monkeypatch.setattr(module.random, "uniform", lambda _low, _high: 1.0)


@pytest.mark.parametrize("failure", [httpx.Response(503), httpx.ReadTimeout("read stalled")])
async def test_retries_transient_status_or_timeout_then_returns_the_ready_response(
    failure, immediate_retries, monkeypatch
):
    client = ScriptedClient([failure, httpx.Response(200, json={"version": "x"})])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)

    response = await in_api_worker(
        module.StatusBudget(1).get, "http://127.0.0.1:13305/api/v1/health"
    )

    assert response.status_code == 200
    assert len(client.calls) == 2
    assert client.closed


async def test_uses_all_three_retries_with_jittered_backoff(monkeypatch):
    sleeps: list[float] = []
    bounds: list[tuple[float, float]] = []
    factors = iter((0.8, 1.0, 1.2))

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    def uniform(low: float, high: float) -> float:
        bounds.append((low, high))
        return next(factors)

    client = ScriptedClient([httpx.Response(503)] * 3 + [httpx.Response(200)])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    monkeypatch.setattr(module.random, "uniform", uniform)

    response = await in_api_worker(
        module.StatusBudget(8).get, "http://127.0.0.1:13305/api/v1/health"
    )
    assert response.status_code == 200
    assert len(client.calls) == 4
    assert sleeps == pytest.approx([0.4, 1.0, 2.4])
    assert bounds == [(0.8, 1.2)] * 3


async def test_retries_are_shared_between_status_reads(monkeypatch):
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    primary = "http://127.0.0.1:13305/api/v1/health"
    secondary = "http://127.0.0.1:13306/api/v1/downloads"
    client = ScriptedClient([
        httpx.Response(503), httpx.Response(503), httpx.Response(200),
        httpx.Response(503), httpx.Response(503), httpx.Response(200),
    ])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    monkeypatch.setattr(module.random, "uniform", lambda _low, _high: 1.0)
    budget = module.StatusBudget(8)

    assert (await in_api_worker(budget.get, primary)).status_code == 200
    assert (await in_api_worker(budget.get, secondary)).status_code == 503

    assert client.calls == [primary, primary, primary, secondary, secondary]
    assert sleeps == [0.5, 1.0, 2.0]


async def test_stops_before_a_retry_when_the_remaining_budget_cannot_cover_its_pause(monkeypatch):
    client = ScriptedClient([httpx.Response(503), httpx.Response(200)])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    monkeypatch.setattr(module.random, "uniform", lambda _low, _high: 1.0)

    with pytest.raises(module.StatusBudgetExhausted):
        await in_api_worker(
            module.StatusBudget(0.4).get, "http://127.0.0.1:13305/api/v1/health"
        )

    assert len(client.calls) == 1


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_permanent_statuses_are_not_retried(status, immediate_retries, monkeypatch):
    client = ScriptedClient([httpx.Response(status), httpx.Response(200)])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)

    response = await in_api_worker(
        module.StatusBudget(1).get, "http://127.0.0.1:13305/api/v1/health"
    )
    assert response.status_code == status
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "failure", [httpx.UnsupportedProtocol("bad scheme"), httpx.LocalProtocolError("bad state")]
)
async def test_non_transient_protocol_errors_are_not_retried(
    failure, immediate_retries, monkeypatch
):
    client = ScriptedClient([failure, httpx.Response(200)])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)

    with pytest.raises(type(failure)):
        await in_api_worker(
            module.StatusBudget(1).get, "http://127.0.0.1:13305/api/v1/health"
        )

    assert len(client.calls) == 1


async def test_certificate_verification_error_wrapped_by_connection_error_is_not_retried(
    immediate_retries, monkeypatch
):
    failure = httpx.ConnectError("TLS verification failed")
    failure.__cause__ = ssl.SSLCertVerificationError(1, "certificate verification failed")
    client = ScriptedClient([failure, httpx.Response(200)])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)

    with pytest.raises(httpx.ConnectError, match="TLS verification failed"):
        await in_api_worker(module.StatusBudget(1).get, "https://lemonade.example/api/v1/health")

    assert len(client.calls) == 1


@pytest.mark.parametrize(
    ("url", "expected_connect_timeout"),
    [
        ("http://127.0.0.1:13305/api/v1/health", module._STATUS_CONNECT_TIMEOUT_S),
        ("https://lemonade.example/api/v1/health", 3.0),
    ],
)
async def test_loopback_only_gets_the_short_connect_timeout(
    url, expected_connect_timeout, monkeypatch
):
    client = ScriptedClient([httpx.Response(200)])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)

    await in_api_worker(module.StatusBudget(8).get, url, timeout=3.0)

    timeout = client.requests[0]["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == expected_connect_timeout
    assert timeout.read == 3.0


async def test_closed_preferred_port_uses_the_fallback_without_repeating_its_liveness_probe(
    immediate_retries, monkeypatch, tmp_path
):
    class Ports(ScriptedClient):
        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls.append(url)
            if ":13306" in url:
                raise httpx.ConnectError("closed")
            return httpx.Response(200, json={"version": "fallback"})

    client = Ports([])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    supervisor = module.LemonadeSupervisor(
        module.Bundle(tmp_path), api_key="key", preferred_port=13306, attach_ports=(13305,)
    )

    found = await in_api_worker(supervisor.find_existing, budget=module.StatusBudget(1))

    assert found is not None and found.port == 13305
    assert client.calls == [
        "http://127.0.0.1:13306/api/v1/health",
        "http://127.0.0.1:13305/api/v1/health",
    ]


async def test_healthy_preferred_port_is_selected_without_contacting_the_fallback(
    immediate_retries, monkeypatch, tmp_path
):
    class Ports(ScriptedClient):
        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls.append(url)
            self.requests.append(kwargs)
            if ":13305" in url:
                raise AssertionError("a healthy preferred port must win")
            return httpx.Response(200, json={"version": "preferred"})

    client = Ports([])
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    supervisor = module.LemonadeSupervisor(
        module.Bundle(tmp_path), api_key="key", preferred_port=13306, attach_ports=(13305,)
    )

    found = await in_api_worker(supervisor.find_existing, budget=module.StatusBudget(1))

    assert found is not None and found.port == 13306
    assert client.calls == ["http://127.0.0.1:13306/api/v1/health"]
    assert client.requests[0]["headers"] == {"Authorization": "Bearer key"}


async def test_hanging_response_is_cancelled_at_the_shared_wall_clock_deadline(monkeypatch):
    class HangingClient:
        def __init__(self) -> None:
            self.calls = 0
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> None:
            self.closed = True

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls += 1
            await asyncio.Event().wait()
            raise AssertionError("unreachable")  # pragma: no cover

    client = HangingClient()
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    started = time.monotonic()

    with pytest.raises(module.StatusBudgetExhausted):
        await in_api_worker(
            module.StatusBudget(0.03).get, "http://127.0.0.1:13305/api/v1/health"
        )

    assert time.monotonic() - started < 0.3
    assert client.calls == 1
    assert client.closed


async def test_blocked_dns_lookup_does_not_delay_the_shared_wall_clock_deadline(monkeypatch):
    lookup_started = threading.Event()
    release_lookup = threading.Event()

    class HangingClient:
        def __init__(self) -> None:
            self.calls = 0
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> None:
            self.closed = True

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls += 1
            lookup_started.set()
            await asyncio.to_thread(release_lookup.wait)
            raise AssertionError("unreachable")  # pragma: no cover

    client = HangingClient()
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    try:
        started = time.monotonic()
        with pytest.raises(module.StatusBudgetExhausted):
            await in_api_worker(
                module.StatusBudget(0.03).get, "http://127.0.0.1:13305/api/v1/health"
            )

        assert time.monotonic() - started < 0.3
        assert lookup_started.is_set()
        assert client.calls == 1
        assert client.closed
    finally:
        release_lookup.set()
