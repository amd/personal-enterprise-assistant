# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Outlook mail connector.

Signals are derived here rather than asked of a model. ``i_authored`` from the
sender address, ``awaiting_me`` from being a direct To: recipient on something
the user did not send, ``from_chain`` from the org chain. Three string compares
replace a judgment call that an LLM would get wrong some of the time and charge
for every time.

Automated noise is filtered before any of that, deterministically. The pattern
is salvaged from a prior triage tool whose email fetcher was otherwise a
cautionary tale: pre-filtering calendar acknowledgements and no-reply senders
costs nothing and keeps them out of the extraction budget entirely.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..errors import AuthError, CosError
from ..integrations.graph.client import GraphClient
from ..time_utils import parse_iso
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    Signals,
)
from .registry import register
from .text import clean_text, contribution, mentions_deadline

SOURCE = "outlook_mail"

# Full message text is stored, not Graph's ~250-char bodyPreview. Extraction
# cannot do its job from a preview -- a mail titled "Meeting Notes and Action
# Items" arrived with 67 characters of preview, containing none of the actions.
#
# Capped anyway: a pathological thread should not dominate the database, the
# extraction prompt, or an item_revisions row. 32k characters is roughly 8k
# tokens, which covers essentially every real email.
BODY_CHARS = 32_000
PREVIEW_CHARS = 240

SELECT = (
    "id,conversationId,subject,from,toRecipients,ccRecipients,"
    "receivedDateTime,sentDateTime,isRead,isDraft,bodyPreview,body,webLink"
)

# Ask Graph for text rather than HTML. Stripping tags ourselves loses list and
# quote structure that the extraction stage genuinely uses.
PREFER_TEXT = {"Prefer": 'outlook.body-content-type="text"'}

# Above this many To: recipients, the mail is a broadcast. Being on the list
# does not mean anyone is waiting on you. Chosen from observed data: real
# direct mail clustered at 1-9 recipients, distribution lists at 49-50.
BULK_RECIPIENT_THRESHOLD = 10

# Senders that never produce a task. Extended from observed traffic -- the
# original list missed every automated sender actually hitting this mailbox.
SKIP_SENDER_PATTERNS = (
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "mailer-daemon",
    "postmaster@",
    "calendar@",
    "notifications@",
    "jiraadmin",
    "emailreminder",
    "alert@",
    "alerts@",
    "newsletter",
    "marketing@",
    "marketing-email",
    "autonotification",
    "bounce",
)

# NOTE: this list is heuristic and was tuned against a single morning's inbox.
# It catches the obvious automated senders and deliberately stops there --
# guessing further risks dropping real work, which is the worse error. Revisit
# in M4, when extraction quality can actually be measured, and consider making
# it user-editable rather than hardcoded (org newsletters differ per company).

# Subjects that are acknowledgements, not work.
SKIP_SUBJECT_PATTERNS = (
    "out of office",
    "automatic reply",
    "accepted:",
    "declined:",
    "tentative:",
    "canceled:",
    "cancelled:",
    "undeliverable",
    "password will expire",
    # Outlook generates this when an invitee forwards a meeting. It comes from
    # a real colleague's address, so no sender rule catches it, and the model
    # dutifully turned one into "review: Check Meeting Forward Notification".
    "meeting forward notification",
)

# Domains an email service provider sends bulk mail from. Derived from a real
# mailbox rather than imagined: of 17 messages that looked like they awaited a
# reply, 8 were marketing, every one addressed to exactly one recipient, and
# most arrived from a domain of this shape.
#
# Structural, and therefore safe: no colleague's address lives at a sending
# subdomain of their own company.
BULK_DOMAIN_PREFIXES = ("mail.", "email.", "e.", "news.", "info.", "mktg.", "marketing.")

# A registrable domain whose last label ends in "-mail" is an ESP convention
# (luma-mail.com, acme-mail.com). Narrower than a bare "-mail" substring on
# purpose.
BULK_DOMAIN_SUFFIX = "-mail"

# Email service providers. These are matched only in *subdomain* position:
# us1.mailchimp.com is a sending host, mailchimp.com is a company whose
# employees send ordinary mail. A first draft matched the bare domain and a
# test immediately caught it dropping "dev@mailchimp.com".
ESP_NAMES = (
    "sendgrid", "mailchimp", "mailgun", "sparkpost", "amazonses",
    "constantcontact", "hubspot", "marketo", "salesforce", "mailer",
)


def is_bulk_sender(address: str) -> bool:
    """Whether the sender's domain belongs to a bulk-mail service.

    Deliberately conservative. Dropping a marketing email costs nothing;
    dropping a partner's message costs the user real work, so anything
    ambiguous is kept. An earlier draft also matched "email-" anywhere, which
    caught email-marriott.com but would equally have caught a real company
    called email-systems-corp -- not worth one marketing email.
    """
    _, _, domain = (address or "").lower().partition("@")
    if "." not in domain:
        return False
    if domain.startswith(BULK_DOMAIN_PREFIXES):
        return True

    labels = domain.split(".")
    registrable = labels[-2] if len(labels) >= 2 else ""
    if registrable.endswith(BULK_DOMAIN_SUFFIX):
        return True

    # An ESP name only indicates bulk when the address is at a *sending host*
    # rather than the company's own domain: us1.mailchimp.com sends campaigns,
    # mailchimp.com is where their employees read their mail. The presence of
    # a subdomain is what separates the two.
    if len(labels) < 3:
        return False
    return any(name in domain for name in ESP_NAMES)


# Where this filter deliberately stops. Several bulk senders survive it -- an
# internal newsletter, an employee-rewards blast, a couple of conference
# invites -- because nothing structural distinguishes them from real mail.
# Writing rules for those means over-fitting to one mailbox, which is how a
# filter starts dropping somebody else's real work. Structural noise is caught
# here; judgement belongs to the `classify` tag, which exists for that.


def _address(entry: dict[str, Any] | None) -> str:
    # Graph omits `from` entirely on some item types, so None is a real input.
    return str((entry or {}).get("emailAddress", {}).get("address", "")).lower()


def is_noise(sender: str, subject: str) -> bool:
    """Deterministic pre-filter. Cheap, and keeps junk out of the token budget."""
    low_sender = sender.lower()
    if any(pattern in low_sender for pattern in SKIP_SENDER_PATTERNS):
        return True
    if is_bulk_sender(low_sender):
        return True
    low_subject = (subject or "").lower()
    return any(pattern in low_subject for pattern in SKIP_SUBJECT_PATTERNS)


class OutlookMailConnector:
    name = SOURCE
    credential = "graph"

    def __init__(self, client: GraphClient | None = None) -> None:
        self._client = client or GraphClient()

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        # Mail needs no per-user scope selection: the mailbox is the mailbox.
        # Being signed in to Graph is the whole configuration.
        return self._client.auth.is_authenticated()

    def check_auth(self) -> AuthStatus:
        if not self._client.auth.is_authenticated():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NEEDS_SIGN_IN,
                detail="No Microsoft Graph token.",
                remedy="cos auth graph",
            )
        try:
            me = self._client.me()
        except AuthError as exc:
            return AuthStatus(
                source=SOURCE,
                state=AuthState.EXPIRED,
                detail=str(exc),
                remedy=exc.remedy or "cos auth graph",
            )
        except CosError as exc:
            return AuthStatus(source=SOURCE, state=AuthState.UNKNOWN, detail=str(exc))
        return AuthStatus(
            source=SOURCE,
            state=AuthState.OK,
            account=me.get("mail") or me.get("userPrincipalName"),
        )

    def fetch(self, ctx: FetchContext) -> FetchResult:
        start = ctx.window.start.astimezone().isoformat()
        items: list[Item] = []
        fetched = filtered = 0
        error = ""
        for folder, stamp in (("inbox", "receivedDateTime"), ("sentitems", "sentDateTime")):
            try:
                messages = self._client.paged(
                    f"/me/mailFolders/{folder}/messages",
                    params={
                        "$select": SELECT,
                        "$orderby": f"{stamp} desc",
                        "$filter": f"{stamp} ge {ctx.window.start.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                        "$top": "25",
                    },
                    extra_headers=PREFER_TEXT,
                    max_items=ctx.max_items,
                )
            except CosError:
                if folder == "inbox":
                    raise
                error = "Sent Items unavailable. Replies may be missing."
                break
            fetched += len(messages)
            for message in messages:
                if message.get("isDraft"):
                    continue
                sender = _address(message.get("from"))
                subject = message.get("subject") or "(no subject)"
                if is_noise(sender, subject):
                    filtered += 1
                    continue
                items.append(self._to_item(message, ctx, sender, subject, folder=folder))

        # Both folders share the caller's cap. Preserve the newest evidence
        # even when a busy Inbox would otherwise crowd out every sent reply.
        items.sort(key=lambda item: item.created_at or ctx.window.start, reverse=True)
        return FetchResult(
            source=SOURCE,
            items=items[:ctx.max_items],
            outcome=Outcome.PARTIAL if error else Outcome.OK,
            error=error,
            stats={
                "fetched": fetched,
                "filtered_noise": filtered,
                "window_start": start,
            },
        )

    # -- mapping ----------------------------------------------------------

    def _to_item(
        self, message: dict[str, Any], ctx: FetchContext, sender: str, subject: str,
        *, folder: str = "inbox",
    ) -> Item:
        to_addresses = [_address(r) for r in message.get("toRecipients", [])]
        cc_addresses = [_address(r) for r in message.get("ccRecipients", [])]
        received: datetime | None = None
        if stamp := message.get("sentDateTime" if folder == "sentitems" else "receivedDateTime"):
            received = parse_iso(stamp)

        # Prefer the real body; fall back to the preview if Graph omitted it
        # (drafts and some item types return an empty body).
        raw_body = (message.get("body") or {}).get("content") or ""
        body = clean_text(raw_body) or clean_text(message.get("bodyPreview", ""))
        preview = contribution(body)[:PREVIEW_CHARS]
        me = ctx.me.lower()
        i_authored = bool(me) and sender == me

        is_bulk = len(to_addresses) + len(cc_addresses) > BULK_RECIPIENT_THRESHOLD

        signals = Signals(
            is_recent=True,  # the $filter already bounded this to the window
            i_authored=i_authored,
            i_participated=i_authored or me in to_addresses or me in cc_addresses,
            # A direct To: on something someone else sent, addressed to a small
            # group. Without the bulk test this fired on 87% of a real inbox --
            # true of everything, therefore useful for ranking nothing.
            awaiting_me=not i_authored and me in to_addresses and not is_bulk,
            mentions_me=me in to_addresses or me in cc_addresses,
            from_chain=ctx.distance(sender) is not None,
            chain_distance=ctx.distance(sender),
            is_unread=not message.get("isRead", True),
            has_deadline=mentions_deadline(subject, preview),
        )

        return Item(
            source=SOURCE,
            kind="message",
            external_id=str(message.get("id", "")),
            title=subject,
            url=message.get("webLink", ""),
            body=body[:BODY_CHARS],
            author=sender,
            scope=folder,
            created_at=received,
            updated_at=received,
            thread_key=message.get("conversationId") or None,
            signals=signals,
            raw={
                "to": to_addresses,
                "cc": cc_addresses,
                "from_name": (message.get("from") or {})
                .get("emailAddress", {})
                .get("name", ""),
            },
        )


@register(SOURCE)
def _build() -> OutlookMailConnector:
    return OutlookMailConnector()
