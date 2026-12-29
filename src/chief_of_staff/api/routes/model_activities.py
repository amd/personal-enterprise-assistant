# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Authenticated access to configured model prerequisites, not an installer."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from ...auth.secrets import SecretStore
from ...config import ModelSpec, Settings, Tag
from ...errors import AssignmentRejected, CosError
from ...models.activities import (
    ModelActivities,
    ModelRequirement,
    activities_for,
    embedding_requirement,
    job_requirement,
    restarting_activities,
)
from ...models.catalogue import CatalogueReader, target_of
from ...models.lemonade import StatusBudget
from ..deps import Config, _lemonade_endpoint, lemonade_base_url
from ..schemas import ModelActivitySnapshot, ModelPrepareRequest, ModelPrepareResponse

router = APIRouter(prefix="/model-activities", tags=["model-activities"])


def _purpose_tags(purpose: str) -> list[Tag]:
    if purpose == "chat":
        return [Tag.CHAT]
    if purpose == "pipeline":
        return [tag for tag in Tag if tag not in {Tag.CHAT, Tag.DICTATE}]
    return []


def ensure_purpose_ready(
    settings: Settings, purpose: str, base_url: str,
    *, read_catalogue: CatalogueReader | None = None,
) -> dict[Tag, ModelSpec]:
    """Check selected routes before an explicit request starts model preparation."""
    from ...models.profile_routing import ensure_ready

    key = SecretStore().get("lemonade.api_key")
    try:
        return {
            tag: ensure_ready(
                settings.models, tag, base_url, api_key=key, read_catalogue=read_catalogue,
            )
            for tag in _purpose_tags(purpose)
        }
    except AssignmentRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    except CosError as exc:
        raise HTTPException(502, str(exc)) from exc


def requirements(settings: Settings, purpose: str) -> list[ModelRequirement]:
    result: list[ModelRequirement] = []
    if purpose == "voice":
        return [ModelRequirement(
            settings.voice.asr_model, "transcription",
            load_options={"whispercpp_backend": settings.voice.whispercpp_backend,
                          "save_options": True},
        )]
    for tag in _purpose_tags(purpose):
        spec = settings.models.assignments[tag]
        result.append(job_requirement(
            target_of(settings.models, spec), spec, settings.models.assignments[Tag.CHAT],
            tag, settings.lemonade.chat_context_size,
        ))
    if purpose in {"embedding", "pipeline"}:
        result.append(embedding_requirement(settings.models.embedding_model))
    return list({r.model: r for r in result}.values())


def coordinator(base_url: str) -> ModelActivities:
    return activities_for(base_url, api_key=SecretStore().get("lemonade.api_key"))


def grouped_requirements(
    settings: Settings, purpose: str, base_url: str,
    *, specs: dict[Tag, ModelSpec] | None = None,
) -> dict[str, list[ModelRequirement]]:
    result: dict[str, list[ModelRequirement]] = {}
    if purpose == "voice":
        return {base_url: requirements(settings, purpose)}
    assignments = specs if specs is not None else settings.models.assignments
    for tag in _purpose_tags(purpose):
        spec = assignments[tag]
        result.setdefault(spec.host or base_url, []).append(job_requirement(
            target_of(settings.models, spec), spec,
            assignments.get(Tag.CHAT, settings.models.assignments[Tag.CHAT]),
            tag, settings.lemonade.chat_context_size,
        ))
    if purpose in {"embedding", "pipeline"}:
        result.setdefault(settings.models.embedding_host or base_url, []).append(
            embedding_requirement(settings.models.embedding_model)
        )
    for host, required in result.items():
        result[host] = list({r.model: r for r in required}.values())
    return result


def response(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"activities": rows, "ready": all(row["status"] == "ready" for row in rows)}


def _status_groups(settings: Settings, base_url: str) -> dict[str, list[ModelRequirement]]:
    groups: dict[str, list[ModelRequirement]] = {}
    for purpose in ("voice", "chat", "pipeline", "embedding"):
        for host, required in grouped_requirements(settings, purpose, base_url).items():
            groups.setdefault(host, []).extend(required)
    return groups


@router.get("", response_model=ModelActivitySnapshot)
def snapshot(settings: Config) -> dict[str, Any]:
    from ...models.lemonade import endpoint_resolver
    from ...sidecar import recover_endpoint

    restarting = restarting_activities()
    if restarting is not None:
        return {"activities": restarting}
    budget = StatusBudget()
    endpoint = _lemonade_endpoint(settings, budget=budget)
    base_url = endpoint.base_url
    groups = _status_groups(settings, base_url)

    def read_default(
        host: str, required: list[ModelRequirement],
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        disconnected = False

        def remember_disconnect(_: object) -> None:
            nonlocal disconnected
            disconnected = True

        manager = coordinator(host)
        available = manager.reconcile(
            required, budget=budget, on_transport_failure=remember_disconnect,
        )
        return manager.snapshot(), available, disconnected

    rows, available, disconnected = read_default(base_url, groups.pop(base_url))
    unavailable = not available
    if disconnected:
        recovered = recover_endpoint(settings, endpoint, budget=budget)
        if recovered is not None:
            groups = _status_groups(settings, recovered.base_url)
            required = groups.pop(recovered.base_url)
            replacement_rows, available, disconnected = read_default(recovered.base_url, required)
            if disconnected:
                endpoint_resolver.invalidate(recovered)
            # Keep status for assignments explicitly pinned to the failed host.
            pinned = {requirement.model for requirement in groups.pop(base_url, [])}
            rows = replacement_rows + [row for row in rows if row["model"] in pinned]
            unavailable = bool(pinned) or not available

    for host, required in groups.items():
        manager = coordinator(host)
        if not manager.reconcile(required, budget=budget):
            unavailable = True
        rows.extend(manager.snapshot())

    if unavailable and not rows:
        raise HTTPException(503, "Model status is unavailable. Check Lemonade and retry.")
    return {"activities": rows}


@router.post("/prepare", response_model=ModelPrepareResponse)
def prepare(
    body: ModelPrepareRequest, settings: Config,
    base_url: Annotated[str, Depends(lemonade_base_url)],
) -> dict[str, Any]:
    specs = ensure_purpose_ready(settings, body.purpose, base_url)
    rows = []
    for host, required in grouped_requirements(
        settings, body.purpose, base_url, specs=specs,
    ).items():
        rows.extend(coordinator(host).prepare(required))
    return response(rows)


@router.post("/{activity_id:path}/retry", response_model=ModelPrepareResponse)
def retry(
    activity_id: str, settings: Config,
    base_url: Annotated[str, Depends(lemonade_base_url)],
) -> dict[str, Any]:
    for purpose in ("voice", "chat", "pipeline", "embedding"):
        for host, required in grouped_requirements(settings, purpose, base_url).items():
            manager = coordinator(host)
            for requirement in required:
                if manager.activity_id(requirement.model) == activity_id:
                    specs = ensure_purpose_ready(settings, purpose, base_url)
                    verified = grouped_requirements(settings, purpose, base_url, specs=specs)
                    for current in verified.get(host, []):
                        if manager.activity_id(current.model) == activity_id:
                            manager.prepare([current])
                            return response(manager.retry(current.model))
                    raise HTTPException(409, "The routing selection changed. Retry preparation.")
    raise HTTPException(404, "No configured model activity has that id.")
