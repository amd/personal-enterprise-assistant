# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The user's projects, over HTTP.

Thin on purpose: every rule (the reserved "Unfiled", the protected
Administrative, unique names) lives in ``storage.projects_repo`` so no caller
can get around it. This module only maps its refusals onto status codes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status

from ...storage.db import transaction
from ...storage.projects_repo import (
    Project,
    ProjectCodeError,
    ProjectError,
    ProjectNameError,
    ProjectNotFound,
    ProjectOrderError,
    ProjectProtected,
    ProjectsRepo,
)
from ..deps import Db
from ..schemas import (
    ProjectCreate,
    ProjectDeleteResponse,
    ProjectReorder,
    ProjectRow,
    ProjectsResponse,
    ProjectUpdate,
)

router = APIRouter(prefix="/projects", tags=["projects"])


def _http_error(exc: ProjectError) -> HTTPException:
    code = status.HTTP_500_INTERNAL_SERVER_ERROR
    if isinstance(exc, (ProjectNameError, ProjectOrderError, ProjectCodeError)):
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif isinstance(exc, ProjectProtected):
        code = status.HTTP_409_CONFLICT
    elif isinstance(exc, ProjectNotFound):
        code = status.HTTP_404_NOT_FOUND
    return HTTPException(code, str(exc))


def _row(project: Project, open_count: int) -> dict[str, Any]:
    return {
        "project_key": project.project_key,
        "name": project.name,
        "code": project.code,
        "handle": project.handle,
        "instructions": project.instructions,
        "is_default": project.is_default,
        "position": project.position,
        "open_task_count": open_count,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
    }


def _with_count(repo: ProjectsRepo, project: Project) -> dict[str, Any]:
    per_project, _ = repo.open_task_counts()
    return _row(project, per_project.get(project.project_key, 0))


@router.get("", response_model=ProjectsResponse)
def list_projects(conn: Db) -> dict[str, Any]:
    """Every project in precedence order -- the user's, then Administrative --
    with how many open tasks each holds."""
    return _listing(ProjectsRepo(conn))


def _listing(repo: ProjectsRepo) -> dict[str, Any]:
    per_project, other = repo.open_task_counts()
    return {
        "projects": [_row(p, per_project.get(p.project_key, 0)) for p in repo.list_all()],
        "other_open_task_count": other,
    }


@router.post("", response_model=ProjectRow)
def create_project(body: ProjectCreate, conn: Db) -> dict[str, Any]:
    repo = ProjectsRepo(conn)
    try:
        with transaction(conn):
            project = repo.create(body.name, body.instructions, body.code)
    except ProjectError as exc:
        raise _http_error(exc) from exc
    return _with_count(repo, project)


# POST, and a fixed second segment no project route uses with POST, so a
# project whose key happens to be "reorder" can never be shadowed by it.
@router.post("/reorder", response_model=ProjectsResponse)
def reorder_projects(body: ProjectReorder, conn: Db) -> dict[str, Any]:
    """Set which project wins when an item fits more than one: highest first.

    Lists every user project exactly once (422 otherwise); Administrative always
    ranks last and is not listed. The next sync re-checks every unlocked task.
    """
    repo = ProjectsRepo(conn)
    try:
        with transaction(conn):
            repo.reorder(body.project_keys)
    except ProjectError as exc:
        raise _http_error(exc) from exc
    return _listing(repo)


@router.put("/{project_key}", response_model=ProjectRow)
def update_project(project_key: str, body: ProjectUpdate, conn: Db) -> dict[str, Any]:
    repo = ProjectsRepo(conn)
    try:
        with transaction(conn):
            project = repo.update(project_key, body.name, body.instructions, body.code)
    except ProjectError as exc:
        raise _http_error(exc) from exc
    return _with_count(repo, project)


@router.post("/{project_key}/delete", response_model=ProjectDeleteResponse)
def delete_project(project_key: str, conn: Db) -> dict[str, Any]:
    """Delete a project. Its tasks go back to no project and the model re-assigns them."""
    repo = ProjectsRepo(conn)
    try:
        with transaction(conn):
            affected = repo.delete(project_key)
    except ProjectError as exc:
        raise _http_error(exc) from exc
    return {"project_key": project_key, "tasks_affected": affected}
