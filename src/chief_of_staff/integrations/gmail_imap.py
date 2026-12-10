# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read the Gmail inbox over verified IMAPS using a Google app password."""

from __future__ import annotations

import hashlib
import imaplib
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime

from ..connectors.base import Item, Signals
from ..connectors.text import clean_text, mentions_deadline
from ..errors import AuthError, CosError
from ..net.tls import ssl_context

HOST = "imap.gmail.com"
# Cap the wire payload, including attachments, before parsing untrusted MIME.
FETCH = "(UID INTERNALDATE FLAGS BODY.PEEK[]<0.262144>)"
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


@contextmanager
def _session(mailbox: str, app_password: str) -> Iterator[imaplib.IMAP4_SSL]:
    if not mailbox or any(ord(c) < 32 for c in mailbox + app_password):
        raise AuthError("gmail", "Invalid personal mailbox credentials.")
    try:
        with imaplib.IMAP4_SSL(HOST, 993, ssl_context=ssl_context(), timeout=30) as client:
            try:
                client.login(mailbox, app_password)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                raise AuthError("gmail", "Gmail rejected the mailbox sign-in.") from None
            yield client
    except (OSError, imaplib.IMAP4.error):
        raise CosError("Could not communicate with the Gmail IMAP server.") from None


def verify_mailbox(mailbox: str, app_password: str) -> None:
    with _session(mailbox, app_password):
        pass


@dataclass
class InboxPage:
    messages: list[Item]
    cursor_key: str
    last_uid: int
    unread: dict[str, bool]


def _message(raw: bytes, meta: bytes, external_id: str, scope: str, mailbox: str) -> Item:
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    part = mail.get_body(preferencelist=("plain", "html"))
    body = ""
    if part is not None:
        decoded = part.get_payload(decode=True)
        if isinstance(decoded, bytes):
            try:
                body = decoded.decode(part.get_content_charset() or "utf-8", errors="replace")
            except LookupError:
                body = decoded.decode("utf-8", errors="replace")
    stamp = re.search(rb'INTERNALDATE "([^"]+)"', meta, re.I)
    if not stamp:
        raise CosError("Gmail omitted the message delivery date.")
    try:
        received = parsedate_to_datetime(stamp[1].decode("ascii").replace("-", " ", 2))
    except (ValueError, UnicodeError):
        raise CosError("Gmail returned an invalid delivery date.") from None
    if received.tzinfo is None:
        raise CosError("Gmail returned a delivery date without a timezone.")
    flags = {flag.lower() for flag in imaplib.ParseFlags(meta)}
    sender_name, sender = next(iter(getaddresses(mail.get_all("From", []))), ("", ""))
    sender = sender.casefold()
    to = [addr.casefold() for _, addr in getaddresses(mail.get_all("To", [])) if addr]
    cc = [addr.casefold() for _, addr in getaddresses(mail.get_all("Cc", [])) if addr]
    me = mailbox.casefold()
    references = str(
        mail.get("References") or mail.get("In-Reply-To") or mail.get("Message-ID") or ""
    ).split()
    title = str(mail.get("Subject") or "(no subject)")
    body = clean_text(body)[:32_000]
    return Item(
        source="gmail",
        kind="message",
        external_id=external_id,
        title=title,
        body=body,
        author=sender,
        scope="inbox",
        created_at=received.astimezone(UTC),
        updated_at=received.astimezone(UTC),
        thread_key=f"{scope}:{references[0]}" if references else None,
        raw={"to": to, "cc": cc, "from_name": sender_name},
        signals=Signals(
            is_recent=True,
            i_authored=me == sender,
            i_participated=me == sender or me in to or me in cc,
            awaiting_me=me != sender and me in to and len(to) + len(cc) <= 10,
            mentions_me=me in to or me in cc,
            is_unread=b"\\seen" not in flags,
            has_deadline=mentions_deadline(title, body[:240]),
        ),
    )


def _refresh_flags(client: imaplib.IMAP4_SSL, key: str, cursor: int, date: str) -> dict[str, bool]:
    # Refresh flags for the already-indexed range in this sync window without
    # downloading any old message bodies or changing the mailbox's read state.
    status, data = client.uid("SEARCH", "UID", f"1:{cursor}", "SINCE", date)
    if status != "OK" or not data or not isinstance(data[0], bytes):
        raise CosError("Gmail flag search failed.")
    uids = data[0].split()
    if any(not uid.isdigit() for uid in uids):
        raise CosError("Gmail returned an invalid flag UID.")
    unread = {}
    for offset in range(0, len(uids), 250):
        group = b",".join(uids[offset : offset + 250]).decode("ascii")
        status, rows = client.uid("FETCH", group, "(UID FLAGS)")
        if status != "OK":
            raise CosError("Gmail could not refresh message flags.")
        for row in rows:
            if isinstance(row, bytes) and (uid := re.search(rb"\bUID (\d+)\b", row)):
                if b"FLAGS (" in row:
                    flags = {flag.lower() for flag in imaplib.ParseFlags(row)}
                    unread[f"{key}:{int(uid[1])}"] = b"\\seen" not in flags
    return unread


def inbox_page(
    mailbox: str,
    app_password: str,
    since: datetime,
    limit: int,
    read_cursor: Callable[[str], int] | None,
) -> InboxPage:
    with _session(mailbox, app_password) as client:
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            raise CosError("Gmail would not open the inbox read-only.")
        _, values = client.response("UIDVALIDITY")
        if not values or not isinstance(values[0], bytes) or not values[0].isdigit():
            raise CosError("Gmail omitted the inbox UIDVALIDITY.")
        account = hashlib.sha256(mailbox.strip().casefold().encode()).hexdigest()
        key = f"gmail.inbox.{account}.{int(values[0])}"
        cursor = read_cursor(key) if read_cursor else 0
        start = since.astimezone(UTC)
        date = f"{start.day:02}-{_MONTHS[start.month - 1]}-{start.year}"
        criteria = ("UID", f"{cursor + 1}:*") if cursor else ("SINCE", date)
        status, data = client.uid("SEARCH", *criteria)
        if status != "OK" or not data or not isinstance(data[0], bytes):
            raise CosError("Gmail inbox search failed.")
        # IMAP's N:* also matches the current last UID when N exceeds it.
        uid_values = data[0].split()
        if any(not value.isdigit() for value in uid_values):
            raise CosError("Gmail returned an invalid message UID.")
        uids = sorted(uid for uid in map(int, uid_values) if uid > cursor)
        page = InboxPage(
            [], key, cursor, _refresh_flags(client, key, cursor, date) if cursor else {}
        )
        for uid in uids[: max(0, limit)]:
            status, rows = client.uid("FETCH", str(uid), FETCH)
            if status != "OK":
                raise CosError("Gmail inbox fetch failed.")
            for row in rows:
                if isinstance(row, tuple):
                    meta, raw = row
                    # A server can place FLAGS, UID or INTERNALDATE after the literal.
                    meta = b" ".join([meta, *(tail for tail in rows if isinstance(tail, bytes))])
                    if not re.search(rb"\bUID " + str(uid).encode() + rb"\b", meta):
                        raise CosError("Gmail returned an unexpected message UID.")
                    message = _message(raw, meta, f"{key}:{uid}", key, mailbox)
                    if cursor or (message.created_at is not None and message.created_at >= start):
                        page.messages.append(message)
                    break
            else:
                # An expunged UID returns OK and no literal. Retry malformed responses.
                if any(row for row in rows):
                    raise CosError("Gmail returned an incomplete message.")
            page.last_uid = uid
        return page
