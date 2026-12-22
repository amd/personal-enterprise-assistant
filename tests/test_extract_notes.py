# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from chief_of_staff.briefing.extract import build_prompt, parse_candidates
from chief_of_staff.connectors.base import Item


def test_note_drafts_require_real_source_and_closed_scope_and_topic():
    valid = {
        "scope": "task",
        "topic": "deadline",
        "content": "Thursday",
        "source_item_key": "mail:1",
    }
    payload = [
        {
            "intent": "do",
            "title": "Prepare release",
            "notes": [
                valid,
                dict(valid, source_item_key="invented"),
                dict(valid, scope="personal"),
                dict(valid, topic="anything"),
                dict(valid, content="x" * 1201),
                dict(valid, scope="project", topic="decision", content="Use stable builds"),
            ],
        }
    ]
    [candidate] = parse_candidates(payload, "cluster", ("mail:1",))
    assert [(n.scope, n.topic, n.item_key) for n in candidate.notes] == [
        ("task", "deadline", "mail:1"),
        ("project", "decision", "mail:1"),
    ]
    assert candidate.cluster_key == "cluster"


def test_prompt_exposes_source_identity_and_existing_notes():
    item = Item(source="mail", kind="message", external_id="1", title="Release")
    prompt = build_prompt("cluster", [item], existing_notes="Existing decision")
    assert f"Item ID: {item.item_key}" in prompt
    assert "Existing decision" in prompt
    assert "Keep compatible known facts" in prompt
