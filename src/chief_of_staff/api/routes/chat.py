# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The conversation, over HTTP.

Thin on purpose: ``Conversation`` owns the turn, the tool loop and the thread
identity, and ``POST /chat`` only carries the message in and the reply out. The
proposals in the response are read back from the store rather than taken from
the model's account of what it did -- what the user will be asked to approve is
the row.

The ``/chat/sessions`` routes are the *list* of conversations, and they are
carefully not the transcript's owner. A session row holds a title and an
ordering; every message is in the LangGraph checkpointer, keyed by the same
``thread_id``. That split is why reopening a chat does not need a model -- see
``agent/transcript.py`` -- and it is why deleting a session has to reach into
two databases explicitly rather than relying on a cascade that cannot exist
across files.

**An unknown ``thread_id`` is listed, not refused.** ``cos chat`` drives
``Conversation`` directly and never touches this table, so a thread arriving
here for the first time is a normal event; 404ing it would hide the CLI's
conversations from the UI while the checkpointer happily holds their history.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, status

from ...calendar.gate import describe
from ...errors import CosError
from ..deps import Config, Db, conversation_dep
from ..schemas import (
    ChatReply,
    ChatRetention,
    ChatSession,
    ChatSessionDeleted,
    ChatSessionDetail,
)

router = APIRouter(tags=["chat"])


def _session(session: Any) -> dict[str, Any]:
    return {
        "thread_id": session.thread_id,
        "title": session.title,
        "title_locked": session.title_locked,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "task_key": session.task_key,
    }


def _proposal(proposal: Any, settings: Any) -> dict[str, Any]:
    return {
        "proposal_id": proposal.proposal_id,
        "action": proposal.tool_name.removeprefix("propose_"),
        "preview": proposal.preview,
        "text": describe(
            proposal, ttl_hours=settings.approval_ttl_hours, tz=settings.timezone
        ),
    }


@router.post("/chat", response_model=ChatReply)
def ask(
    settings: Config,
    conn: Db,
    conversation: Annotated[Any, Depends(conversation_dep)],
    message: Annotated[str, Body(embed=True)],
    thread_id: Annotated[str, Body(embed=True)] = "",
    focus_task_key: Annotated[str, Body(embed=True, max_length=128)] = "",
) -> dict[str, Any]:
    """One turn in a conversation that can discuss any task."""
    # The SDK eagerly imports its full schema catalogue. Keep that cost out
    # of API startup so saved tasks and conversations can be served first.
    from openai import APIConnectionError, APIError

    from ...storage.chat_sessions_repo import ChatSessionsRepo

    if not message.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "message is empty.")

    sessions = ChatSessionsRepo(conn)
    if thread_id:
        conversation.thread_id = thread_id
    focus = focus_task_key

    from ...storage.chat_retention import active_conversation

    try:
        with active_conversation(conversation.thread_id):
            reply = conversation.ask(message, focus_task_key=focus)
    except CosError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    except APIError as exc:
        from ...config import Tag
        from ...models.catalogue import target_for
        from .model_activities import coordinator

        base_url = getattr(conversation, "_base_url", "")
        spec = settings.models.assignments[Tag.CHAT]
        if spec.host or base_url:
            coordinator(spec.host or base_url).failed(
                target_for(settings.models, Tag.CHAT), str(exc)[:400],
                disconnected=isinstance(exc, APIConnectionError),
            )
        if isinstance(exc, APIConnectionError):
            endpoint = getattr(conversation, "_lemonade_endpoint", None)
            from ...models.lemonade import LemonadeEndpoint, endpoint_resolver

            if isinstance(endpoint, LemonadeEndpoint):
                endpoint_resolver.invalidate(endpoint)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    # After the turn, not before: a turn that raised is not a conversation
    # worth listing, and an empty row in the sidebar for a failed request is
    # a thing the user then has to clean up. (A task's chat is the exception
    # above: it was created, deliberately, before the turn.)
    sessions.ensure(conversation.thread_id)
    sessions.touch(conversation.thread_id, first_message=message)
    from ...storage.chat_retention import purge_sessions

    purge_sessions(conn, settings.data_dir)

    return {
        "thread_id": conversation.thread_id,
        "text": reply.text,
        "tools_used": list(dict.fromkeys(reply.tools_used)),
        "model": reply.model,
        # False means the turn silently ran on the fallback model. The UI
        # should say so rather than present it as a normal answer.
        "routed_correctly": reply.routed_correctly,
        "needs_approval": reply.needs_approval,
        "proposals": [_proposal(p, settings) for p in reply.proposals],
        "at": reply.at,
        "web_search_status": reply.web_search_status,
    }


@router.get("/chat/sessions", response_model=list[ChatSession])
def list_sessions(settings: Config, conn: Db, limit: int = 100) -> list[dict[str, Any]]:
    """Most recently spoken-to first."""
    from ...storage.chat_retention import purge_sessions
    from ...storage.chat_sessions_repo import ChatSessionsRepo

    purge_sessions(conn, settings.data_dir)
    return [_session(s) for s in ChatSessionsRepo(conn).list(limit)]


@router.post("/chat/sessions", response_model=ChatSession)
def create_session(
    settings: Config,
    conn: Db,
    title: Annotated[str, Body(embed=True)] = "",
    task_key: Annotated[str, Body(embed=True, max_length=128)] = "",
) -> dict[str, Any]:
    """Start an independent conversation, retaining an optional legacy focus."""
    from ...storage.chat_retention import purge_sessions
    from ...storage.chat_sessions_repo import ChatSessionsRepo

    session = ChatSessionsRepo(conn).create(title=title, task_key=task_key or None)
    purge_sessions(conn, settings.data_dir)
    return _session(session)


@router.get("/chat/sessions/{thread_id}", response_model=ChatSessionDetail)
def get_session(settings: Config, conn: Db, thread_id: str) -> dict[str, Any]:
    """A conversation, reopened: its turns and whatever is still awaiting you.

    Reads the checkpointer directly. Building a ``Conversation`` would need a
    reachable Lemonade, and then a chat you had yesterday would be unreadable
    today because a sidecar is down. The proposals come from ``ProposalsRepo``
    rather than ``CalendarGate`` for the same reason one step further out: the
    gate carries a Graph client, and reopening a chat is a read that has no
    business depending on a token that can expire.
    """
    from ...agent.transcript import messages_of, to_turns
    from ...calendar.proposals import ProposalsRepo
    from ...storage.chat_sessions_repo import ChatSessionsRepo
    from ...storage.checkpointer import open_checkpointer

    session = ChatSessionsRepo(conn).get(thread_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such chat session.")

    with open_checkpointer(settings.data_dir / "chat.db") as checkpointer:
        turns = to_turns(messages_of(checkpointer, thread_id))

    return {
        "session": _session(session),
        "turns": [
            {
                "role": t.role,
                "text": t.text,
                "tools_used": list(t.tools_used),
                "at": t.at,
                "web_search_status": t.web_search_status,
            }
            for t in turns
        ],
        "pending_proposals": [
            _proposal(p, settings)
            for p in ProposalsRepo(conn).pending(thread_id=thread_id)
        ],
    }


@router.post("/chat/sessions/{thread_id}/rename", response_model=ChatSession)
def rename_session(
    conn: Db, thread_id: str, title: Annotated[str, Body(embed=True)]
) -> dict[str, Any]:
    """A name the user chose, which the first-message rule must not overwrite."""
    from ...storage.chat_sessions_repo import ChatSessionsRepo

    if not title.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "title is empty.")
    session = ChatSessionsRepo(conn).rename(thread_id, title)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such chat session.")
    return _session(session)


@router.post("/chat/sessions/{thread_id}/delete", response_model=ChatSessionDeleted)
def delete_session(settings: Config, conn: Db, thread_id: str) -> dict[str, bool]:
    """Forget a conversation, transcript included.

    POST rather than DELETE because the CORS policy in ``api/app.py`` allows
    GET and POST only, and widening it for one route is not a trade this
    codebase makes -- see the note there on why that list is not wider than
    the checks ``LocalOnlyMiddleware`` enforces.

    Deletion is queued so an interruption can be retried across both stores.
    """
    from ...storage.chat_retention import purge_sessions
    from ...storage.chat_sessions_repo import ChatSessionsRepo
    from ...storage.db import guard

    with guard(conn):
        if ChatSessionsRepo(conn).get(thread_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such chat session.")
        conn.execute("INSERT OR IGNORE INTO chat_purge_queue VALUES (?)", (thread_id,))
    purge_sessions(conn, settings.data_dir)
    return {"deleted": True}


@router.get("/chat/retention", response_model=ChatRetention)
def get_retention(conn: Db) -> dict[str, Any]:
    from ...storage.chat_retention import SESSION_LIMIT, retention_enabled

    return {"enabled": retention_enabled(conn), "limit": SESSION_LIMIT}


@router.post("/chat/retention", response_model=ChatRetention)
def set_retention(
    settings: Config, conn: Db, enabled: Annotated[bool, Body(embed=True)]
) -> dict[str, Any]:
    from ...storage.chat_retention import purge_sessions
    from ...storage.db import guard

    with guard(conn):
        conn.execute("UPDATE chat_retention SET enabled = ? WHERE singleton = 1", (enabled,))
    purge_sessions(conn, settings.data_dir)
    return get_retention(conn)
