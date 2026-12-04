# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The connector contract.

``test_safe_fetch_survives_system_exit`` is the important one here. The skill
clients this project ports from call ``sys.exit(1)`` on any HTTP error, which
raises ``SystemExit`` -- not an ``Exception`` subclass. A registry that caught
only ``Exception`` would let one throttled source terminate the whole 7am run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff.connectors.base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    Signals,
)
from chief_of_staff.connectors.outlook_mail import (
    BODY_CHARS,
    BULK_RECIPIENT_THRESHOLD,
    OutlookMailConnector,
    is_bulk_sender,
    is_noise,
)
from chief_of_staff.connectors.registry import fetch_all, safe_auth, safe_fetch
from chief_of_staff.connectors.text import clean_text as _clean
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 9, 23, 15, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")
ME = "you@example.com"


def ctx(**kwargs) -> FetchContext:
    return FetchContext(window=WINDOW, me=ME, **kwargs)


class Exploding:
    """A connector that fails in each way a real one might."""

    def __init__(self, name: str, exc: BaseException) -> None:
        self.name = name
        self._exc = exc

    def is_configured(self) -> bool:
        return True

    def check_auth(self) -> AuthStatus:
        raise self._exc

    def fetch(self, _ctx: FetchContext) -> FetchResult:
        raise self._exc


class Working:
    name = "working"

    def is_configured(self) -> bool:
        return True

    def check_auth(self) -> AuthStatus:
        return AuthStatus(source=self.name, state=AuthState.OK)

    def fetch(self, _ctx: FetchContext) -> FetchResult:
        return FetchResult(
            source=self.name,
            items=[Item(source=self.name, kind="thing", external_id="1", title="t")],
        )


@pytest.mark.parametrize(
    "exc",
    [
        SystemExit(1),  # what the ported skill clients actually raise
        RuntimeError("boom"),
        TimeoutError("slow"),
        ValueError("bad json"),
        MemoryError(),
    ],
    ids=["SystemExit", "RuntimeError", "TimeoutError", "ValueError", "MemoryError"],
)
def test_safe_fetch_never_raises(exc):
    result = safe_fetch(Exploding("bad", exc), ctx())
    assert result.outcome is Outcome.FAILED
    assert not result.ok
    assert type(exc).__name__ in result.error


def test_safe_fetch_lets_keyboard_interrupt_through():
    """Ctrl+C means the user wants the run to stop, not a recorded source failure."""
    with pytest.raises(KeyboardInterrupt):
        safe_fetch(Exploding("bad", KeyboardInterrupt()), ctx())


def test_one_failure_does_not_stop_the_others():
    """The PRD: a failed source is flagged while the others keep contributing."""
    results = fetch_all([Exploding("bad", SystemExit(1)), Working()], ctx())
    by_source = {r.source: r for r in results}

    assert by_source["bad"].outcome is Outcome.FAILED
    assert by_source["working"].outcome is Outcome.OK
    assert by_source["working"].contributed


def test_safe_auth_never_raises():
    status = safe_auth(Exploding("bad", SystemExit(1)))
    assert status.state is AuthState.UNKNOWN


def test_safe_fetch_records_duration():
    assert safe_fetch(Working(), ctx()).duration_ms >= 0


class TestItemIdentity:
    def test_item_key_is_stable_across_text_changes(self):
        base = dict(source="s", kind="k", external_id="42")
        assert Item(**base, title="one").item_key == Item(**base, title="two").item_key

    def test_content_hash_tracks_substance(self):
        base = dict(source="s", kind="k", external_id="42")
        assert Item(**base, title="one").content_hash != Item(**base, title="two").content_hash

    def test_content_hash_is_stable_for_identical_content(self):
        a = Item(source="s", kind="k", external_id="42", title="x", body="y")
        b = Item(source="s", kind="k", external_id="42", title="x", body="y")
        assert a.content_hash == b.content_hash


class TestNoiseFilter:
    @pytest.mark.parametrize(
        "sender,subject",
        [
            ("noreply@example.com", "Anything"),
            ("mailer-daemon@example.com", "Delivery failure"),
            ("someone@example.com", "Accepted: Weekly sync"),
            ("someone@example.com", "Out of Office"),
            ("svc.jiraadmin@example.com", "New token"),
            ("autonotification@concursolutions.com", "Expense Report Status"),
        ],
    )
    def test_filters_automated(self, sender, subject):
        assert is_noise(sender, subject)

    @pytest.mark.parametrize(
        "sender,subject",
        [
            ("manager@example.com", "Design review"),
            ("colleague@example.com", "RE: Roadmap thread"),
            ("someone@example.com", "Can you review this by Friday?"),
            # Real senders whose domains merely contain a suspicious substring.
            ("partner@email-systems-corp.com", "Contract review"),
            ("dev@mailchimp.com", "Re: our integration"),
        ],
    )
    def test_keeps_real_mail(self, sender, subject):
        assert not is_noise(sender, subject)

    # Sending-domain shapes an ESP actually uses, not addresses from anyone's mailbox.
    @pytest.mark.parametrize(
        "sender",
        [
            "invites@calendar.luma-mail.com",
            "replyto@email.microsoft.com",
            "team@mail.cursor.com",
            "events@calendar.luma-mail.com",
        ],
    )
    def test_bulk_sender_domains_are_noise(self, sender):
        assert is_bulk_sender(sender)
        assert is_noise(sender, "Anything at all")

    @pytest.mark.parametrize(
        "sender",
        [
            "manager@example.com",
            "someone@cursor.com",
            "person@microsoft.com",
            "",
            "not-an-address",
        ],
    )
    def test_ordinary_domains_are_not_bulk(self, sender):
        """A colleague is at company.com; nobody's personal mail arrives from
        mail.company.com."""
        assert not is_bulk_sender(sender)

    def test_ambiguous_bulk_domains_are_deliberately_kept(self):
        """email-marriott.com really is a sending domain, but the rule that
        catches it would equally catch a real company called email-systems.
        One marketing email is a cheaper mistake than one dropped partner."""
        assert not is_bulk_sender("marriottbonvoy@email-marriott.com")

    def test_esp_names_match_only_in_subdomain_position(self):
        """us1.mailchimp.com is a sending host; mailchimp.com is a company
        whose employees send ordinary mail."""
        assert is_bulk_sender("bounce@us1.mailchimp.com")
        assert not is_bulk_sender("dev@mailchimp.com")

    def test_meeting_forward_notification_is_noise(self):
        """Outlook generates these from a real colleague's address, so no
        sender rule catches them -- and the model turned one into
        "review: Check Meeting Forward Notification"."""
        assert is_noise("sender@example.com", "Meeting Forward Notification: Design review")


class TestSignals:
    def _message(self, *, sender: str, to: list[str], cc: list[str] | None = None) -> dict:
        return {
            "id": "m1",
            "subject": "Subject",
            "from": {"emailAddress": {"address": sender, "name": "N"}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in (cc or [])],
            "receivedDateTime": "2026-09-23T14:00:00Z",
            "isRead": True,
            "bodyPreview": "hello",
        }

    def _item(self, message: dict, **kwargs) -> Item:
        connector = OutlookMailConnector.__new__(OutlookMailConnector)
        sender = message["from"]["emailAddress"]["address"]
        return connector._to_item(message, ctx(**kwargs), sender, message["subject"])

    def test_direct_mail_is_awaiting_me(self):
        item = self._item(self._message(sender="a@example.com", to=[ME]))
        assert item.signals.awaiting_me

    def test_broadcast_is_not_awaiting_me(self):
        """Being one of 50 recipients is not someone waiting on you. Without
        this the signal fired on 87% of a real inbox."""
        recipients = [f"p{i}@example.com" for i in range(BULK_RECIPIENT_THRESHOLD + 1)] + [ME]
        item = self._item(self._message(sender="a@example.com", to=recipients))
        assert not item.signals.awaiting_me
        assert item.signals.mentions_me

    def test_cc_only_is_not_awaiting_me(self):
        item = self._item(self._message(sender="a@example.com", to=["other@example.com"], cc=[ME]))
        assert not item.signals.awaiting_me
        assert item.signals.mentions_me

    def test_my_own_mail_is_not_awaiting_me(self):
        item = self._item(self._message(sender=ME, to=["other@example.com"]))
        assert item.signals.i_authored
        assert not item.signals.awaiting_me

    def test_chain_distance_is_attached(self):
        item = self._item(
            self._message(sender="boss@example.com", to=[ME]),
            chain={"boss@example.com": 1},
        )
        assert item.signals.from_chain
        assert item.signals.chain_distance == 1

    def test_off_chain_sender_has_no_distance(self):
        item = self._item(self._message(sender="stranger@example.com", to=[ME]))
        assert not item.signals.from_chain
        assert item.signals.chain_distance is None

    @pytest.mark.parametrize(
        "text", ["Please review by Friday", "This is due tomorrow", "Need this ASAP"]
    )
    def test_deadline_is_detected(self, text):
        message = self._message(sender="a@example.com", to=[ME])
        message["bodyPreview"] = text
        assert self._item(message).signals.has_deadline

    def test_no_false_deadline(self):
        message = self._message(sender="a@example.com", to=[ME])
        message["subject"] = "Notes from the sync"
        message["bodyPreview"] = "Here is a summary of what we discussed."
        assert not self._item(message).signals.has_deadline


def test_signals_serialize_for_storage():
    assert Signals(awaiting_me=True, chain_distance=1).as_dict()["awaiting_me"] is True


class TestBodyCapture:
    """The full message is stored, not Graph's ~250-char preview.

    Measured on a real inbox: preview median 234 chars, body median 1549. One
    mail titled "Meeting Notes and Action Items" had 67 characters of preview
    and 5042 of body -- extraction cannot work from the former.
    """

    def _message(self, *, body: str | None, preview: str = "") -> dict:
        message = {
            "id": "m1",
            "subject": "S",
            "from": {"emailAddress": {"address": "a@example.com", "name": "N"}},
            "toRecipients": [{"emailAddress": {"address": ME}}],
            "ccRecipients": [],
            "receivedDateTime": "2026-09-23T14:00:00Z",
            "isRead": True,
            "bodyPreview": preview,
        }
        if body is not None:
            message["body"] = {"contentType": "text", "content": body}
        return message

    def _item(self, message: dict) -> Item:
        connector = OutlookMailConnector.__new__(OutlookMailConnector)
        return connector._to_item(message, ctx(), "a@example.com", message["subject"])

    def test_full_body_is_kept(self):
        body = "line one\n\nline two " + "x" * 2000
        item = self._item(self._message(body=body, preview="line one"))
        assert len(item.body) > 2000
        assert "line two" in item.body

    def test_falls_back_to_preview_when_body_missing(self):
        """Drafts and some item types come back with no body at all."""
        item = self._item(self._message(body=None, preview="only a preview"))
        assert item.body == "only a preview"

    def test_falls_back_when_body_is_empty(self):
        item = self._item(self._message(body="", preview="preview text"))
        assert item.body == "preview text"

    def test_body_is_capped(self):
        """A pathological thread must not dominate the database or the prompt."""
        item = self._item(self._message(body="y" * (BODY_CHARS * 2)))
        assert len(item.body) == BODY_CHARS


class TestClean:
    def test_strips_invisible_characters(self):
        """Zero-width marks are not whitespace to str.split(), so naive
        normalization leaves them to cost tokens and break matching."""
        assert _clean("a​b﻿c‍d") == "abcd"

    def test_preserves_paragraph_structure(self):
        """Extraction reads lists and quoted replies; flattening loses them."""
        assert _clean("<p>one</p><p>two</p>") == "one\ntwo"

    def test_collapses_excess_blank_lines(self):
        assert _clean("a\n\n\n\n\nb") == "a\n\nb"

    def test_decodes_entities(self):
        assert _clean("a &amp; b&nbsp;c") == "a & b c"

    def test_strips_tags(self):
        assert "script" not in _clean("<script>x</script>hello")

    def test_handles_empty(self):
        assert _clean("") == ""
        assert _clean(None) == ""
