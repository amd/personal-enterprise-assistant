# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Text normalization shared by every connector.

Extracted from ``outlook_mail`` when the second source needed it. Mail, calendar
agendas, Jira descriptions and GitHub bodies all arrive as HTML or markdown with
the same three problems -- tags, entities, and invisible characters -- and all
of them feed the same extraction prompt. One implementation means one place to
fix, and one place the behaviour is tested.
"""

from __future__ import annotations

import html
import re

# Zero-width and directional marks. Not whitespace as far as str.split() is
# concerned, so they survive naive normalization -- then cost tokens, break
# substring matching, and corrupt terminal output. Real mail is full of them.
INVISIBLE_RE = re.compile(
    "[\u200b\u200c\u200d\u200e\u200f\u202a-\u202e\u2060\ufeff]"
)

# U+2028/U+2029 really are line and paragraph breaks, so they become newlines
# rather than being deleted.
UNICODE_BREAKS_RE = re.compile("[\u2028\u2029]")

DEADLINE_RE = re.compile(
    r"\b(by (end of |eod|eow|cob )?\w+day|due (by |on )?\w+|deadline|"
    r"before (the )?\w+day|by \d{1,2}(:\d{2})?\s*(am|pm)|asap|"
    r"end of (day|week|month)|today|tomorrow)\b",
    re.IGNORECASE,
)


def clean_text(text: str | None) -> str:
    """Tags out, entities decoded, invisible characters removed.

    Paragraph structure is preserved: blank lines survive as ``\\n\\n`` because
    extraction reads lists and quoted replies, which collapse into noise if the
    whole body is flattened to one line.
    """
    text = re.sub(r"<(br|/p|/div|/li|/tr)[^>]*>", "\n", text or "", flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = INVISIBLE_RE.sub("", text)
    text = UNICODE_BREAKS_RE.sub("\n", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def mentions_deadline(*parts: str) -> bool:
    """Whether any of the given text fragments names a due date or urgency."""
    return bool(DEADLINE_RE.search(" ".join(p for p in parts if p)))


def contribution(body: str) -> str:
    """Quoted Outlook history does not belong to the current sender."""
    quoted = r"(?im)^(?:From: |On .+ wrote:|[- ]*Original Message[- ]*|>)"
    return re.split(quoted, body, maxsplit=1)[0].strip()
