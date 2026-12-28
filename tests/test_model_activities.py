# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from chief_of_staff.models.activities import ModelActivities, ModelRequirement


class Lemonade:
    def __init__(self) -> None:
        self.downloaded = False
        self.jobs: list[dict[str, Any]] = []
        self.pulls = 0
        self.loads = 0
        self.load_error = ""
        self.offline = False
        self.loaded = False
        self.load_options: dict[str, Any] = {}

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        if self.offline:
            raise httpx.ConnectError("Disconnected")
        if url.endswith("/downloads"):
            return httpx.Response(200, json=self.jobs)
        if url.endswith("/health"):
            return httpx.Response(200, json={"all_models_loaded": [{
                "model_name": "tiny", "loaded": True, "backend_alive": True,
                "backend_health": "ready",
                "recipe_options": self.load_options,
            }] if self.loaded else []})
        return httpx.Response(200, json={"data": [
            {"id": "tiny", "recipe": "llamacpp", "labels": ["chat"],
             "downloaded": self.downloaded},
        ]})

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        if url.endswith("/pull"):
            self.pulls += 1
            self.jobs = [{"model_name": "tiny", "status": "downloading"}]
            return httpx.Response(200, json=self.jobs[0])
        self.loads += 1
        if self.load_error:
            return httpx.Response(200, json={"status": "error", "message": self.load_error})
        self.loaded = True
        self.load_options = kwargs["json"]
        return httpx.Response(200, json={"status": "success"})


@pytest.fixture
def backend(monkeypatch):
    fake = Lemonade()
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


def settle(manager: ModelActivities, status: str) -> dict[str, Any]:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        rows = manager.snapshot()
        if rows and rows[0]["status"] == status:
            return rows[0]
        time.sleep(0.01)
    pytest.fail(f"Expected {status}, got {manager.snapshot()}")


def test_fresh_jobs_share_one_local_model_with_chat_context_without_voice_cleanup():
    from chief_of_staff.api.routes.model_activities import grouped_requirements, requirements
    from chief_of_staff.config import DEFAULT_LOCAL_MODEL, Settings, Tag

    settings = Settings()
    assert set(settings.models.assignments) == set(Tag)
    voice = requirements(settings, "voice")
    assert [item.model for item in voice] == [settings.voice.asr_model]
    assert grouped_requirements(settings, "voice", "http://fixture") == {"http://fixture": voice}
    for purpose in ("chat", "pipeline"):
        group = grouped_requirements(settings, purpose, "http://fixture")["http://fixture"]
        jobs = [item for item in group if item.label == "chat"]
        assert len(jobs) == 1
        job = jobs[0]
        assert job.model == DEFAULT_LOCAL_MODEL
        assert not job.cloud
        assert job.load_options == {"ctx_size": settings.lemonade.chat_context_size}


def test_concurrent_consumers_share_pull_and_unknown_progress(backend):
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    required = ModelRequirement("tiny", "chat")
    workers = [threading.Thread(target=manager.prepare, args=([required],)) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    row = settle(manager, "downloading")
    assert backend.pulls == 1
    assert len(manager.snapshot()) == 1
    assert row["percent"] is None
    assert backend.loads == 0
    backend.downloaded = True
    backend.jobs = []
    settle(manager, "ready")
    assert backend.loads == 1
    manager.close()


def test_finished_download_does_not_hide_load_failure_and_retry(backend):
    backend.downloaded = True
    backend.load_error = "Missing backend library"
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    assert settle(manager, "failed")["detail"] == "Missing backend library"
    manager.prepare([ModelRequirement("tiny", "chat")])
    assert backend.loads == 1
    backend.load_error = ""
    manager.retry("tiny")
    settle(manager, "ready")
    assert backend.loads == 2
    manager.close()


def test_restart_adopts_download_without_pull_and_disconnect_ends_wait(backend):
    backend.jobs = [{"model_name": "tiny", "status": "downloading",
                     "percent": 50, "bytes_total": 100}]
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    assert settle(manager, "downloading")["percent"] == 50
    assert backend.pulls == 0
    backend.offline = True
    settle(manager, "unknown")
    backend.offline = False
    manager.retry("tiny")
    settle(manager, "downloading")
    assert backend.pulls == 0
    manager.close()


def test_cloud_and_unknown_registry_names_are_never_pulled(backend):
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("unregistered", "chat", cloud=True)])
    row = settle(manager, "failed")
    assert "catalogue" in row["detail"]
    assert backend.pulls == 0
    manager.close()


def test_cancellation_of_one_consumer_does_not_cancel_shared_work(backend):
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    requirement = ModelRequirement("tiny", "chat")
    first = manager.prepare([requirement])
    second = manager.prepare([requirement])
    settle(manager, "downloading")
    del first
    backend.downloaded = True
    backend.jobs = []
    assert settle(manager, "ready")["id"] == second[0]["id"]
    assert backend.pulls == 1
    manager.close()


def test_waiters_do_not_proceed_until_load_and_share_one_result(backend):
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    completed: list[str] = []
    requirement = ModelRequirement("tiny", "chat")

    def consume() -> None:
        manager.wait(requirement, timeout=2)
        completed.append("inference may start")

    workers = [threading.Thread(target=consume) for _ in range(2)]
    for worker in workers:
        worker.start()
    settle(manager, "downloading")
    assert completed == []
    assert backend.pulls == 1
    backend.downloaded = True
    backend.jobs = []
    for worker in workers:
        worker.join(timeout=2)
    assert completed == ["inference may start"] * 2
    assert backend.loads == 1
    manager.close()


def test_failed_download_is_not_resurrected_on_reconnect_but_can_be_retried(backend):
    backend.jobs = [{"model_name": "tiny", "status": "failed", "error": "Disk full"}]
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    assert settle(manager, "failed")["detail"] == "Disk full"
    backend.offline = True
    manager.reconcile([])
    assert manager.snapshot()[0]["status"] == "failed"
    backend.offline = False
    manager.reconcile([])
    assert manager.snapshot()[0]["status"] == "failed"
    assert backend.pulls == 0
    manager.retry("tiny")
    settle(manager, "downloading")
    assert backend.pulls == 1
    manager.close()


def test_health_not_download_or_success_body_is_final_readiness_evidence(backend, monkeypatch):
    backend.downloaded = True
    original = backend.post

    def accepted_but_dead(url, **kwargs):
        response = original(url, **kwargs)
        backend.loaded = False
        return response

    monkeypatch.setattr(httpx, "post", accepted_but_dead)
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    assert "backend is not ready" in settle(manager, "failed")["detail"]
    manager.close()


def test_eviction_invalidates_ready_without_silent_reload(backend):
    backend.downloaded = True
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    settle(manager, "ready")
    backend.loaded = False
    manager.reconcile([])
    assert manager.snapshot()[0]["status"] == "unknown"
    assert backend.loads == 1
    manager.close()


def test_budgeted_status_failure_does_not_create_an_activity_or_write(monkeypatch):
    from chief_of_staff.models.lemonade import StatusBudgetExhausted

    class UnavailableBudget:
        def get(self, url: str, **kwargs: Any) -> Any:
            raise StatusBudgetExhausted("timed out")

    def no_write(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("status reconciliation must not prepare a model")

    monkeypatch.setattr(httpx, "post", no_write)
    manager = ModelActivities("http://fixture")
    try:
        assert not manager.reconcile(
            [ModelRequirement("tiny", "chat")], budget=UnavailableBudget()  # type: ignore[arg-type]
        )
        assert manager.snapshot() == []
        assert manager._workers == {}
    finally:
        manager.close()


def test_budgeted_status_failure_marks_an_existing_activity_unknown_then_recovers(backend):
    from chief_of_staff.models.lemonade import StatusBudgetExhausted

    class UnavailableBudget:
        def get(self, url: str, **kwargs: Any) -> Any:
            raise StatusBudgetExhausted("timed out")

    class RecoveredBudget:
        def get(self, url: str, **kwargs: Any) -> httpx.Response:
            if url.endswith("/downloads"):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json={"all_models_loaded": [{
                "model_name": "tiny", "loaded": True, "backend_alive": True,
                "backend_health": "ready",
            }]})

    backend.downloaded = True
    backend.loaded = True
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    requirement = ModelRequirement("tiny", "chat")
    try:
        manager.prepare([requirement])
        assert settle(manager, "ready")["status"] == "ready"

        assert not manager.reconcile([requirement], budget=UnavailableBudget())  # type: ignore[arg-type]
        row = manager.snapshot()[0]
        assert row["status"] == "unknown"
        assert row["detail"] == "Lemonade status is temporarily unavailable. Please retry."

        assert manager.reconcile([requirement], budget=RecoveredBudget())  # type: ignore[arg-type]
        assert manager.snapshot()[0]["status"] == "ready"
    finally:
        manager.close()


def test_unbudgeted_status_failure_does_not_invent_an_activity(backend):
    """Legacy status callers distinguish no activity from an unavailable one."""
    backend.offline = True
    manager = ModelActivities("http://fixture")
    try:
        manager.reconcile([ModelRequirement("tiny", "chat")])
        assert manager.snapshot() == []
    finally:
        manager.close()


def test_snapshot_shares_one_budget_with_discovery_and_every_configured_host(monkeypatch, tmp_path):
    from chief_of_staff.api.routes import model_activities
    from chief_of_staff.config import Settings

    seen: list[object] = []

    class Budget:
        pass

    class Manager:
        def reconcile(
            self, requirements: list[ModelRequirement], *, budget: object,
            on_transport_failure=None,
        ) -> bool:
            seen.append(budget)
            return True

        def snapshot(self) -> list[dict[str, Any]]:
            return []

    primary = ModelRequirement("primary", "chat")
    secondary = ModelRequirement("secondary", "chat")
    monkeypatch.setattr(model_activities, "StatusBudget", Budget)
    monkeypatch.setattr(
        model_activities,
        "_lemonade_endpoint",
        lambda _, *, budget: seen.append(budget) or SimpleNamespace(base_url="http://primary"),
    )
    monkeypatch.setattr(
        model_activities,
        "grouped_requirements",
        lambda settings, purpose, base_url: {
            "http://primary": [primary], "http://secondary": [secondary],
        },
    )
    monkeypatch.setattr(model_activities, "coordinator", lambda _: Manager())

    assert model_activities.snapshot(Settings(data_dir=tmp_path)) == {"activities": []}
    assert len(seen) == 3
    assert len({id(item) for item in seen}) == 1


def test_snapshot_returns_503_for_an_empty_failed_status_then_recovers(monkeypatch, tmp_path):
    from chief_of_staff.api.routes import model_activities
    from chief_of_staff.config import Settings

    class Budget:
        pass

    class Manager:
        available = False

        def reconcile(
            self, requirements: list[ModelRequirement], *, budget: object,
            on_transport_failure=None,
        ) -> bool:
            return self.available

        def snapshot(self) -> list[dict[str, Any]]:
            return []

    manager = Manager()
    requirement = ModelRequirement("tiny", "chat")
    monkeypatch.setattr(model_activities, "StatusBudget", Budget)
    monkeypatch.setattr(
        model_activities,
        "_lemonade_endpoint",
        lambda *_, **__: SimpleNamespace(base_url="http://fixture"),
    )
    monkeypatch.setattr(
        model_activities,
        "grouped_requirements",
        lambda settings, purpose, base_url: {base_url: [requirement]},
    )
    monkeypatch.setattr(model_activities, "coordinator", lambda _: manager)

    with pytest.raises(model_activities.HTTPException) as error:
        model_activities.snapshot(Settings(data_dir=tmp_path))
    assert error.value.status_code == 503
    assert error.value.detail == "Model status is unavailable. Check Lemonade and retry."

    manager.available = True
    assert model_activities.snapshot(Settings(data_dir=tmp_path)) == {"activities": []}


def test_status_recovery_keeps_explicit_host_rows_and_reads_the_replacement_once(
    monkeypatch, tmp_path,
):
    from chief_of_staff.api.routes import model_activities
    from chief_of_staff.config import Settings

    old = "http://previous"
    new = "http://replacement"
    default = ModelRequirement("default", "chat")
    pinned = ModelRequirement("pinned", "chat")
    seen: list[tuple[str, object, list[str]]] = []

    def groups(_settings, purpose, base):
        if purpose != "chat":
            return {}
        return {old: [default, pinned]} if base == old else {base: [default], old: [pinned]}

    class Manager:
        def __init__(self, host):
            self.host = host
            self.models = []

        def reconcile(self, required, *, budget, on_transport_failure=None):
            self.models = [row.model for row in required]
            seen.append((self.host, budget, self.models))
            if self.host == old:
                on_transport_failure(httpx.ConnectError("closed"))
                return False
            return True

        def snapshot(self):
            return [{"model": model, "host": self.host} for model in self.models]

    monkeypatch.setattr(model_activities, "grouped_requirements", groups)
    monkeypatch.setattr(model_activities, "coordinator", Manager)
    monkeypatch.setattr(
        model_activities, "_lemonade_endpoint", lambda *_, **__: SimpleNamespace(base_url=old),
    )
    monkeypatch.setattr(
        "chief_of_staff.sidecar.recover_endpoint", lambda *_, **__: SimpleNamespace(base_url=new),
    )

    assert model_activities.snapshot(Settings(data_dir=tmp_path)) == {
        "activities": [{"model": "default", "host": new}, {"model": "pinned", "host": old}],
    }
    assert [(host, models) for host, _, models in seen] == [
        (old, ["default", "pinned"]), (new, ["default"]),
    ]
    assert seen[0][1] is seen[1][1]


def test_npu_preparation_never_silently_evicts_another_consumer(backend, monkeypatch):
    original = backend.get

    def npu_catalogue(url, **kwargs):
        if "/models" in url:
            return httpx.Response(200, json={"data": [{
                "id": "tiny", "recipe": "flm", "labels": ["embeddings"], "downloaded": True,
            }]})
        if url.endswith("/health"):
            return httpx.Response(200, json={"all_models_loaded": [{
                "model_name": "chat-on-npu", "recipe": "ryzenai-llm", "loaded": True,
                "backend_alive": True, "backend_health": "ready",
            }]})
        return original(url, **kwargs)

    monkeypatch.setattr(httpx, "get", npu_catalogue)
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "embedding")])
    assert "chat-on-npu" in settle(manager, "failed")["detail"]
    assert backend.loads == 0
    assert backend.pulls == 0
    manager.close()


def test_empty_npu_slot_can_prepare_flm_without_blocking_supported_configuration(
    backend, monkeypatch
):
    backend.downloaded = True
    original = backend.get

    def npu_catalogue(url, **kwargs):
        if "/models" in url:
            return httpx.Response(200, json={"data": [{
                "id": "tiny", "recipe": "flm", "labels": ["embeddings"], "downloaded": True,
            }]})
        return original(url, **kwargs)

    monkeypatch.setattr(httpx, "get", npu_catalogue)
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "embedding")])
    settle(manager, "ready")
    assert backend.loads == 1
    manager.close()


def test_busy_resident_model_is_usable_without_reloading(backend, monkeypatch):
    backend.downloaded = True
    backend.loaded = True
    original = backend.get

    def busy_health(url, **kwargs):
        response = original(url, **kwargs)
        if url.endswith("/health"):
            payload = response.json()
            payload["all_models_loaded"][0].update(
                backend_health="busy", status="in_use", is_busy=True
            )
            return httpx.Response(200, json=payload)
        return response

    monkeypatch.setattr(httpx, "get", busy_health)
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    settle(manager, "ready")
    manager.reconcile([])
    assert manager.snapshot()[0]["status"] == "ready"
    assert backend.loads == 0
    manager.close()


@pytest.mark.parametrize("snapshot_before_prepare", [False, True])
def test_explicit_prepare_reloads_evicted_model_but_read_alone_does_not(
    backend, snapshot_before_prepare
):
    backend.downloaded = True
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    requirement = ModelRequirement("tiny", "chat")
    manager.prepare([requirement])
    settle(manager, "ready")
    backend.loaded = False
    if snapshot_before_prepare:
        manager.reconcile([])
        assert manager.snapshot()[0]["status"] == "unknown"
    assert backend.loads == 1
    rows = manager.prepare([requirement])
    assert rows[0]["status"] != "ready"
    settle(manager, "ready")
    assert backend.loads == 2
    manager.close()


def test_chat_context_minimum_preserves_a_larger_resident_context(backend):
    backend.downloaded = backend.loaded = True
    backend.load_options["ctx_size"] = 65536
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat", load_options={"ctx_size": 32768})])
    settle(manager, "ready")
    assert backend.loads == 0
    manager.close()


def test_changed_requirement_serializes_load_and_ignores_stale_failure(backend, monkeypatch):
    backend.downloaded = True
    first_started = threading.Event()
    release_first = threading.Event()
    calls: list[dict[str, Any]] = []
    original = backend.post

    def controlled_load(url, **kwargs):
        calls.append(kwargs["json"])
        if len(calls) == 1:
            first_started.set()
            assert release_first.wait(2)
            return httpx.Response(200, json={"status": "error", "message": "old config failed"})
        return original(url, **kwargs)

    monkeypatch.setattr(httpx, "post", controlled_load)
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat", load_options={"ctx_size": 4096})])
    assert first_started.wait(2)
    manager.prepare([ModelRequirement("tiny", "chat", load_options={"ctx_size": 8192})])
    try:
        time.sleep(0.03)
        assert len(calls) == 1
    finally:
        release_first.set()
    settle(manager, "ready")
    assert backend.load_options["ctx_size"] == 8192
    assert len(calls) == 2
    manager.close()


def test_real_multi_file_progress_and_zero_index_are_preserved(backend):
    backend.jobs = [{
        "model_name": "tiny", "status": "downloading",
        "file": "weights-00002.gguf", "file_index": 0, "total_files": 3,
        "percent": 40, "bytes_total": 1000, "overall_bytes_downloaded": 400,
    }]
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    row = settle(manager, "downloading")
    assert (row["file"], row["file_index"], row["total_files"]) == ("weights-00002.gguf", 0, 3)
    assert row["percent"] == 40
    assert row["bytes_downloaded"] == 400
    manager.close()


def test_ready_unrelated_resident_is_not_blocked_by_another_cold_load(backend, monkeypatch):
    backend.downloaded = True
    loading = threading.Event()
    release = threading.Event()
    original_get = backend.get
    original_post = backend.post

    def get(url, **kwargs):
        response = original_get(url, **kwargs)
        payload = response.json()
        if "/models" in url:
            payload["data"].append({
                "id": "resident", "recipe": "llamacpp", "labels": ["chat"], "downloaded": True,
            })
        if url.endswith("/health"):
            payload["all_models_loaded"].append({
                "model_name": "resident", "loaded": True, "backend_alive": True,
                "backend_health": "ready",
            })
        return httpx.Response(200, json=payload)

    def post(url, **kwargs):
        loading.set()
        assert release.wait(2)
        return original_post(url, **kwargs)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    manager.prepare([ModelRequirement("tiny", "chat")])
    assert loading.wait(2)
    try:
        manager.wait(ModelRequirement("resident", "chat"), timeout=0.2)
    finally:
        release.set()
    manager.close()


def test_embedding_request_failure_does_not_poison_shorter_retry(backend, monkeypatch):
    from chief_of_staff.config import ModelSettings
    from chief_of_staff.errors import UpstreamError
    from chief_of_staff.models.router import ModelRouter

    # The resident model in this fixture was loaded without batch options.
    monkeypatch.setattr("chief_of_staff.models.activities.MACOS", False)
    backend.downloaded = True
    backend.loaded = True
    manager = ModelActivities("http://fixture", poll_interval=0.01)
    original_get = backend.get
    embedding_calls: list[list[str]] = []

    def get(url, **kwargs):
        response = original_get(url, **kwargs)
        if "/models" in url:
            payload = response.json()
            payload["data"][0]["labels"] = ["embeddings"]
            return httpx.Response(200, json=payload)
        return response

    def post(url, **kwargs):
        if url.endswith("/embeddings"):
            embedding_calls.append(kwargs["json"]["input"])
            if len(embedding_calls) == 1:
                return httpx.Response(500, json={"error": "input exceeds physical batch"})
            return httpx.Response(200, json={
                "data": [{"index": 0, "embedding": [0.1, 0.2]}],
            })
        return backend.post(url, **kwargs)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(
        "chief_of_staff.models.activities.activities_for", lambda *args, **kwargs: manager
    )
    monkeypatch.setattr(
        "chief_of_staff.models.activities.existing_activities", lambda *args: manager
    )
    router = ModelRouter(
        "http://fixture", ModelSettings(embedding_model="tiny", embedding_dim=2),
        prepare_models=True,
    )
    try:
        with pytest.raises(UpstreamError):
            router.embed(["long input"])
        assert router.embed(["short"]) == [[0.1, 0.2]]
        assert embedding_calls == [["long input"], ["short"]]
        assert manager.snapshot()[0]["status"] == "ready"
        assert backend.loads == 0
    finally:
        manager.close()


def test_retry_reconstructs_configured_activity_after_backend_restart(
    backend, monkeypatch, tmp_path
):
    from chief_of_staff.api.routes import model_activities
    from chief_of_staff.config import Settings

    backend.downloaded = True
    backend.loaded = True
    requirement = ModelRequirement("tiny", "chat")
    previous = ModelActivities("http://fixture", poll_interval=0.01)
    previous.prepare([requirement])
    activity_id = settle(previous, "ready")["id"]
    previous.close()
    restarted = ModelActivities("http://fixture", poll_interval=0.01)
    monkeypatch.setattr(model_activities, "coordinator", lambda _: restarted)
    monkeypatch.setattr(
        model_activities, "grouped_requirements",
        lambda settings, purpose, base_url, **kwargs: {base_url: [requirement]},
    )
    try:
        class SyncStatusBudget:
            def get(self, url: str, **kwargs: Any) -> httpx.Response:
                return httpx.get(url, headers=kwargs.get("headers"), timeout=kwargs.get("timeout"))

        monkeypatch.setattr(model_activities, "StatusBudget", SyncStatusBudget)
        monkeypatch.setattr(
            model_activities,
            "_lemonade_endpoint",
            lambda *_, **__: SimpleNamespace(base_url="http://fixture"),
        )
        assert model_activities.snapshot(Settings(data_dir=tmp_path)) == {"activities": []}
        result = model_activities.retry(
            activity_id, Settings(data_dir=tmp_path), "http://fixture"
        )
        assert result["activities"][0]["id"] == activity_id
        settle(restarted, "ready")
        assert backend.loads == 0
        assert backend.pulls == 0
    finally:
        restarted.close()
