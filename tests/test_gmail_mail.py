# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise the real sync normalization and transaction around an IMAP protocol double."""

import json
from datetime import UTC, datetime

import pytest

from chief_of_staff.auth.gmail_auth import GmailAuth
from chief_of_staff.briefing.collect import persist
from chief_of_staff.connectors.base import FetchContext, Outcome
from chief_of_staff.connectors.gmail import GmailConnector
from chief_of_staff.connectors.registry import build, safe_fetch
from chief_of_staff.integrations import gmail_imap as imap
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.time_utils import Window

START = datetime(2026, 12, 1, tzinfo=UTC)
MAILBOX = "sample@gmail.com"
RAW = (
    b"From: Sample Sender <person@example.org>\r\nTo: sample@gmail.com\r\n"
    b"Subject: =?UTF-8?Q?Review_=E2=9C=93?=\r\nMessage-ID: <a@example.org>\r\n"
    b"Content-Type: multipart/mixed; boundary=b\r\n\r\n"
    b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPlease review today.\r\n"
    b"--b\r\nContent-Disposition: attachment; filename=example.txt\r\n"
    b"Content-Type: text/plain\r\n\r\nsecret attachment\r\n--b--\r\n"
)


class Mailbox:
    def __init__(self):
        self.epoch = b"7"
        self.uids = [10, 11]
        self.commands = []
        self.fail = None
        self.logouts = 0
        self.read = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.logouts += 1

    def login(self, mailbox, password):
        assert (mailbox, password) == (MAILBOX, "test-password")
        return "OK", []

    def select(self, name, readonly):
        assert name == "INBOX" and readonly is True
        return "OK", [b"2"]

    def response(self, field):
        assert field == "UIDVALIDITY"
        return field, [self.epoch]

    def uid(self, cmd, *args):
        self.commands.append((cmd, *args))
        if cmd == "SEARCH" and len(args) == 4:
            cursor = int(args[1].split(":")[-1])
            return "OK", [b" ".join(str(u).encode() for u in self.uids if u <= cursor)]
        if cmd == "FETCH" and args[1] == "(UID FLAGS)":
            flag = r"\Seen" if self.read else ""
            return "OK", [f"1 (UID {u} FLAGS ({flag}))".encode() for u in args[0].split(",")]
        if cmd == "SEARCH":
            return "OK", [b" ".join(str(u).encode() for u in self.uids)]
        assert cmd == "FETCH" and args[1] == "(UID INTERNALDATE FLAGS BODY.PEEK[]<0.262144>)"
        if int(args[0]) == self.fail:
            return "NO", []
        meta = f'1 (UID {args[0]} INTERNALDATE "02-Dec-2026 03:00:00 -0500" FLAGS (\\Seen)'
        return "OK", [(meta.encode(), RAW), b")"]


@pytest.fixture
def inbox(monkeypatch):
    box = Mailbox()

    def connect_tls(host, port, *, ssl_context, timeout):
        assert (host, port, timeout) == ("imap.gmail.com", 993, 30)
        assert ssl_context.check_hostname and ssl_context.verify_mode
        return box

    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", connect_tls)
    monkeypatch.setattr(GmailAuth, "credentials", lambda _: (MAILBOX, "test-password"))
    return box


def test_incremental_restart_and_uidvalidity(inbox, tmp_path):
    path = tmp_path / "test.db"
    db = connect(path)
    migrate(db)

    def read(db, limit=1):
        repo = ItemsRepo(db)
        ctx = FetchContext(
            Window(START, START, 1, "manual"),
            "",
            max_items=limit,
            read_imap_cursor=repo.imap_cursor,
        )
        result = safe_fetch(build("gmail"), ctx)
        assert result.outcome == Outcome.OK, result.error
        persist(
            result.items,
            repo,
            run_id="fixture",
            imap_cursor=result.imap_cursor,
            gmail_unread=result.gmail_unread,
        )
        return result.items

    (first,) = read(db)
    assert first.title == "Review ✓"
    assert first.body == "Please review today."
    assert first.author == "person@example.org"
    assert first.signals.awaiting_me and not first.signals.is_unread
    assert first.created_at.isoformat() == "2026-12-02T08:00:00+00:00"
    assert first.external_id.endswith(".7:10")
    db.close()
    db = connect(path)
    (second,) = read(db)
    assert ("SEARCH", "UID", "11:*") in inbox.commands
    assert second.external_id.endswith(".7:11")
    inbox.read = False
    assert read(db) == [] and ItemsRepo(db).count() == 2
    assert json.loads(ItemsRepo(db).get(first.item_key)["signals_json"])["is_unread"] is True
    assert len([c for c in inbox.commands if c[0] == "FETCH" and "BODY.PEEK" in c[-1]]) == 2
    inbox.epoch = b"8"
    (third,) = read(db)
    assert third.external_id.endswith(".8:10") and ItemsRepo(db).count() == 3
    db.close()


def test_failure_does_not_advance_or_disclose_password(inbox):
    inbox.fail = 11
    ctx = FetchContext(Window(START, START, 1, "manual"), MAILBOX)
    result = safe_fetch(build("gmail"), ctx)
    assert result.outcome == Outcome.FAILED and not result.items and result.imap_cursor is None
    assert "test-password" not in result.error
    assert inbox.logouts == 1


def test_verify_does_not_open_inbox(inbox):
    imap.verify_mailbox(MAILBOX, "test-password")
    assert inbox.commands == [] and inbox.logouts == 1


def test_source_is_independent(inbox):
    assert isinstance(build("gmail"), GmailConnector)
    assert build("outlook_mail").credential == "graph"
    assert build("gmail").check_auth().account == MAILBOX


def test_cursor_and_items_roll_back_together(inbox, tmp_path, monkeypatch):
    db = connect(tmp_path / "rollback.db")
    migrate(db)
    repo = ItemsRepo(db)
    ctx = FetchContext(
        Window(START, START, 1, "manual"), MAILBOX, read_imap_cursor=repo.imap_cursor
    )
    result = safe_fetch(build("gmail"), ctx)
    key, _ = result.imap_cursor

    def fail_after_items(_):
        raise RuntimeError("simulated interrupted transaction")

    monkeypatch.setattr(repo, "mark_calendar_deleted", fail_after_items)
    with pytest.raises(RuntimeError, match="interrupted transaction"):
        persist(
            result.items,
            repo,
            run_id="fixture",
            imap_cursor=result.imap_cursor,
            gmail_unread=result.gmail_unread,
        )
    assert repo.count() == repo.imap_cursor(key) == 0
    db.close()
