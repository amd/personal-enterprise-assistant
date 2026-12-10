# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One public query per Gateway request, with replayable conversation evidence.

No chat history or local source material is automatically attached. Search is
always available and uses the verified Gateway model without user configuration.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from ..events import emit
from ..storage.chat_sessions_repo import ChatSessionsRepo
from ..storage.db import guard
from ..storage.token_usage_repo import TokenUsageRepo
from ..time_utils import isoformat, utc_now
from . import gateway


def history(conn: sqlite3.Connection, thread_id: str) -> list[dict[str, Any]]:
    with guard(conn):
        rows = conn.execute(
            "SELECT * FROM web_search_results WHERE thread_id=? ORDER BY created_at, id",
            (thread_id,),
        ).fetchall()
    return [
        {"id": row["id"], "thread_id": row["thread_id"], "query": row["query"],
         "created_at": row["created_at"], "result": json.loads(row["result_json"])}
        for row in rows
    ]


def execute(conn: sqlite3.Connection, thread_id: str, query: str) -> dict[str, Any]:
    """Submit only this bounded query. No retries or conversation enrichment."""
    if not query.strip() or len(query) > 2000 or any(ord(c) < 32 for c in query):
        raise ValueError("Enter a public search query of 1 to 2,000 characters on one line.")
    with guard(conn):
        if ChatSessionsRepo(conn).get(thread_id) is None:
            raise ValueError("Chat was deleted or does not exist.")
    record: dict[str, Any] = {
        "id": f"web-{uuid.uuid4().hex}", "thread_id": thread_id, "query": query,
        "created_at": isoformat(utc_now()),
    }
    emit("web_search.started", provider="amd-gateway", thread_id=thread_id)
    result = gateway.search(query, model=gateway.DEFAULT_MODEL)
    record["result"] = result
    with guard(conn):
        usage = result.get("usage") or {}
        if usage:
            TokenUsageRepo(conn).record(
                "web_search", "cloud", thread_id=thread_id,
                route_to=str(result.get("model") or gateway.DEFAULT_MODEL),
                input_tokens=int(usage.get("input_tokens") or 0),
                cached_input_tokens=int(usage.get("cached_input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
            )
        # A deleted chat must stay deleted even if a request was in flight.
        # Usage is still charged, without retaining the deleted evidence.
        try:
            conn.execute(
                "INSERT INTO web_search_results (id,thread_id,query,created_at,result_json) "
                "VALUES (?,?,?,?,?)",
                (record["id"], thread_id, query, record["created_at"], json.dumps(result)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Chat was deleted while searching.") from exc
    # Query text and provider bodies remain in local conversation evidence only.
    emit("web_search.finished", provider="amd-gateway", outcome=result["status"],
         result_count=len(result.get("citations") or []))
    return record
