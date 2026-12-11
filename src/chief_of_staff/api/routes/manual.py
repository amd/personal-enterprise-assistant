# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Read the user manual on demand, off the API event loop."""

from fastapi import APIRouter, HTTPException, Request

from ...manual import Manual, load_manual

router = APIRouter()


@router.get("/manual")
def get_manual(request: Request) -> Manual:
    try:
        return load_manual(request.app.state.settings.data_dir)
    except (ValueError, OSError) as exc:
        detail = "The manual is unavailable. Check your network connection and try again."
        raise HTTPException(503, detail) from exc
