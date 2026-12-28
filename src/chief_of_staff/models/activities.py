# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Shared, server-owned local model prerequisites.

Downloads belong to Lemonade; workers only reconcile those jobs and perform a
required load. A catalogue's ``downloaded`` flag is never proof of readiness.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from typing import Any

import httpx

from ..config import DEFAULT_LOCAL_MODEL, WHISPERCPP_BACKENDS, ModelSpec, Provider, Tag
from ..errors import AssignmentRejected, UpstreamError
from ..platforms import MACOS
from .dictation import cleanup_parameters
from .direct_download import FAILURES, DirectDownload
from .lemonade import StatusBudget, StatusBudgetExhausted


@dataclass(frozen=True)
class ModelRequirement:
    model: str
    label: str
    cloud: bool = False
    load_options: dict[str, Any] = field(default_factory=dict)
    non_thinking: bool = field(default=False, compare=False)


def job_requirement(
    model: str, spec: ModelSpec, chat: ModelSpec, tag: Tag, context_size: int,
) -> ModelRequirement:
    # A shared resident has one context window. Give its first caller the
    # same load options whether that caller is chat, a sync job or dictation.
    options = {}
    if (
        model == DEFAULT_LOCAL_MODEL and chat.provider is Provider.LEMONADE
        and chat.model == model and chat.host == spec.host
    ):
        options = {"ctx_size": context_size}
    return ModelRequirement(
        model, "chat", cloud=spec.provider is Provider.CLOUD, load_options=options,
        non_thinking=tag is Tag.DICTATE,
    )


def embedding_requirement(model: str) -> ModelRequirement:
    """On Windows the installer saves the larger batch once, with
    `cos lemonade embed-setup`. A Mac has no installer, so each load asks for it.
    """
    from ..search.indexer import EMBED_BATCH

    options = {
        "llamacpp_args": f"-b {EMBED_BATCH} -ub {EMBED_BATCH}", "save_options": True,
    } if MACOS else {}
    return ModelRequirement(model, "embedding", load_options=options)


class PreparationError(Exception):
    pass


class DownloadFailed(PreparationError):
    """Lemonade could not fetch something, which the fallback may still get."""


class ModelActivities:
    def __init__(
        self, base_url: str, *, api_key: str | None = None, poll_interval: float = 1.0
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.poll_interval = poll_interval
        self._lock = threading.RLock()
        self._load_lock = threading.Lock()
        self._stop = threading.Event()
        self._rows: dict[str, dict[str, Any]] = {}
        self._requirements: dict[str, ModelRequirement] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._pending_restart: dict[str, bool] = {}
        self._generation: dict[str, int] = {}
        self.fallback: DirectDownload | None = None

    def close(self) -> None:
        """Detach our observers, never cancel a server-owned download."""
        self._stop.set()
        if self.fallback is not None:
            self.fallback.close()
        with self._lock:
            workers = list(self._workers.values())
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=0.1)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._rows.values()]

    def activity_id(self, model: str) -> str:
        return sha256(f"{self.base_url}|{model}".encode()).hexdigest()[:24]

    def reconcile(
        self,
        requirements: list[ModelRequirement],
        *,
        budget: StatusBudget | None = None,
        on_transport_failure: Callable[[httpx.TransportError], None] | None = None,
    ) -> bool:
        """Recover configured server jobs without starting unrelated downloads."""
        try:
            jobs = self._get("downloads", timeout=3.0, budget=budget)
            health = self._get("health", timeout=3.0, budget=budget)
            active = {str(j.get("model_name")) for j in jobs}
            with self._lock:
                for requirement in requirements:
                    if requirement.model in active and requirement.model not in self._rows:
                        self.prepare([requirement])
                for model, row in list(self._rows.items()):
                    requirement = self._requirements[model]
                    if requirement.cloud:
                        continue
                    if row["status"] == "ready" and not self._loaded(requirement, health):
                        self._set(
                            model, "unknown",
                            f"{model} is no longer loaded; prepare it when needed.",
                        )
                    elif row["status"] == "unknown" and self._loaded(requirement, health):
                        self._set(model, "ready")
                    elif row["status"] == "unknown" and model in active:
                        worker = self._workers.get(model)
                        if worker is None or not worker.is_alive():
                            self._start(requirement)
        except httpx.HTTPError as exc:
            if isinstance(exc, httpx.TransportError) and on_transport_failure is not None:
                on_transport_failure(exc)
            self._mark_unavailable(exc, budget=budget)
            return False
        except (StatusBudgetExhausted, PreparationError, ValueError, TypeError) as exc:
            self._mark_unavailable(exc, budget=budget)
            return False
        return True

    def _mark_unavailable(self, exc: Exception, *, budget: StatusBudget | None) -> None:
        if self.fallback is not None and not self.fallback.available.is_set():
            return  # Our own restart. The models it unloads are prepared again.
        detail = "Lemonade status is temporarily unavailable. Please retry."
        if budget is None:
            if isinstance(exc, httpx.HTTPError):
                detail = f"Lemonade disconnected: {exc}"
            else:
                detail = str(exc)
        with self._lock:
            for model, row in list(self._rows.items()):
                if row["status"] != "failed":
                    self._set(model, "unknown", detail)

    def _set(
        self, model: str, state: str, detail: str | None = None, *,
        generation: int | None = None, **extra: Any,
    ) -> None:
        with self._lock:
            if generation is not None and generation != self._generation.get(model, 0):
                return
            self._rows[model] = {
                "id": self.activity_id(model),
                "model": model, "status": state, "detail": detail,
                "percent": None, "bytes_downloaded": None, "bytes_total": None,
                "file": None, "file_index": None, "total_files": None,
                **extra,
            }

    def prepare(
        self,
        requirements: list[ModelRequirement],
        *,
        on_transport_failure: Callable[[httpx.TransportError], None] | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            refresh = any(
                self._rows.get(r.model, {}).get("status") == "ready" for r in requirements
            )
        if refresh:
            self.reconcile([])
        with self._lock:
            for requirement in requirements:
                model = requirement.model
                if self._requirements.get(model) != requirement:
                    self._generation[model] = self._generation.get(model, 0) + 1
                    self._requirements[model] = requirement
                    self._rows.pop(model, None)
                if model not in self._rows or self._rows[model]["status"] == "unknown":
                    self._start(requirement, on_transport_failure=on_transport_failure)
            return [dict(self._rows[r.model]) for r in requirements]

    def _start(
        self,
        requirement: ModelRequirement,
        *,
        retry: bool = False,
        on_transport_failure: Callable[[httpx.TransportError], None] | None = None,
    ) -> None:
        model = requirement.model
        worker = self._workers.get(model)
        if worker is not None and worker.is_alive():
            self._pending_restart[model] = self._pending_restart.get(model, False) or retry
            self._set(model, "loading", f"Waiting for {model}'s current preparation")
            return
        self._set(model, "loading", f"Checking {model}")
        generation = self._generation.get(model, 0)
        worker = threading.Thread(
            target=self._run,
            args=(requirement, generation, retry, on_transport_failure),
            daemon=True,
            name=f"model-prepare-{model}",
        )
        self._workers[model] = worker
        worker.start()

    def retry(self, model: str) -> list[dict[str, Any]]:
        with self._lock:
            requirement = self._requirements[model]
            row = self._rows[model]
            if row["status"] in {"failed", "unknown"}:
                self._start(requirement, retry=True)
            return [dict(self._rows[model])]

    def require(self, requirement: ModelRequirement) -> None:
        row = self.prepare([requirement])[0]
        if row["status"] != "ready":
            raise UpstreamError(
                "lemonade", 409,
                f"Waiting for {requirement.model}: {row['detail'] or row['status']}. "
                "See model activities for progress or Retry.",
            )

    def wait(
        self,
        requirement: ModelRequirement,
        *,
        timeout: float = 300.0,
        on_transport_failure: Callable[[httpx.TransportError], None] | None = None,
    ) -> None:
        """Background consumers share preparation without starting inference early."""
        self.prepare([requirement], on_transport_failure=on_transport_failure)
        deadline = time.monotonic() + timeout
        while not self._stop.is_set():
            row = next(r for r in self.snapshot() if r["model"] == requirement.model)
            if row["status"] == "ready":
                return
            if row["status"] in {"failed", "unknown"} or time.monotonic() >= deadline:
                raise UpstreamError(
                    "lemonade", 409,
                    f"{requirement.model}: {row['detail'] or row['status']}. "
                    "See model activities for progress or Retry.",
                )
            self._stop.wait(min(self.poll_interval, 0.1))
        raise UpstreamError("lemonade", 0, "Model preparation observer was closed.")

    def failed(self, model: str, detail: str, *, disconnected: bool = False) -> None:
        with self._lock:
            if model in self._rows:
                self._set(model, "unknown" if disconnected else "failed", detail)

    def _get(
        self, path: str, *, timeout: float = 30.0, budget: StatusBudget | None = None
    ) -> Any:
        if self._stop.is_set():
            raise PreparationError("Model preparation observer was closed.")
        url = f"{self.base_url}/api/v1/{path}"
        response = (
            budget.get(url, headers=self.headers, timeout=timeout)
            if budget is not None else httpx.get(url, headers=self.headers, timeout=timeout)
        )
        if response.status_code >= 400:
            raise PreparationError(f"Lemonade {path}: {response.status_code} {response.text[:400]}")
        payload = response.json()
        if path == "downloads":
            rows = payload
        elif isinstance(payload, dict):
            rows = (
                payload.get("data") if path.startswith("models")
                else payload.get("all_models_loaded", []) if path == "health"
                else []
            )
        else:
            raise PreparationError(f"Lemonade {path} returned an invalid object.")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise PreparationError(f"Lemonade {path} returned an invalid model/job list.")
        return payload

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if self._stop.is_set():
            raise PreparationError("Model preparation observer was closed.")
        response = httpx.post(
            f"{self.base_url}/api/v1/{path}", json=body, headers=self.headers,
            timeout=300.0 if path == "load" else 60.0,
        )
        failure = DownloadFailed if path == "pull" else PreparationError
        if response.status_code >= 400:
            raise failure(f"Lemonade {path}: {response.status_code} {response.text[:400]}")
        payload: dict[str, Any] = response.json()
        if not isinstance(payload, dict):
            raise PreparationError(f"Lemonade {path} returned an invalid object.")
        if payload.get("status") in {"error", "failed"} or payload.get("error"):
            error = payload.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            raise failure(str(message or payload.get("message") or payload))
        return payload

    def _progress(
        self, model: str, job: dict[str, Any], *, generation: int | None = None
    ) -> None:
        total = job.get("total_download_size") or job.get("bytes_total")
        if not isinstance(total, (int, float)) or not isfinite(total) or total <= 0:
            total = None
        percent = job.get("percent")
        self._set(
            model, "downloading", generation=generation,
            percent=(
                float(percent)
                if isinstance(percent, (float, int)) and isfinite(percent) and total
                else None
            ),
            bytes_downloaded=job.get("overall_bytes_downloaded",
                                     job.get("cumulative_bytes_downloaded")),
            bytes_total=total,
            file=job.get("file"),
            file_index=job.get("file_index"),
            total_files=job.get("total_files"),
        )

    @staticmethod
    def _loaded(requirement: ModelRequirement, health: dict[str, Any]) -> bool:
        for row in health.get("all_models_loaded") or []:
            if (
                row.get("model_name") == requirement.model
                and row.get("loaded") is True
                and row.get("backend_alive") is True
                and row.get("backend_health") in {"ready", "busy"}
            ):
                options = row.get("recipe_options") or {}
                for key, wanted in requirement.load_options.items():
                    actual = options.get(key)
                    if key == "ctx_size":
                        if not isinstance(actual, int) or actual < wanted:
                            return False
                    elif key == "llamacpp_args":
                        # Lemonade reports ours with its own arguments appended.
                        if str(wanted) not in str(actual):
                            return False
                    elif key != "save_options" and actual != wanted:
                        return False
                return True
        return False

    def _check_resource(
        self, requirement: ModelRequirement, rows: list[dict[str, Any]],
        health: dict[str, Any] | None = None,
    ) -> None:
        """Never implicitly load an NPU recipe that can evict another consumer."""
        row = next(r for r in rows if r.get("id") == requirement.model)
        recipe = row.get("recipe")
        if recipe in {"flm", "ryzenai-llm"}:
            health = health if health is not None else self._get("health")
            for resident in health.get("all_models_loaded") or []:
                options = resident.get("recipe_options") or {}
                npu = resident.get("recipe") in {"flm", "ryzenai-llm"} or (
                    resident.get("recipe") == "whispercpp"
                    and (
                        options.get("whispercpp_backend") == "npu"
                        or resident.get("device") in {"npu", "amd_npu"}
                    )
                )
                if (
                    npu and resident.get("loaded") is True
                    and resident.get("backend_alive") is not False
                    and resident.get("model_name") != requirement.model
                ):
                    raise PreparationError(
                        f"Loading {requirement.model} on {recipe} would evict "
                        f"{resident.get('model_name')} from its exclusive NPU slot. "
                        "Finish that consumer or choose a compatible GPU/CPU assignment."
                    )
        if recipe == "whispercpp" and (
            requirement.load_options.get("whispercpp_backend") not in WHISPERCPP_BACKENDS
        ):
            raise PreparationError("Speech preparation requires an explicit GPU/CPU backend.")
        if requirement.label == "embedding" and recipe not in {"llamacpp", "flm"}:
            raise PreparationError(
                f"{requirement.model}'s {recipe} recipe cannot serve embeddings."
            )

    def _load(
        self, requirement: ModelRequirement, rows: list[dict[str, Any]], generation: int
    ) -> None:
        model = requirement.model
        if self._loaded(requirement, self._get("health")):
            self._set(model, "ready", generation=generation)
            return
        with self._load_lock:
            with self._lock:
                if self._stop.is_set() or generation != self._generation.get(model, 0):
                    return
            health = self._get("health")
            if not self._loaded(requirement, health):
                self._check_resource(requirement, rows, health)
                self._set(model, "loading", f"Loading {model}", generation=generation)
                result = self._post("load", {"model_name": model, **requirement.load_options})
                if result.get("status") != "success":
                    raise PreparationError(f"Lemonade did not confirm loading {model}: {result}")
                if not self._loaded(requirement, self._get("health")):
                    raise PreparationError(
                        f"Lemonade accepted the load but {model}'s backend is not ready. Retry."
                    )
            self._set(model, "ready", generation=generation)

    def _supplied(self, requirement: ModelRequirement, generation: int) -> bool:
        """Fetch what Lemonade could not. False when it lacked nothing, or can't be."""
        if self.fallback is None or requirement.cloud:
            return False
        model = requirement.model

        def progress(file: str, done: int, total: int) -> None:
            self._set(
                model, "downloading", generation=generation, file=file,
                bytes_downloaded=done, bytes_total=total or None,
                percent=100 * done / total if total else None,
            )

        try:
            supplied = self.fallback.supply(
                model, requirement.load_options.get("whispercpp_backend"), progress
            )
        except FAILURES as exc:
            raise PreparationError(f"Could not download {model}: {exc}") from exc
        if supplied:
            with self._lock:
                # The restart unloaded these, and a failed load makes Lemonade evict
                # every other model before that.
                for other, row in list(self._rows.items()):
                    needed = self._requirements[other]
                    if row["status"] in {"ready", "unknown"} and not needed.cloud:
                        self._start(needed)
        return supplied

    def _prepare(self, requirement: ModelRequirement, generation: int, retry: bool) -> None:
        model = requirement.model
        pulled = False
        observed_job = False
        deadline = time.monotonic() + 1800
        while not self._stop.is_set():
            with self._lock:
                if generation != self._generation.get(model, 0):
                    return
            if time.monotonic() >= deadline:
                raise PreparationError(
                    f"Timed out preparing {model}. Check Lemonade and Retry."
                )
            jobs = self._get("downloads")
            if not isinstance(jobs, list):
                raise PreparationError("Lemonade returned an invalid download list.")
            job = next((j for j in jobs if j.get("model_name") == model), None)
            rows = (self._get("models?show_all=true") or {}).get("data") or []
            row = next((r for r in rows if r.get("id") == model), None)
            if row is None:
                raise PreparationError(
                    f"{model} is absent from the Lemonade catalogue. "
                    "Check its configured assignment/provider registration; "
                    "no replacement was selected."
                )
            labels = set(row.get("labels") or [])
            if requirement.label == "embedding" and "embeddings" in labels:
                labels.add("embedding")
            if requirement.label not in labels:
                raise PreparationError(f"{model} has no {requirement.label} capability.")
            cloud = row.get("recipe") == "cloud" or bool(row.get("cloud_provider"))
            if requirement.non_thinking:
                cleanup_parameters(model, local=not cloud, recipe=str(row.get("recipe")))
            if cloud != requirement.cloud:
                raise PreparationError(
                    f"{model}'s catalogue placement differs from its assignment."
                )
            if cloud:
                cloud_info = (self._get("system-info") or {}).get("cloud") or {}
                if not isinstance(cloud_info, dict):
                    raise PreparationError(
                        "Lemonade returned invalid cloud provider information."
                    )
                providers = cloud_info.get("providers") or []
                if isinstance(providers, dict):
                    providers = [dict(value, name=name) for name, value in providers.items()]
                if not isinstance(providers, list) or not all(
                    isinstance(p, dict) for p in providers
                ):
                    raise PreparationError("Lemonade returned an invalid cloud provider list.")
                provider: dict[str, Any] = next(
                    (p for p in providers if p.get("name") == row.get("cloud_provider")), {}
                )
                if provider.get("wire_format") != "openai":
                    raise PreparationError(
                        f"{model}'s provider is unavailable or not OpenAI-wire. "
                        "Check its registration/key; no local download was started."
                    )
                self._set(model, "ready", generation=generation)
                return
            if row.get("recipe") == "collection.router":
                raise PreparationError(
                    "Legacy router collections cannot serve model prerequisites."
                )
            if job:
                observed_job = True
                state = str(job.get("status") or "").lower()
                if state in {"failed", "error", "cancelled", "canceled"} or job.get("error"):
                    if not retry:
                        cancelled = state in {"cancelled", "canceled"}
                        raise (PreparationError if cancelled else DownloadFailed)(
                            str(job.get("error") or job.get("message") or state)
                        )
                    if not row.get("downloaded"):
                        self._check_resource(requirement, rows)
                        job = self._post("pull", {
                            "model_name": model, "stream": True, "subscribe": False,
                        })
                        pulled = True
                        observed_job = False
                        retry = False
                        self._progress(model, job, generation=generation)
                        self._stop.wait(self.poll_interval)
                        continue
                    job = {}
                    state = "completed"
                if not job.get("complete") and state not in {
                    "complete", "completed", "success"
                }:
                    self._progress(model, job, generation=generation)
                    self._stop.wait(self.poll_interval)
                    continue
            if not row.get("downloaded"):
                self._check_resource(requirement, rows)
                if observed_job:
                    raise DownloadFailed(
                        f"{model}'s download ended without installed files. Retry."
                    )
                if not pulled:
                    job = self._post("pull", {
                        "model_name": model, "stream": True, "subscribe": False,
                    })
                    pulled = True
                    self._progress(model, job, generation=generation)
                self._stop.wait(self.poll_interval)
                continue
            if self.fallback is not None and self.fallback.missing_backend(
                row, requirement.load_options.get("whispercpp_backend"), self._get("system-info")
            ):
                raise DownloadFailed(f"The {row.get('recipe')} backend is not installed.")
            self._load(requirement, rows, generation)
            return

    def _run(
        self,
        requirement: ModelRequirement,
        generation: int,
        retry: bool = False,
        on_transport_failure: Callable[[httpx.TransportError], None] | None = None,
    ) -> None:
        model = requirement.model
        supplied = False
        try:
            while True:
                restarts = self.fallback.restarts if self.fallback else 0
                try:
                    self._prepare(requirement, generation, retry)
                    return
                except httpx.TransportError:
                    # Another model's fallback restarted Lemonade under this one.
                    if self.fallback is None or self.fallback.restarts == restarts:
                        raise
                    self.fallback.available.wait(timeout=120)
                except PreparationError as exc:
                    if self.fallback is not None and self.fallback.restarts != restarts:
                        # Lemonade reports a load it had to abandon as an error.
                        self.fallback.available.wait(timeout=120)
                        continue
                    if not isinstance(exc, DownloadFailed):
                        raise
                    if supplied or not self._supplied(requirement, generation):
                        raise
                    supplied = True
                retry = False
        except httpx.HTTPError as exc:
            if isinstance(exc, httpx.TransportError) and on_transport_failure is not None:
                on_transport_failure(exc)
            self._set(model, "unknown", f"Lemonade disconnected: {exc}", generation=generation)
        except (PreparationError, ValueError, TypeError, AssignmentRejected) as exc:
            self._set(model, "failed", str(exc), generation=generation)
        finally:
            with self._lock:
                if self._workers.get(model) is threading.current_thread():
                    self._workers.pop(model, None)
                    restart = self._pending_restart.pop(model, None)
                    if (
                        not self._stop.is_set()
                        and (
                            generation != self._generation.get(model, 0)
                            or (restart is not None and self._rows[model]["status"] != "ready")
                        )
                    ):
                        self._start(self._requirements[model], retry=bool(restart))


_MANAGERS: dict[str, ModelActivities] = {}
_MANAGERS_LOCK = threading.Lock()


def activities_for(base_url: str, *, api_key: str | None = None) -> ModelActivities:
    with _MANAGERS_LOCK:
        key = base_url.rstrip("/")
        if key not in _MANAGERS:
            _MANAGERS[key] = ModelActivities(key, api_key=api_key)
        return _MANAGERS[key]


def existing_activities(base_url: str) -> ModelActivities | None:
    with _MANAGERS_LOCK:
        return _MANAGERS.get(base_url.rstrip("/"))


def restarting_activities() -> list[dict[str, Any]] | None:
    """Progress to report while our fallback restarts Lemonade, else None."""
    with _MANAGERS_LOCK:
        for manager in _MANAGERS.values():
            if manager.fallback is not None and not manager.fallback.available.is_set():
                return manager.snapshot()
    return None


def forget_activities() -> None:
    """Release process-local observers (tests and orderly application shutdown)."""
    with _MANAGERS_LOCK:
        for manager in _MANAGERS.values():
            manager.close()
        _MANAGERS.clear()
