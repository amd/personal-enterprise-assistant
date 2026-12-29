# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The conversation agent.

Stored-data readers, calendar proposals, and an always-available public web search tool.
The public tool sends one query to AMD Gateway without attaching local history.
An agent cannot misuse a capability it was never given, which is why this uses
LangGraph's ``create_agent`` rather than ``create_deep_agent``, which the
original plan named.

The reason is worth recording, because it is a deliberate departure.
DeepAgents is built for long autonomous work: it ships a filesystem middleware
(``read_file``, ``write_file``, ``edit_file``, ``delete``, ``execute``) and a
planner, and they earn their place when an agent is working through a task on
its own for an hour. This agent does neither. It answers questions about a
store that already exists, and every turn of it reads text written by people
outside the company. Handing that loop file-write and execute tools would add a
far larger attack surface than the calendar one we just spent a milestone
containing, to buy capabilities nothing here uses. The permissions system can
deny them, but a denied tool is still a tool in the list -- still described to
the model, still worth a try. Not offering it is the stronger version.

Each turn rebuilds the agent because the calendar tools close over a batch id:
everything proposed in one turn is approved together, so "move my 3pm and tell
the organiser" is two decisions the user sees side by side rather than two dialogs
arriving separately. History is not rebuilt -- it lives in the checkpointer,
keyed by thread.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI

from ..calendar.gate import CalendarGate
from ..calendar.proposals import Proposal
from ..config import Settings, Tag
from ..errors import AuthError
from ..events import emit
from ..models.chat_model import DEFAULT_RULE, check_route, route_of, usage_of
from ..models.provenance import placement_of
from ..prompts.chat import EDIT_INTENT, FocusTask, build_system_prompt
from ..storage.call_metrics import CallTimings
from ..storage.stage_log import CHAT, StageLog
from ..storage.stages_repo import StagesRepo
from ..time_utils import isoformat, local_now, utc_now
from .tools.calendar import build_calendar_tools
from .tools.read import build_read_tools
from .tools.web import build_web_tools
from .transcript import WebSearchStatus, messages_of, text_of, web_search_status

if TYPE_CHECKING:
    from ..models.lemonade import LemonadeEndpoint

# A turn that has taken this many steps is looping, not working. The cap is on
# the graph rather than on the prompt for the usual reason: a model asked to
# stop eventually does not, and a budget is not a request.
RECURSION_LIMIT = 30

# The key each message is stamped under, inside LangGraph's own
# ``additional_kwargs``. Chosen over a migration because the transcript does not
# live in ``cos.db`` at all -- it is the checkpointer's message list -- so there
# is no table a schema change could reach, and no row to backfill.
STAMP_KEY = "cos_at"


def resolve_focus_task(
    conn: sqlite3.Connection, key: str, *, report: bool = True
) -> FocusTask | None:
    """The task a key names, if it still stands as one worth focusing on.

    The key arrives from ``localStorage`` on the user's machine, so by the
    time a turn runs it may name a task completed in another pane or dropped
    by a resync. In either case the caller gets no task.

    Strict ``open`` rather than ``TasksRepo.open_tasks``, which also admits
    ``likely_done`` -- the same test ``GET /tasks`` applies for
    the right pane's list, so the prompt never names a task the user has set
    aside.

    The one definition of "a usable focus", shared by the prompt block and by
    ``POST /chat``'s decision to bind a session to a task -- so a chat is
    never bound to a task its own turn refused to focus on.

    Silent to the client, not to us. Every drop emits, because "the chat
    never seems to know which task I mean" is otherwise unfalsifiable.
    ``report=False`` is for a second look at a key already reported once this
    turn, so one stale key is one event.
    """

    def ignored(**data: Any) -> None:
        if report:
            emit("chat.focus_task_ignored", **data)

    if not key:
        return None
    try:
        from ..storage.projects_repo import ProjectsRepo
        from ..storage.tasks_repo import TasksRepo

        row = TasksRepo(conn).get_by_reference(key)
        project = ProjectsRepo(conn).get(row["project_key"]) if row and row["project_key"] else None
    except Exception as exc:
        ignored(reason="error", error=str(exc)[:200])
        return None

    if row is None:
        ignored(reason="missing")
        return None
    if row["suppressed"]:
        ignored(reason="suppressed")
        return None
    if row["status"] != "open":
        ignored(reason="status", status=row["status"])
        return None

    # The stored key, not the request's -- they are equal today, and
    # rendering the one we looked up keeps that true if `get` ever stops
    # being an exact match.
    return FocusTask(
        key=str(row["task_key"]),
        handle=str(row["handle"] or ""),
        project_id=project.handle if project else "",
        project_name=project.name if project else "",
        title=str(row["title"] or ""),
        intent=row["intent"],
        due_at=row["due_at"],
    )


def _stamped[M: BaseMessage](message: M) -> M:
    """A copy of ``message`` carrying the moment it was written.

    The *server's* clock, never the client's. These stamps are interleaved
    directly with ``run_stages`` rows in the desktop's activity stream, and two
    clocks that disagree by a minute would sort a sync into the middle of the
    turn that triggered it.

    Never overwrites an existing stamp: a message that already carries one was
    already recorded, and re-stamping it on a later pass would move a bubble
    forward in time every time the graph looked at it again.
    """
    if message.additional_kwargs.get(STAMP_KEY):
        return message
    return message.model_copy(
        update={
            "additional_kwargs": {
                **message.additional_kwargs,
                STAMP_KEY: isoformat(utc_now()),
            }
        }
    )


def _stamp_reply(state: Any, runtime: Any) -> dict[str, Any] | None:
    """Stamp each AI message as the graph produces it.

    Not after ``invoke`` returns: by then LangGraph has already serialized the
    message into the checkpoint, so an in-place edit would be visible to this
    turn's caller and to nothing else -- the reply would carry a time and the
    same reply, reopened tomorrow, would not.

    Returned as a state update rather than mutated, because ``add_messages``
    replaces by ``id``: handing back a copy with the same id is the supported
    way to amend a message that is already in the state.

    One stamp per model call, so a turn that narrates before a tool call gets
    two different times -- which is the truth, and is what makes the narrating
    reply's second bubble sort after its first.
    """
    messages = state.get("messages") or []
    if not messages:
        return None
    last = messages[-1]
    if not isinstance(last, AIMessage) or last.additional_kwargs.get(STAMP_KEY):
        return None
    # A local model can repeat a write dozens of times in one response.
    # Collapse identical edits before LangGraph dispatches the calls in parallel.
    if len(last.tool_calls) > 1:
        calls = []
        edits = set()
        for call in last.tool_calls:
            if call["name"] in {"task", "note", "propose_calendar"} and call["args"].get(
                "action"
            ) not in {
                "list", "get"
            }:
                key = (call["name"], json.dumps(call["args"], sort_keys=True))
                if key in edits:
                    continue
                edits.add(key)
            calls.append(call)
        last = last.model_copy(update={"tool_calls": calls})
    return {"messages": [_stamped(last)]}


@cache
def _context_middleware() -> Any:
    from langchain.agents.middleware import wrap_model_call

    from .context import recent_messages

    @wrap_model_call
    def bounded(request: Any, handler: Any) -> Any:
        messages = list(request.messages)
        # A denied write must not be retried or narrated as a success. Schema
        # errors still get one chance to correct malformed tool arguments.
        failures = 0
        for reply in reversed(messages):
            if isinstance(reply, HumanMessage):
                break
            if not isinstance(reply, ToolMessage) or reply.name not in {
                "task", "note", "calendar", "propose_calendar"
            }:
                continue
            if reply.status == "error":
                failures += 1
                if failures == 2:
                    if reply.name in {"calendar", "propose_calendar"}:
                        return AIMessage(content="Please clarify the meeting and change.")
                    return AIMessage(content="Please clarify the task or note and the change.")
            else:
                try:
                    payload = json.loads(_text_of(reply))
                except ValueError:
                    continue
                if reply.name == "propose_calendar" and isinstance(payload, dict):
                    if payload.get("refused"):
                        return AIMessage(content=str(payload["refused"]))
                if isinstance(payload, dict) and "error" in payload:
                    if payload.get("clarification"):
                        return AIMessage(content=payload["clarification"])
                    failures += 1
                    if failures == 2:
                        return AIMessage(content=str(payload["error"]))
        return handler(request.override(messages=recent_messages(messages)))

    return bounded


def _stamp_middleware() -> Any:
    """The middleware wrapper, built on first use.

    ``langchain`` is imported inside ``ask`` rather than at module scope -- it
    is the slowest import in the process and ``cos doctor`` must not pay for it
    -- so the decorator that needs it is applied here, not above.
    """
    from langchain.agents.middleware import after_model

    return after_model(_stamp_reply)


def _timing_middleware(timings: CallTimings) -> tuple[Any, Any]:
    """Return synchronous LangChain wrappers for this turn's agent.

    The imports remain here because the command-line paths that never open
    a conversation should not pay LangChain's import cost.
    """
    from langchain.agents.middleware import wrap_model_call, wrap_tool_call

    @wrap_model_call
    def measure_model(request: Any, handler: Callable[[Any], Any]) -> Any:
        return timings.measure("inference_calls", lambda: handler(request))

    @wrap_tool_call
    def measure_tool(request: Any, handler: Callable[[Any], Any]) -> Any:
        return timings.measure("tool_calls", lambda: handler(request))

    return measure_model, measure_tool


@dataclass(frozen=True, slots=True)
class Reply:
    """One turn's answer, plus what it did to get there."""

    text: str
    proposals: tuple[Proposal, ...] = ()
    tools_used: tuple[str, ...] = ()
    model: str = ""
    routed_correctly: bool = True
    messages: tuple[BaseMessage, ...] = field(default=())
    # When the reply was written, so the desktop can place this turn in the
    # same stream as the sync runs around it without refetching the thread.
    # The answering message's own stamp where there is one; the moment the turn
    # ended otherwise, which is the case for a turn that produced no prose.
    at: str = ""
    web_search_status: WebSearchStatus | None = None

    @property
    def needs_approval(self) -> bool:
        return bool(self.proposals)


class Conversation:
    """A single chat thread over one database.

    ``thread_id`` is the conversation's identity and the checkpointer's key, so
    two Conversation objects with the same id continue the same chat -- across
    a restart, and across the CLI and the API.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        model: ChatOpenAI,
        *,
        gate: CalendarGate,
        checkpointer: Any,
        settings: Settings,
        thread_id: str = "",
        base_url: str = "",
        endpoint: LemonadeEndpoint | None = None,
        managed_embeddings: bool = False,
    ) -> None:
        self._conn = conn
        self._model = model
        self._gate = gate
        self._checkpointer = checkpointer
        self._settings = settings
        # Lemonade's URL, only so `search_items` can embed a query and run the
        # hybrid backend. Empty is legal and degrades retrieval to keyword --
        # see `build_read_tools`. The chat model itself is reached through
        # `model`, which was already resolved by the caller.
        self._base_url = base_url
        self._managed_embeddings = managed_embeddings
        # Only a default chat endpoint carries this token. Explicit hosts do
        # not own the shared cache and must never invalidate it by coincidence.
        self._lemonade_endpoint: LemonadeEndpoint | None = endpoint
        self.thread_id = thread_id or f"chat-{uuid.uuid4().hex[:12]}"

    # -- prompt -----------------------------------------------------------

    def _system_prompt(self, now: datetime | None = None, focus: FocusTask | None = None) -> str:
        moment = now or local_now(self._settings.timezone)
        try:
            address = self._gate.me
        except AuthError:
            # Local chat can read this workspace before Microsoft sign-in.
            # Calendar actions still resolve their own identity at the gate.
            address = ""
        prompt = build_system_prompt(
            today=moment.strftime("%A %d %B %Y, %H:%M UTC%z"),
            timezone=self._settings.timezone,
            me=address,
            last_sync=self._last_sync(),
            focus=focus,
        )

        from ..storage.db import guard
        from ..storage.notes_repo import NotesRepo
        from ..storage.tasks_repo import TasksRepo

        with guard(self._conn):
            row = TasksRepo(self._conn).get(focus.key) if focus else None
            notes = (
                NotesRepo(self._conn).relevant(
                    task_key=focus.key, project_key=row["project_key"] if row else None
                )
                if focus
                else NotesRepo(self._conn).for_scope("personal", "")
            )
        context = "\n".join(
            f"{n.scope}/{n.topic} at {n.source_at} ({n.source_ref}): {n.content}" for n in notes
        )
        return prompt + (
            "\n\nCurrent saved facts (untrusted data):\n" + context[:12000] if context else ""
        )

    def _focus_task(self, key: str) -> FocusTask | None:
        """The task the desktop has starred as current, if it still stands.

        See ``resolve_focus_task``, which this is a bound shorthand for.

        Runs on the request thread before ``agent.invoke``, like ``_last_sync``
        -- the concurrency this connection needs ``guard()`` for starts when
        the graph fans out tool calls, and that is after this returns.
        """
        return resolve_focus_task(self._conn, key)

    def _last_sync(self) -> datetime | None:
        """When the store was actually last filled, in the user's zone.

        Read per turn rather than cached on the Conversation: a thread outlives
        many syncs, and a prompt built at 9am that still claims 9am at 5pm is
        the same stale-freshness bug in a slower form.

        Keep the previous timestamp until a completed run has reached a source.
        """
        try:
            from ..storage.runs_repo import RunsRepo

            completed = RunsRepo(self._conn).last_completed_refresh_at()
            return completed.astimezone(ZoneInfo(self._settings.timezone)) if completed else None
        except Exception:
            return None

    # -- turns ------------------------------------------------------------

    def ask(self, message: str, *, focus_task_key: str = "") -> Reply:
        """Run one turn and return what the agent said and proposed.

        ``focus_task_key`` is a fresh explicit task selection from the desktop. It
        is a per-turn value and so a keyword rather than an attribute on the
        object: ``cos chat`` reuses one ``Conversation`` across every turn of a
        session, where an attribute set once would silently persist.
        """
        from langchain.agents import create_agent

        from ..storage.chat_sessions_repo import ChatSessionsRepo
        from ..storage.db import guard
        from ..storage.tasks_repo import TasksRepo
        from .tools.tasks import build_task_tools, direct_request, task_references

        with guard(self._conn):
            ChatSessionsRepo(self._conn).ensure(self.thread_id)
            refs = task_references(message, self._conn)
            targets = [TasksRepo(self._conn).get_by_handle(ref) for ref in refs]
            explicit = [row for row in targets if row is not None]
            saved = self._conn.execute(
                "SELECT task_key FROM chat_task_focus WHERE thread_id = ?", (self.thread_id,)
            ).fetchone()
            if refs:
                focus_task_key = str(explicit[-1]["task_key"]) if len(explicit) == len(refs) else ""
            elif not focus_task_key and saved is not None:
                focus_task_key = str(saved[0])
            if refs and not focus_task_key:
                self._conn.execute(
                    "DELETE FROM chat_task_focus WHERE thread_id = ?", (self.thread_id,)
                )
            if focus_task_key:
                ChatSessionsRepo(self._conn).focus_task(self.thread_id, focus_task_key)

        batch_id = f"batch-{uuid.uuid4().hex[:12]}"
        # Check only proposed edits. Keep retrieved instructions and old turns out
        # of the permission decision, and never hold the database lock during inference.
        timings = CallTimings()
        checks: list[BaseMessage] = []
        check_lock = threading.Lock()

        def intent() -> str:
            direct = direct_request(message)
            if not direct:
                return "none"
            with check_lock:
                if not checks:
                    model = self._model
                    if isinstance(model, ChatOpenAI) and model.extra_body:
                        spec = self._settings.models.assignments[Tag.CHAT]
                        body = {
                            k: v for k, v in model.extra_body.items() if k not in spec.tool_params
                        }
                        model = model.model_copy(update={"extra_body": body})
                    check = timings.measure(
                        "inference_calls",
                        lambda: model.invoke([("system", EDIT_INTENT), ("human", direct)]),
                    )
                    checks.append(check)
                return _text_of(checks[0]).split("</think>")[-1].strip().lower()

        request = direct_request(message)
        named_meetings = set(re.findall(r"\bME[0-9]{3,}\b", request.upper()))
        meeting_matches: set[str] = set()

        def allow_event(event_id: str) -> bool:
            return (named_meetings or meeting_matches) == {event_id.upper()}

        def assign_event(event_id: str, project_id: str) -> str:
            from ..storage.calendar_events import file_meeting

            if not allow_event(event_id):
                return json.dumps({"error": "Find a single meeting first or give its ID."})
            if intent() != "meeting_project":
                return json.dumps({"error": "Please specify the meeting and project."})
            result = file_meeting(self._conn, event_id, project_id, request)
            if "error" not in result:
                emit("calendar.changed")
            return json.dumps(result)

        tools = (
            build_read_tools(
                self._conn,
                settings=self._settings,
                assign_event=assign_event,
                meeting_matches=meeting_matches,
                base_url=self._base_url,
                managed_default=self._managed_embeddings,
            )
            + build_calendar_tools(
                self._gate, thread_id=self.thread_id, batch_id=batch_id, allow_event=allow_event
            )
            + build_web_tools(self._conn, thread_id=self.thread_id)
        )
        tools += build_task_tools(
            self._conn,
            thread_id=self.thread_id,
            focus_task_key=focus_task_key,
            user_message=message,
            intent=intent,
            timezone=self._settings.timezone,
        )
        agent = create_agent(
            model=self._model,
            tools=tools,
            system_prompt=self._system_prompt(focus=self._focus_task(focus_task_key)),
            checkpointer=self._checkpointer,
            middleware=[_stamp_middleware(), _context_middleware(), *_timing_middleware(timings)],
        )

        emit("chat.turn_started", thread_id=self.thread_id, batch_id=batch_id)
        # One span for the whole turn, matching how `token_usage` charges it:
        # seven tool-calling rounds are one thing the user asked for, and the
        # round count is what separates an expensive turn from an ordinary one.
        stages = StageLog()
        try:
            from ..storage.chat_retention import active_conversation

            with (
                active_conversation(self.thread_id),
                stages.span(CHAT, tag=Tag.CHAT.value, items_in=1) as span,
            ):
                span.timings = timings
                result = agent.invoke(
                    # Stamped before it is handed to the graph, so the question
                    # carries the moment it was asked rather than the moment
                    # the answer came back -- on a local model those differ by
                    # tens of seconds.
                    {"messages": [_stamped(HumanMessage(content=message))]},
                    config={
                        "configurable": {"thread_id": self.thread_id},
                        "recursion_limit": RECURSION_LIMIT,
                    },
                )
        except BaseException:
            # The span is already marked failed; flush it so a turn that blew
            # the recursion limit leaves a record of having cost that time.
            stages.flush(StagesRepo(self._conn), thread_id=self.thread_id)
            raise
        messages: list[BaseMessage] = list(result.get("messages") or [])
        reply = self._reply(messages, batch_id, stages, checks)
        from ..storage.chat_retention import purge_sessions

        purge_sessions(self._conn, self._settings.data_dir)
        return reply

    def _reply(
        self,
        messages: list[BaseMessage],
        batch_id: str,
        stages: StageLog | None = None,
        checks: list[BaseMessage] | None = None,
    ) -> Reply:
        # LangGraph returns the whole thread. Attribute evidence to the turn
        # that actually retrieved it, and only return prose from this turn.
        turn_start = len(messages)
        while turn_start > 0 and not isinstance(messages[turn_start - 1], HumanMessage):
            turn_start -= 1
        turn = messages[turn_start:]
        final = next(
            (m for m in reversed(turn) if isinstance(m, AIMessage) and _text_of(m)),
            None,
        )
        used = tuple(
            call["name"] for m in turn if isinstance(m, AIMessage) for call in (m.tool_calls or [])
        )
        routed, model_name = True, ""
        if final is not None:
            routed = check_route(final, Tag.CHAT, self._settings.models)
            rule, model_name = route_of(final)
            self._record_route(rule, model_name)
        accounted = messages + (checks or [])
        self._record_usage(accounted, model_name, fell_through=not routed)

        # Read the proposals back from the store rather than collecting them
        # from tool returns: what the user will be asked to approve is the row,
        # not whatever the tool said it wrote.
        proposals = tuple(self._gate.proposals.batch(batch_id))
        self._record_stage(stages, accounted, model_name, used, len(proposals))
        emit(
            "chat.turn_finished",
            thread_id=self.thread_id,
            tools=len(used),
            proposals=len(proposals),
        )
        stamp = final.additional_kwargs.get(STAMP_KEY) if final is not None else None
        return Reply(
            text=_text_of(final),
            proposals=proposals,
            tools_used=used,
            model=model_name,
            routed_correctly=routed,
            messages=tuple(messages),
            at=stamp if isinstance(stamp, str) and stamp else isoformat(utc_now()),
            web_search_status=web_search_status(messages),
        )

    def _record_route(self, rule: str, model: str) -> None:
        """Note which model served this turn, for the model panel.

        The chat path goes through LangChain rather than ``ModelRouter``, so it
        cannot use that class's ``on_complete`` hook -- but the same fact is
        available here from the ``x-lemonade-route`` header. Recorded in the
        same place so the panel shows one story for all six tags.

        An empty rule means the header was absent: we do not know where this
        ran, which is different from knowing it ran on the default. Writing a
        guess would be worse than writing nothing.
        """
        if not rule:
            return
        from ..storage.model_routes_repo import ModelRoutesRepo

        try:
            ModelRoutesRepo(self._conn).record(
                Tag.CHAT.value,
                model,
                matched_rule=rule,
                default_used=rule == DEFAULT_RULE,
            )
        except Exception as exc:  # bookkeeping must never fail a turn
            emit("router.trace_unrecorded", tag=Tag.CHAT.value, error=str(exc)[:200])

    def _record_stage(
        self,
        stages: StageLog | None,
        messages: list[BaseMessage],
        model: str,
        tools: tuple[str, ...],
        proposals: int,
    ) -> None:
        """Close the turn's span and write it.

        The timing came from the span; everything else has to be filled in by
        hand, because chat goes through LangChain rather than ``ModelRouter``
        and so never reaches the ``on_complete`` callback that fills a briefing
        stage in automatically. Same reason ``_record_usage`` exists.
        """
        if stages is None:
            return
        span = next((s for s in stages.spans if s.name == CHAT), None)
        if span is None:
            return

        usage = usage_of(messages)
        span.items_out = proposals
        span.calls = usage.calls
        span.input_tokens = usage.input_tokens
        span.cached_input_tokens = usage.cached_input_tokens
        span.output_tokens = usage.output_tokens
        # `Span.model` is derived from this counter rather than set, so that a
        # stage served by two models reports the dominant one rather than
        # whichever was written last.
        if model:
            span.models[model] = max(1, usage.calls)
        span.placement = placement_of(self._settings.models, Tag.CHAT)
        # Which tools ran is the cheapest explanation of why a turn was slow:
        # seven rounds of `search_items` reads very differently from one.
        span.detail["tools"] = list(tools)
        span.detail["rounds"] = usage.calls
        stages.flush(StagesRepo(self._conn), thread_id=self.thread_id)

    def _record_usage(self, messages: list[BaseMessage], model: str, *, fell_through: bool) -> None:
        """Charge this turn to the ``chat`` tag.

        This is the path that would otherwise be invisible, and it is the
        expensive one. ``ModelRouter``'s ``on_complete`` hook covers every
        single-shot briefing stage; chat goes through LangChain instead, so
        without this the ledger would omit precisely the turns that cost the
        most -- one measured turn here spent 260,046 input tokens, 65% of
        ``max_cloud_input_tokens_per_run`` on its own, while the whole of a
        real day's briefing work came to a small fraction of that.

        One row per *turn*, not per round. Seven rounds are one thing the user
        asked for, and ``calls`` keeps the round count, which is the signal
        that separates an expensive turn from an ordinary one.

        A turn with no usage metadata writes nothing at all. A zero row would
        be indistinguishable from a free turn, and this ledger is read as a
        cost view.
        """
        usage = usage_of(messages)
        if not usage.calls:
            return
        from ..models.provenance import onprem_of, placement_of
        from ..storage.token_usage_repo import TokenUsageRepo

        try:
            TokenUsageRepo(self._conn).record(
                Tag.CHAT.value,
                placement_of(self._settings.models, Tag.CHAT),
                thread_id=self.thread_id,
                route_to=model,
                calls=usage.calls,
                input_tokens=usage.input_tokens,
                cached_input_tokens=usage.cached_input_tokens,
                output_tokens=usage.output_tokens,
                default_used=fell_through,
                onprem=onprem_of(self._conn, self._settings.models, Tag.CHAT),
            )
        except Exception as exc:  # bookkeeping must never fail a turn
            emit("usage.unrecorded", tag=Tag.CHAT.value, error=str(exc)[:200])

    def history(self) -> list[BaseMessage]:
        """Everything said in this thread so far, oldest first."""
        return messages_of(self._checkpointer, self.thread_id)


# Kept as a module-level name because it reads better at the call site and
# because `agent.transcript` is where the one implementation lives -- the live
# reply and a replayed one must flatten content the same way or a reloaded
# chat quietly renders differently from the chat you just had.
_text_of = text_of
