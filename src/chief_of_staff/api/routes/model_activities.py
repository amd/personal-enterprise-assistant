# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Authenticated access to configured model prerequisites, not an installer."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from ...auth.secrets import SecretStore
from ...config import Settings, Tag
from ...models.activities import ModelActivities, ModelRequirement, activities_for, job_requirement
from ...models.catalogue import target_of
from ...models.lemonade import StatusBudget
from ..deps import Config, _lemonade_base_url, lemonade_base_url
from ..schemas import ModelActivitySnapshot, ModelPrepareRequest, ModelPrepareResponse

router = APIRouter(prefix="/model-activities", tags=["model-activities"])


def requirements(settings: Settings, purpose: str) -> list[ModelRequirement]:
    result: list[ModelRequirement] = []
    if purpose == "voice":
        result.append(ModelRequirement(
            settings.voice.asr_model, "transcription",
            load_options={"whispercpp_backend": settings.voice.whispercpp_backend,
                          "save_options": True},
        ))
        tags = [Tag.DICTATE]
    elif purpose == "chat":
        tags = [Tag.CHAT]
    elif purpose == "pipeline":
        tags = [tag for tag in Tag if tag not in {Tag.CHAT, Tag.DICTATE}]
    else:
        tags = []
    for tag in tags:
        spec = settings.models.assignments[tag]
        result.append(job_requirement(
            target_of(settings.models, spec), spec, settings.models.assignments[Tag.CHAT],
            tag, settings.lemonade.chat_context_size,
        ))
    if purpose in {"embedding", "pipeline"}:
        result.append(ModelRequirement(settings.models.embedding_model, "embedding"))
    return list({r.model: r for r in result}.values())


def coordinator(base_url: str) -> ModelActivities:
    return activities_for(base_url, api_key=SecretStore().get("lemonade.api_key"))


def grouped_requirements(
    settings: Settings, purpose: str, base_url: str
) -> dict[str, list[ModelRequirement]]:
    result: dict[str, list[ModelRequirement]] = {}
    if purpose == "voice":
        result.setdefault(base_url, []).append(requirements(settings, "voice")[0])
        tags = [Tag.DICTATE]
    elif purpose == "chat":
        tags = [Tag.CHAT]
    elif purpose == "pipeline":
        tags = [tag for tag in Tag if tag not in {Tag.CHAT, Tag.DICTATE}]
    else:
        tags = []
    for tag in tags:
        spec = settings.models.assignments[tag]
        result.setdefault(spec.host or base_url, []).append(job_requirement(
            target_of(settings.models, spec), spec, settings.models.assignments[Tag.CHAT],
            tag, settings.lemonade.chat_context_size,
        ))
    if purpose in {"embedding", "pipeline"}:
        result.setdefault(settings.models.embedding_host or base_url, []).append(
            ModelRequirement(settings.models.embedding_model, "embedding")
        )
    for host, required in result.items():
        result[host] = list({r.model: r for r in required}.values())
    return result


def response(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"activities": rows, "ready": all(row["status"] == "ready" for row in rows)}


@router.get("", response_model=ModelActivitySnapshot)
def snapshot(settings: Config) -> dict[str, Any]:
    budget = StatusBudget()
    base_url = _lemonade_base_url(budget=budget)
    groups: dict[str, list[ModelRequirement]] = {}
    for purpose in ("voice", "chat", "pipeline", "embedding"):
        for host, required in grouped_requirements(settings, purpose, base_url).items():
            groups.setdefault(host, []).extend(required)
    rows = []
    unavailable = False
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
    rows = []
    for host, required in grouped_requirements(settings, body.purpose, base_url).items():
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
                    manager.prepare([requirement])
                    return response(manager.retry(requirement.model))
    raise HTTPException(404, "No configured model activity has that id.")
