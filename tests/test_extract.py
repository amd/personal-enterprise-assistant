# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Extraction: validating what a model says into something keyable.

The rule this module enforces is that the model supplies content, never key
material. ``task_key`` is ``(cluster_key, intent)``, so ``TestCoerceIntent``
is really a test about duplicate prevention: an intent that slips through
unvalidated becomes a key nobody can reproduce, and the same work shows up
twice tomorrow.

``TestParseCandidates`` covers the other half -- a model reply is untrusted
input, and one malformed element must cost that element and nothing else.
"""

from __future__ import annotations

import pytest

from chief_of_staff.briefing.extract import (
    NO_THINK,
    PERSONAL_SIGNALS,
    Candidate,
    Intent,
    build_classify_prompt,
    build_prompt,
    coerce_intent,
    has_personal_signal,
    is_actionable,
    is_digest_only,
    is_task_candidate,
    parse_candidates,
)
from chief_of_staff.connectors.base import Item, Signals
from chief_of_staff.models.router import extract_json

CLUSTER = "jira:ORCH-1"
KEYS = ("jira:issue:ORCH-1",)


def parse(payload):
    return parse_candidates(payload, CLUSTER, KEYS)


def _marker_line(prompt: str) -> str:
    """The bracketed signal marker on an item's header line, or "".

    Checked instead of the whole prompt: the rules section legitimately
    mentions words like "manager" while telling the model *not* to use them,
    so a prompt-wide substring search asserts the opposite of what it reads.
    """
    for line in prompt.splitlines():
        if line.startswith("--- ") and "[" in line:
            return line[line.index("[") : line.rindex("]") + 1]
    return ""


class TestCoerceIntent:
    @pytest.mark.parametrize("intent", list(Intent))
    def test_every_member_round_trips(self, intent):
        assert coerce_intent(intent.value) is intent

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("Reply", Intent.REPLY),
            ("  REVIEW  ", Intent.REVIEW),
            ("follow up", Intent.FOLLOW_UP),
            ("follow-up", Intent.FOLLOW_UP),
            ("respond", Intent.REPLY),
            ("approve", Intent.REVIEW),
            ("pull_request", Intent.REVIEW),
            ("meeting", Intent.ATTEND),
            ("chase", Intent.FOLLOW_UP),
        ],
    )
    def test_near_misses_snap(self, text, expected):
        """Models reach for synonyms constantly; dropping a real task over
        wording is worse than accepting a known alias."""
        assert coerce_intent(text) is expected

    @pytest.mark.parametrize(
        "value",
        [None, "", "   ", "escalate", "ponder", 42, [], {}, True,
         # Removed from the vocabulary on purpose -- see the Intent docstring.
         "read", "fyi", "informational", "note"],
    )
    def test_unknown_values_are_rejected_not_defaulted(self, value):
        """Guessing a default would file the task under the wrong intent, and
        a wrong intent is a different key -- which is a duplicate."""
        assert coerce_intent(value) is None


class TestParseCandidates:
    def test_a_plain_array(self):
        out = parse([{"intent": "reply", "title": "Answer Dana", "why": "asked directly"}])
        assert out == [
            Candidate(CLUSTER, Intent.REPLY, "Answer Dana", "asked directly", KEYS)
        ]

    def test_empty_array_is_a_valid_answer(self):
        """"Nothing to do here" is the most common correct answer, and a
        briefing that invents work is worse than a short one."""
        assert parse([]) == []

    @pytest.mark.parametrize("key", ["tasks", "items", "actions", "result", "output"])
    def test_a_wrapped_array_is_unwrapped(self, key):
        """Models routinely wrap the array; failing over presentation would
        discard real extractions."""
        assert len(parse({key: [{"intent": "do", "title": "Ship it"}]})) == 1

    def test_a_bare_object_is_accepted(self):
        assert len(parse({"intent": "do", "title": "Ship it"})) == 1

    def test_an_unrecognised_object_yields_nothing(self):
        assert parse({"summary": "no intent here"}) == []

    def test_one_bad_element_does_not_cost_the_others(self):
        out = parse(
            [
                {"intent": "nonsense", "title": "dropped"},
                "not an object",
                {"intent": "reply", "title": "kept"},
            ]
        )
        assert [c.title for c in out] == ["kept"]

    def test_a_missing_title_is_dropped(self):
        assert parse([{"intent": "reply"}]) == []

    def test_a_blank_title_is_dropped(self):
        assert parse([{"intent": "reply", "title": "   "}]) == []

    def test_duplicate_intents_collapse(self):
        """(cluster, intent) is the key, so a second one would collide anyway.
        Keeping the first is the stable choice."""
        out = parse([{"intent": "reply", "title": "first"}, {"intent": "reply", "title": "second"}])
        assert [c.title for c in out] == ["first"]

    def test_distinct_intents_both_survive(self):
        out = parse([{"intent": "reply", "title": "a"}, {"intent": "review", "title": "b"}])
        assert len(out) == 2

    def test_long_text_is_capped(self):
        out = parse([{"intent": "do", "title": "x" * 500, "why": "y" * 900}])
        assert len(out[0].title) == 120
        assert len(out[0].why) == 300

    @pytest.mark.parametrize("payload", [None, "text", 42, True])
    def test_non_list_payloads_are_survivable(self, payload):
        assert parse(payload) == []

    def test_evidence_is_carried(self):
        assert parse([{"intent": "do", "title": "t"}])[0].item_keys == KEYS


class TestVocabulary:
    def test_there_is_no_read_intent(self):
        """It behaved as an escape hatch: given an informational cluster the
        model reached for "read: Read the message" rather than returning [].
        A to-do list padded with "read this" teaches the user to ignore it."""
        assert not hasattr(Intent, "READ")
        assert coerce_intent("read") is None

    def test_informational_synonyms_do_not_smuggle_a_task_back_in(self):
        for word in ("fyi", "info", "informational", "note", "read"):
            assert coerce_intent(word) is None, word


class TestPrompt:
    def _item(self, **kw):
        kw.setdefault("body", "Please look before Friday.")
        return Item(
            source="outlook_mail", kind="message", external_id="m1",
            title="Review the plan", **kw
        )

    def test_names_every_intent(self):
        prompt = build_prompt(CLUSTER, [self._item()])
        for intent in Intent:
            assert f'"{intent.value}"' in prompt

    def test_ends_with_no_think(self):
        """Without it Qwen3 can spend the whole budget on reasoning and return
        empty content with finish_reason=stop."""
        assert build_prompt(CLUSTER, [self._item()]).endswith(NO_THINK)

    def test_signals_are_stated_not_left_implicit(self):
        prompt = build_prompt(CLUSTER, [self._item(signals=Signals(awaiting_me=True))])
        assert "addressed directly to the user" in prompt

    def test_someone_close_is_called_out(self):
        item = self._item(signals=Signals(from_chain=True, chain_distance=1))
        assert "from someone the user works with directly" in build_prompt(CLUSTER, [item])

    def test_proximity_is_not_reported_as_a_relation(self):
        """Distance 1 is manager *or* direct report and the item carries no
        relation to tell them apart. Naming one is a coin flip the model then
        repeats as fact, so the prompt must not name either."""
        item = self._item(signals=Signals(from_chain=True, chain_distance=1))
        marker = _marker_line(build_prompt(CLUSTER, [item]))
        assert "manager" not in marker
        assert "report" not in marker

    def test_a_distant_colleague_is_not_called_out(self):
        item = self._item(signals=Signals(from_chain=True, chain_distance=2))
        assert _marker_line(build_prompt(CLUSTER, [item])) == ""

    def test_the_model_is_told_to_name_people(self):
        """Titles read "Respond to the manager's request" -- unidentifiable in
        a list, and wrong whenever the sender was not in fact a manager."""
        assert "Name people." in build_prompt(CLUSTER, [self._item()])

    def test_bodies_are_bounded(self):
        """One pathological thread must not dominate the extraction budget."""
        prompt = build_prompt(CLUSTER, [self._item(body="x" * 10_000)])
        assert len(prompt) < 4_000


class TestTaskCandidacy:
    """The deterministic precondition in front of both model calls.

    Measured across 37 clusters and all six sources, the model returned an
    empty list *zero* times despite being told to. It is a task generator, not
    a task detector. Every GitHub cluster became "review the pull request" for
    a repository the user has no part in. Deciding candidacy in code costs
    nothing and removes the whole class.
    """

    def _item(self, source="outlook_mail", *, raw=None, **signals):
        return Item(
            source=source, kind="message", external_id="1", title="t",
            signals=Signals(**signals), raw=raw or {},
        )

    @pytest.mark.parametrize("signal", PERSONAL_SIGNALS)
    def test_any_personal_signal_qualifies(self, signal):
        assert is_task_candidate([self._item(**{signal: True})])

    def test_nothing_personal_does_not_qualify(self):
        """A stranger's pull request in a public repo. Nine of these became
        "review the pull request" before this test existed."""
        assert not is_task_candidate([self._item("github")])

    def test_i_participated_does_not_qualify(self):
        """True of every calendar event and Teams conversation the user owns,
        so it would nullify the test for the sources that need it."""
        assert not is_task_candidate([self._item("teams", i_participated=True)])

    def test_from_chain_alone_does_not_qualify(self):
        """It says a colleague is involved, not that anything is being asked.
        It let a peer's holiday through purely because the peer reports nearby."""
        assert "from_chain" not in PERSONAL_SIGNALS
        assert not is_task_candidate([self._item("outlook_calendar", from_chain=True)])

    def test_mentions_me_still_qualifies(self):
        """Weak -- it means "in To or CC" -- but dropping it was measured and
        rejected: it would also have discarded "Meeting Notes and Action
        Items", which is exactly what this product exists to surface."""
        assert is_task_candidate([self._item(mentions_me=True)])

    def test_hacker_news_is_never_a_task(self):
        """There is no "me" on HN, so the question has no honest answer."""
        assert is_digest_only([self._item("hackernews")])
        assert not is_task_candidate([self._item("hackernews", awaiting_me=True)])

    def test_a_mixed_cluster_is_not_digest_only(self):
        """An HN story someone emailed about is still work."""
        items = [self._item("hackernews"), self._item(awaiting_me=True)]
        assert not is_digest_only(items)
        assert is_task_candidate(items)

    def test_a_cancelled_event_is_never_a_task(self):
        """The one thing that definitively needs nothing done -- and the model
        produced "do: Check if the event is relevant" for one."""
        cancelled = self._item("outlook_calendar", awaiting_me=True, raw={"is_cancelled": True})
        assert not is_task_candidate([cancelled])

    def test_an_empty_cluster_is_not_a_candidate(self):
        assert not is_task_candidate([])

    def test_one_signal_anywhere_in_the_cluster_is_enough(self):
        items = [self._item(), self._item(awaiting_me=True)]
        assert has_personal_signal(items)


class TestClassifyGate:
    """One cheap local call in front of the expensive one.

    Its value was measured, and so was its model: on six real inbox items
    Qwen3-1.7B answered ACTION to all six -- 3/6 by base rate, not judgement.
    Qwen3-8B scored 6/6 on the same set, so classify shares extract's model.
    """

    @pytest.mark.parametrize(
        "reply", ["IGNORE", " ignore ", "IGNORE" + chr(10), "Answer: IGNORE"]
    )
    def test_ignore_closes_the_gate(self, reply):
        assert not is_actionable(reply)

    @pytest.mark.parametrize("reply", ["ACTION", "action", "ACTION - needs a reply"])
    def test_action_opens_it(self, reply):
        assert is_actionable(reply)

    @pytest.mark.parametrize("reply", ["", "   ", "maybe?", "I am not sure", None])
    def test_an_unreadable_answer_lets_the_item_through(self, reply):
        """The gate saves tokens; it is not the last word. Extraction still has
        judgement, so a confused gate must never silently drop real work."""
        assert is_actionable(reply)

    def test_a_reply_naming_both_words_opens_the_gate(self):
        """Ambiguity resolves toward keeping the item."""
        assert is_actionable("Not IGNORE, this is ACTION")

    def test_the_prompt_carries_sender_and_subject(self):
        item = Item(
            source="outlook_mail", kind="message", external_id="m1",
            title="Quarterly rewards", author="rewards@corp.com", body="You earned $75",
        )
        prompt = build_classify_prompt([item])
        assert "rewards@corp.com" in prompt
        assert "Quarterly rewards" in prompt
        assert prompt.endswith(NO_THINK)

    def test_the_prompt_mentions_related_items(self):
        items = [
            Item(source="outlook_mail", kind="message", external_id=str(i), title="t")
            for i in range(3)
        ]
        assert "2 more related item(s)" in build_classify_prompt(items)


class TestExtractJson:
    """A model reply is prose that happens to contain JSON."""

    def test_plain(self):
        assert extract_json('[{"a": 1}]') == [{"a": 1}]

    def test_fenced(self):
        assert extract_json('```json\n[{"a": 1}]\n```') == [{"a": 1}]

    def test_unlabelled_fence(self):
        assert extract_json('```\n{"a": 1}\n```') == {"a": 1}

    def test_thinking_block_is_stripped(self):
        """Qwen3 emits its reasoning pass in <think> when /no_think is
        omitted, and the JSON we want is after it."""
        assert extract_json('<think>hmm, maybe</think>\n[{"a": 1}]') == [{"a": 1}]

    def test_prose_around_json(self):
        assert extract_json('Here you go: [{"a": 1}] hope that helps') == [{"a": 1}]

    def test_prose_containing_braces_still_finds_the_array(self):
        assert extract_json('Note {see below}: [{"a": 1}]') == [{"a": 1}]

    def test_empty_array(self):
        assert extract_json("[]") == []

    @pytest.mark.parametrize("text", ["", "no json at all", "{unclosed"])
    def test_unparseable_raises_rather_than_returning_junk(self, text):
        with pytest.raises(ValueError):
            extract_json(text)
