# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Token accounting: what gets written, by which path, and from which source.

The PRD's last unmet line asks for cloud token usage per briefing. Three
columns on ``runs`` were meant to hold it and read zero on every real run,
because nothing wrote them. These tests are about the writers.

The design decision they pin is *which* source is authoritative. Two exist:
Lemonade's per-request usage log, and the router's own ``on_complete``
callback. The log cannot attribute a call to a tag -- it records the model, and
several tags share one model -- and cannot attribute one to a run at all, which
is exactly what the PRD asked for. So the callback is the record and the log is
a cross-check. ``TestTheLogCannotAttribute`` is the test that would have to be
deleted to reverse that, which is the point of writing it down.

The second thing pinned here is that the *chat* path is covered. It does not go
through ``ModelRouter`` at all, so the obvious wiring -- hang everything off
``on_complete`` -- silently omits the single most expensive thing the
application does: one measured turn spent 260,046 input tokens across seven
tool-calling rounds, against a whole day of briefing work costing a small
fraction of that.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import ClassVar

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from chief_of_staff.config import ModelSettings, ModelSpec, Provider, Tag
from chief_of_staff.models.chat_model import usage_of
from chief_of_staff.models.provenance import completion_recorder, placement_of
from chief_of_staff.models.router import Completion, _parse
from chief_of_staff.models.usage_log import read_since
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.model_routes_repo import ModelRoutesRepo
from chief_of_staff.storage.token_usage_repo import TokenUsageRepo
from chief_of_staff.time_utils import isoformat, utc_now


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


def start_run(conn, run_id: str = "run-1") -> str:
    conn.execute(
        "INSERT INTO runs (run_id, trigger, started_at, window_start, window_end,"
        " lookback_hours) VALUES (?, 'manual', ?, ?, ?, 24)",
        (run_id, isoformat(utc_now()), isoformat(utc_now()), isoformat(utc_now())),
    )
    return run_id


class TestTheLedgerIsATagLevelRecord:
    def test_a_unit_is_stored_against_its_tag_and_run(self, db):
        TokenUsageRepo(db).record(
            "rank", "cloud", run_id="run-1", input_tokens=12_000, output_tokens=180
        )
        [unit] = TokenUsageRepo(db).units_since(utc_now() - timedelta(hours=1))
        assert unit.tag == "rank"
        assert unit.run_id == "run-1"
        assert unit.input_tokens == 12_000

    def test_a_chat_turn_is_one_unit_carrying_its_round_count(self, db):
        """Seven rounds are one thing the user asked for. Stored as seven rows
        the expensive event would look like seven ordinary ones."""
        TokenUsageRepo(db).record(
            "chat", "cloud", thread_id="chat-1", calls=7, input_tokens=260_046
        )
        [unit] = TokenUsageRepo(db).units_since(utc_now() - timedelta(hours=1))
        assert unit.calls == 7
        assert unit.thread_id == "chat-1"

    def test_units_outside_the_window_are_not_returned(self, db):
        repo = TokenUsageRepo(db)
        repo.record("rank", "cloud", at=utc_now() - timedelta(days=9), input_tokens=5)
        repo.record("rank", "cloud", input_tokens=7)
        [unit] = repo.units_since(utc_now() - timedelta(days=1))
        assert unit.input_tokens == 7

    def test_cached_input_is_kept_beside_input_not_subtracted_from_it(self, db):
        """Zero means "the upstream did not report it", not "nothing was
        cached". A schema storing only the difference would turn one into the
        other -- and the difference is large: 153,996 of 260,046 input tokens
        on the one turn measured here were cache reads."""
        TokenUsageRepo(db).record(
            "chat", "cloud", input_tokens=260_046, cached_input_tokens=153_996
        )
        [unit] = TokenUsageRepo(db).units_since(utc_now() - timedelta(hours=1))
        assert unit.input_tokens == 260_046
        assert unit.cached_input_tokens == 153_996


class TestRollUpIntoRuns:
    def test_it_fills_the_columns_that_were_always_zero(self, db):
        run_id = start_run(db)
        repo = TokenUsageRepo(db)
        repo.record("rank", "cloud", run_id=run_id, input_tokens=9_000, output_tokens=300)
        repo.record("extract", "local", run_id=run_id, input_tokens=600, output_tokens=60)
        repo.roll_up_into_run(run_id)

        row = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        assert row["cloud_input_tokens"] == 9_000
        assert row["cloud_output_tokens"] == 300
        # One column, so it necessarily carries both sides together.
        assert row["local_tokens"] == 660

    def test_it_is_idempotent(self, db):
        """It recomputes rather than accumulating, so a second call -- a retry,
        or two code paths both being careful -- cannot double a run's spend."""
        run_id = start_run(db)
        TokenUsageRepo(db).record("rank", "cloud", run_id=run_id, input_tokens=100)
        TokenUsageRepo(db).roll_up_into_run(run_id)
        TokenUsageRepo(db).roll_up_into_run(run_id)
        row = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        assert row["cloud_input_tokens"] == 100

    def test_another_runs_spend_is_not_counted(self, db):
        start_run(db, "run-a")
        start_run(db, "run-b")
        repo = TokenUsageRepo(db)
        repo.record("rank", "cloud", run_id="run-a", input_tokens=100)
        repo.record("rank", "cloud", run_id="run-b", input_tokens=900)
        assert repo.roll_up_into_run("run-a").cloud_input_tokens == 100


class TestTheRouterPathRecordsBothFacts:
    """``completion_recorder`` exists because the two callers had diverged:
    the scheduler wrote a route trace and ``cos sync`` wrote nothing at all."""

    def test_a_completion_writes_a_route_trace_and_a_ledger_row(self, db):
        record = completion_recorder(db, ModelSettings(), run_id="run-7")
        record(
            Completion(
                text="ok",
                tag=Tag.RANK,
                route_to="amdoai.gpt-6-sol",
                matched_rule="tag-rank",
                input_tokens=11_000,
                output_tokens=220,
            )
        )
        assert ModelRoutesRepo(db).latest()["rank"].route_to == "amdoai.gpt-6-sol"
        [unit] = TokenUsageRepo(db).units_since(utc_now() - timedelta(hours=1))
        assert (unit.tag, unit.run_id, unit.input_tokens) == ("rank", "run-7", 11_000)

    def test_placement_comes_from_config_not_from_the_model_name(self, db):
        """``route_to`` cannot be classified: a namespaced cloud target looks
        like ``amdoai.gpt-6-sol`` but the chat path reports the bare model that
        ran, ``gpt-6-sol-2026-09-22``, with no namespace to key off."""
        settings = ModelSettings()
        settings.assignments[Tag.RANK] = ModelSpec(provider=Provider.CLOUD, model="gpt-6-sol")
        assert placement_of(settings, Tag.EXTRACT) == "local"
        assert placement_of(settings, Tag.RANK) == "cloud"

    def test_a_fall_through_is_recorded_with_the_spend_that_paid_for_it(self, db):
        """The failure this project already treats as serious, now priced."""
        record = completion_recorder(db, ModelSettings())
        record(
            Completion(
                text="plausible",
                tag=Tag.RANK,
                route_to="Qwen3-0.6B-GGUF",
                matched_rule="default",
                default_used=True,
                input_tokens=8_000,
            )
        )
        [unit] = TokenUsageRepo(db).units_since(utc_now() - timedelta(hours=1))
        assert unit.default_used is True
        assert unit.input_tokens == 8_000


class TestTheRouterParsesCacheReads:
    def test_prompt_token_details_are_captured_when_present(self):
        payload = {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 53_211,
                "completion_tokens": 132,
                "prompt_tokens_details": {"cached_tokens": 52_253},
            },
        }
        completion = _parse(payload, Tag.CHAT, "amdoai.gpt-6-sol")
        assert completion.input_tokens == 53_211
        assert completion.cached_input_tokens == 52_253

    def test_a_backend_that_omits_them_yields_zero_rather_than_raising(self):
        """``prompt_tokens_details`` is an OpenAI-wire extension. A local
        llama.cpp reply has no such key, and a successful completion must not
        fail over an optional accounting field."""
        payload = {
            "choices": [{"message": {"content": "pong"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 7},
        }
        assert _parse(payload, Tag.EXTRACT, "Qwen3-8B-GGUF").cached_input_tokens == 0


class TestTheChatTurnIsMeasuredSeparately:
    """The chat path never touches ``ModelRouter``, so ``on_complete`` cannot
    see it. Without ``usage_of`` the ledger would omit the expensive case."""

    @staticmethod
    def _round(input_tokens: int, output_tokens: int, cached: int = 0) -> AIMessage:
        return AIMessage(
            content="",
            usage_metadata={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "input_token_details": {"cache_read": cached},
            },
        )

    def test_a_seven_round_turn_sums_to_what_was_measured(self):
        """The real numbers from this machine, in the order they happened."""
        rounds = [1_587, 10_990, 37_123, 52_055, 52_256, 52_824, 53_211]
        messages = [HumanMessage(content="what needs me?")]
        for size in rounds:
            messages.append(self._round(size, 50))
            messages.append(ToolMessage(content="...", tool_call_id="x"))

        usage = usage_of(messages)
        assert usage.calls == 7
        assert usage.input_tokens == 260_046
        # 420 input per output: a view that emphasised output would describe
        # 0.2% of the spend.
        assert usage.output_tokens == 350

    def test_earlier_turns_in_the_thread_are_not_re_charged(self):
        """LangGraph's state is checkpointed and accumulates, so one invoke
        returns the whole thread. Summing all of it would charge yesterday's
        conversation to today and grow without bound."""
        messages = [
            HumanMessage(content="first"),
            self._round(1_000, 10),
            HumanMessage(content="second"),
            self._round(2_000, 20),
        ]
        usage = usage_of(messages)
        assert usage.calls == 1
        assert usage.input_tokens == 2_000

    def test_cache_reads_are_summed_from_the_langchain_details(self):
        messages = [HumanMessage(content="hi"), self._round(53_211, 132, cached=52_253)]
        assert usage_of(messages).cached_input_tokens == 52_253

    def test_a_turn_with_no_usage_metadata_reports_no_calls(self):
        """Which is what stops a zero row being written: a free turn and an
        unmeasured one must not look alike in a cost view."""
        messages = [HumanMessage(content="hi"), AIMessage(content="ok")]
        assert usage_of(messages).calls == 0


class TestTheLogCannotAttribute:
    """Why Lemonade's usage log is the cross-check and not the record.

    Both facts below are read off real records from this machine. If either
    stopped being true the decision in ``api/routes/usage.py`` would be worth
    revisiting, which is why they are asserted rather than only written down.
    """

    REAL_ROW: ClassVar[dict[str, object]] = {
        "ts": "2026-09-30T18:36:29.123Z",
        "request": "chat.completions",
        "model": "amdoai.gpt-6-sol",
        "backend": "cloud",
        "status": "ok",
        "duration_ms": 3907,
        "input_tokens": 53_211,
        "output_tokens": 132,
        "cached_tokens": 52_253,
        "tokens_reported": True,
    }

    def test_a_record_names_the_model_but_never_the_tag(self):
        assert "model" in self.REAL_ROW
        assert not {"tag", "task", "metadata"} & set(self.REAL_ROW)

    def test_one_model_serves_several_tags_so_the_model_is_not_the_tag(self):
        """One model serving multiple jobs makes a model-only log ambiguous."""
        settings = ModelSettings()
        shared_model = settings.assignments[Tag.RANK].model
        sharing = [t for t in Tag if settings.assignments[t].model == shared_model]
        assert len(sharing) > 1

    def test_a_record_names_no_run_so_per_briefing_is_unanswerable(self):
        assert "run_id" not in self.REAL_ROW


class TestTheLogIsReadableAsACrossCheck:
    @staticmethod
    def _today_file(directory):
        """Named for today, not for a fixed date.

        The reader skips files whose name is outside the window, so a
        hard-coded name would make every test in this class pass until the
        calendar moved past it and then fail for a reason that has nothing to
        do with what is being tested.
        """
        return directory / f"usage-{utc_now().date().isoformat()}.jsonl"

    def _write(self, directory, *records):
        directory.mkdir(parents=True, exist_ok=True)
        self._today_file(directory).write_text(
            "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
        )

    def _row(self, **overrides):
        row = {
            "ts": isoformat(utc_now()),
            "request": "chat.completions",
            "model": "amdoai.gpt-6-sol",
            "backend": "cloud",
            "status": "ok",
            "input_tokens": 1_000,
            "output_tokens": 50,
            "cached_tokens": 400,
        }
        row.update(overrides)
        return row

    def test_cloud_and_local_are_totalled_separately(self, tmp_path):
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(),
            self._row(model="Qwen3-8B-GGUF", backend="llamacpp", input_tokens=300),
        )
        report = read_since(utc_now() - timedelta(hours=1), directory=folder)
        assert report.available is True
        assert report.cloud.input_tokens == 1_000
        assert report.local.input_tokens == 300

    def test_a_failed_call_is_counted_because_the_ledger_cannot_hold_one(self, tmp_path):
        """``ModelRouter._post`` raises on a 4xx/5xx, so no Completion exists
        and nothing reaches the ledger. Two such rows in a real day here were
        the rank and summarize calls that silently degraded a briefing."""
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(status="error", input_tokens=None, output_tokens=None),
            self._row(),
        )
        report = read_since(utc_now() - timedelta(hours=1), directory=folder)
        assert report.cloud.failed_calls == 1
        assert report.cloud.calls == 2

    def test_embedding_calls_are_broken_out(self, tmp_path):
        """``ModelRouter.embed`` reports no Completion by design -- there is no
        route to trace -- so this is the only place they appear."""
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(
                request="embeddings",
                model="nomic-embed-text-v1-GGUF",
                backend="llamacpp",
                input_tokens=3_990,
                output_tokens=None,
            ),
        )
        report = read_since(utc_now() - timedelta(hours=1), directory=folder)
        assert report.embedding_input_tokens == 3_990

    def test_a_file_named_for_a_day_outside_the_window_is_not_read(self, tmp_path):
        """A year of accumulated logs must not be read to answer a question
        about this week. The name carries the date, so it can be skipped
        without opening the file."""
        folder = tmp_path / "usage"
        folder.mkdir(parents=True)
        (folder / "usage-2020-01-01.jsonl").write_text(
            json.dumps(self._row(ts="2020-01-01T00:00:00Z", input_tokens=99_999)),
            encoding="utf-8",
        )
        self._today_file(folder).write_text(
            json.dumps(self._row(input_tokens=7)), encoding="utf-8"
        )
        report = read_since(utc_now() - timedelta(days=1), directory=folder)
        assert report.cloud.input_tokens == 7

    def test_an_unparseable_file_name_is_read_rather_than_dropped(self, tmp_path):
        """The name filter is an optimisation. Guessing wrong about a name
        must never silently lose data."""
        folder = tmp_path / "usage"
        folder.mkdir(parents=True)
        (folder / "usage-rotated.jsonl").write_text(
            json.dumps(self._row(input_tokens=42)), encoding="utf-8"
        )
        report = read_since(utc_now() - timedelta(days=1), directory=folder)
        assert report.cloud.input_tokens == 42

    def test_records_before_the_window_are_ignored(self, tmp_path):
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(ts=isoformat(utc_now() - timedelta(days=5))),
            self._row(input_tokens=7),
        )
        report = read_since(utc_now() - timedelta(days=1), directory=folder)
        assert report.cloud.input_tokens == 7

    def test_a_torn_final_line_is_skipped_rather_than_fatal(self, tmp_path):
        """Another process appends to this file while we read it, so half a
        line is an ordinary event rather than corruption."""
        folder = tmp_path / "usage"
        folder.mkdir(parents=True)
        self._today_file(folder).write_text(
            json.dumps(self._row()) + "\n" + '{"ts": "2026-09-30T18:5',
            encoding="utf-8",
        )
        report = read_since(utc_now() - timedelta(hours=1), directory=folder)
        assert report.available is True
        assert report.cloud.calls == 1

    def test_a_missing_log_is_unavailable_with_a_reason(self, tmp_path):
        """Not zero. The log is an optional sidecar feature that may simply be
        off, and reporting that as "nothing was spent" would be a lie in the
        one direction that matters."""
        report = read_since(utc_now() - timedelta(hours=1), directory=tmp_path / "nope")
        assert report.available is False
        assert report.detail
        assert report.cloud.input_tokens == 0


class TestPerModelSpendAndSpeed:
    """The view the ledger structurally cannot produce.

    The ledger records the *tag* a call was made for, and several tags share a
    model, so it can say what `rank` cost but never how `amdoai.gpt-6-sol`
    compares with `instinct-coder.glm-5.2`. Only the log carries the model and
    the timings together -- which is how a model that reproducibly times out
    on the briefing prompt becomes visible before it degrades a briefing.
    """

    @staticmethod
    def _write(directory, *records):
        """Written to a file named for today, because the reader skips files
        whose date falls outside the window."""
        directory.mkdir(parents=True, exist_ok=True)
        name = directory / f"usage-{utc_now().date().isoformat()}.jsonl"
        body = "\n".join(json.dumps(r) for r in records)
        name.write_text(body + "\n", encoding="utf-8")

    @staticmethod
    def _row(**overrides):
        row = {
            "ts": isoformat(utc_now()),
            "request": "chat.completions",
            "model": "amdoai.gpt-6-sol",
            "backend": "cloud",
            "status": "ok",
            "input_tokens": 1_000,
            "output_tokens": 50,
            "cached_tokens": 400,
        }
        row.update(overrides)
        return row

    def _read(self, folder):
        return {r.model: r for r in read_since(utc_now() - timedelta(hours=1),
                                               directory=folder).by_model}

    def test_two_models_are_reported_separately(self, tmp_path):
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(duration_ms=8_000),
            self._row(model="instinct-coder.glm-5.2", duration_ms=30_000),
        )
        rows = self._read(folder)
        assert set(rows) == {"amdoai.gpt-6-sol", "instinct-coder.glm-5.2"}
        assert rows["instinct-coder.glm-5.2"].duration_ms_median == 30_000

    def test_a_timeout_is_kept_in_the_duration_figures(self, tmp_path):
        """The single most informative latency sample in the set. Excluding
        failures would hide exactly the behaviour this view exists to show."""
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(model="slow", duration_ms=1_000),
            self._row(model="slow", duration_ms=30_000, status="error"),
        )
        row = self._read(folder)["slow"]
        assert row.calls == 2
        assert row.failed_calls == 1
        assert row.duration_ms_max == 30_000

    def test_a_null_timing_is_not_counted_as_zero(self, tmp_path):
        """`ttft_ms` is null on non-streaming cloud calls. Coercing it to 0
        would drag the median toward a value no call ever achieved."""
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(model="m", ttft_ms=None, tokens_per_second=None, duration_ms=100),
            self._row(model="m", ttft_ms=40, tokens_per_second=92.4, duration_ms=200),
        )
        row = self._read(folder)["m"]
        assert row.ttft_ms_median == 40
        assert row.ttft_ms_samples == 1          # not 2
        assert row.tokens_per_second_median == 92.4
        assert row.tokens_per_second_samples == 1

    def test_nothing_reported_stays_null_rather_than_zero(self, tmp_path):
        folder = tmp_path / "usage"
        self._write(folder, self._row(model="m", ttft_ms=None, tokens_per_second=None))
        row = self._read(folder)["m"]
        assert row.ttft_ms_median is None
        assert row.tokens_per_second_median is None
        assert row.ttft_ms_samples == 0

    def test_cloud_models_sort_above_local_ones(self, tmp_path):
        """A chatty local model outspends a cloud call in raw tokens while
        costing nothing, so raw ordering would bury the expensive row."""
        folder = tmp_path / "usage"
        self._write(
            folder,
            self._row(model="Qwen3-8B-GGUF", backend="llamacpp", input_tokens=50_000),
            self._row(model="amdoai.gpt-6-sol", input_tokens=1_000),
        )
        order = [r.model for r in read_since(utc_now() - timedelta(hours=1),
                                             directory=folder).by_model]
        assert order[0] == "amdoai.gpt-6-sol"
