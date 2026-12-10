# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The same supported cleanup configuration at assignment and inference."""

from __future__ import annotations

from typing import Any

from ..errors import AssignmentRejected


def cleanup_parameters(
    model: str, *, local: bool, recipe: str = "llamacpp"
) -> dict[str, Any]:
    if local and recipe == "llamacpp":
        if model.startswith("Gemma-3-"):
            return {}
        if model.startswith("Qwen3-"):
            if "Instruct-2507" in model:
                return {}
            return {"chat_template_kwargs": {"enable_thinking": False}}
    raise AssignmentRejected(
        f"{model} has no supported local dictation no-thinking configuration. "
        "Choose a supported instruction-only cleanup model."
    )
