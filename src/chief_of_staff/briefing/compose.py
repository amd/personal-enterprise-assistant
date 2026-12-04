# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Composing the morning narrative.

The briefing is prose over facts that are already settled. Every task named
here was extracted, keyed and ranked before this module ran, so the model's
only job is to read the list back in a way a person can absorb over coffee.

That ordering matters. Asking a model to decide *and* narrate in one pass
produces a briefing whose claims cannot be traced to anything -- and the PRD
requires the opposite: a chat that explains a priority by citing evidence.

``compose_deterministic`` is the floor, not a stub. When the cloud is
unreachable or the budget is spent, the briefing still arrives; it reads like a
report rather than a colleague, and it is never wrong.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_TASKS_IN_PROMPT = 12
NARRATIVE_CHARS = 2_000

SYSTEM = (
    "You write a short morning briefing for a busy engineering leader. "
    "Two or three short paragraphs, plain prose, no headings, no bullet lists. "
    "Name the few things that genuinely matter and say why. "
    "Never invent a task, a name, a number or a deadline that is not given; "
    "if the list is short, say so rather than padding it."
)


@dataclass(frozen=True, slots=True)
class BriefingInput:
    """Everything the narrative may refer to. Nothing else is in scope."""

    tasks: list[dict[str, Any]]
    failed_sources: tuple[str, ...] = ()
    digest: list[dict[str, Any]] | None = None
    window_hours: int = 24


def build_compose_prompt(data: BriefingInput) -> str:
    lines = [
        f"Covering the last {data.window_hours} hours.",
        "",
        "Open tasks, highest priority first:",
    ]
    if not data.tasks:
        lines.append("  (none)")
    for task in data.tasks[:MAX_TASKS_IN_PROMPT]:
        lines.append(
            f"  - [{task.get('priority', 0)}] {task.get('intent', '')}: {task.get('title', '')}"
        )
        if reason := task.get("rank_rationale"):
            lines.append(f"      {str(reason)[:160]}")

    if data.digest:
        lines += ["", "Industry news (context only, not tasks):"]
        lines += [f"  - {story.get('title', '')}" for story in data.digest[:5]]

    if data.failed_sources:
        lines += [
            "",
            "These sources failed and may be missing work: "
            + ", ".join(data.failed_sources),
            "Mention this briefly so the user knows the picture is incomplete.",
        ]
    return "\n".join(lines)


def compose_deterministic(data: BriefingInput) -> str:
    """A briefing with no model involved.

    Deliberately plain. It exists so that a cloud outage costs the user prose,
    not their morning.
    """
    if not data.tasks:
        body = f"Nothing needs your attention from the last {data.window_hours} hours."
    else:
        top = data.tasks[0]
        others = len(data.tasks) - 1
        body = (
            f"{len(data.tasks)} open task"
            f"{'s' if len(data.tasks) != 1 else ''} from the last "
            f"{data.window_hours} hours. Highest priority: {top.get('title', '')}"
        )
        if others > 0:
            body += f", plus {others} other{'s' if others != 1 else ''}."
        else:
            body += "."

    if data.failed_sources:
        body += (
            f" Note that {', '.join(data.failed_sources)} failed to fetch, "
            "so this may be incomplete."
        )
    return body
