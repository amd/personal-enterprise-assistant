# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cross-source references: the only thing that legitimately merges two items.

A Jira key quoted in an email, a pull request linked from a Teams message, an
issue number in a commit — these are the cases where two sources are genuinely
talking about one thing, and finding them is what turns six separate feeds into
one to-do list.

**Over-matching is the danger, not under-matching.** A false positive fuses two
unrelated items into one cluster, which then produces one task carrying
evidence from both — visibly wrong, and hard to unpick because the cluster key
is downstream of it. A false negative just leaves two tasks where one would do:
untidy, and obvious to the user. So every pattern here is deliberately narrow
and everything ambiguous is dropped.

The Jira pattern is the one that needs the care. ``[A-Z]+-\\d+`` also matches
``UTF-8``, ``COVID-19``, ``ISO-8601``, ``RFC-2119`` and every CVE ever filed.
Three defences, in order of strength:

1. When the set of real project keys is known — from Jira items already
   fetched, or from configured scopes — only those count. This is exact.
2. Otherwise a shape test: a plausible project key and a plausible issue
   number, which rejects ``UTF-8`` (too short) and ``COVID-19`` (denylisted).
3. A denylist of standards and formats that pass the shape test anyway.
"""

from __future__ import annotations

import re

# Canonical prefixes, so a ref found in mail and the same ref found in Jira
# produce the identical string.
JIRA = "jira"
GITHUB = "github"

# Project key then number. Bounded on both sides: a one-letter project key is
# not a thing, and a ten-digit issue number is a phone number.
_JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9_]{1,9})-(\d{1,6})\b")

# owner/repo#123 -- unambiguous, needs no context.
_GITHUB_QUALIFIED = re.compile(r"\b([\w.-]+)/([\w.-]+)#(\d{1,7})\b")

# github.com/owner/repo/issues/123 or /pull/123.
_GITHUB_URL = re.compile(
    r"github\.com/([\w.-]+)/([\w.-]+)/(?:issues|pull)/(\d{1,7})", re.IGNORECASE
)

# A Jira browse URL is proof, not a guess -- no shape test needed.
_JIRA_URL = re.compile(r"/browse/([A-Z][A-Z0-9_]{1,9}-\d{1,6})", re.IGNORECASE)

# A clock time immediately before the match. Found on the first live sync:
# every Outlook meeting invite contains a line like
#     When: Wednesday, September 23, 2026 10:15 AM-11:15 AM (UTC-08:00)
# and "AM-11" satisfies every shape test there is. Left unhandled it fused
# three unrelated emails into one cluster -- and since the pattern appears in
# *every* invite, it would eventually have fused all of them.
_PRECEDING_CLOCK = re.compile(r"\d{1,2}:\d{2}\s*$")

# Passes the shape test and is never a Jira issue. Standards, formats, ciphers
# and the one virus. Kept short on purpose: this list is a backstop for when
# known project keys are unavailable, not the primary defence.
DENYLIST = frozenset(
    {
        "UTF", "ISO", "RFC", "CVE", "ASCII", "SHA", "MD", "AES", "RSA", "EC",
        "COVID", "H", "N", "IPV", "IPV4", "IPV6", "HTTP", "HTTPS", "TLS", "SSL",
        "USB", "PCI", "PCIE", "DDR", "GDDR", "HBM", "LPDDR", "NVME", "SATA",
        "AVX", "SSE", "NEON", "SVE", "AMX", "SME", "FP", "BF", "INT", "UINT",
        "GPT", "LLAMA", "QWEN", "MI", "RX", "RTX", "GTX", "EPYC", "XEON",
        "WINDOWS", "MACOS", "IOS", "ANDROID", "PYTHON", "CUDA", "ROCM", "HIP",
        "Q", "K", "M", "B", "GB", "MB", "KB", "TB",
        # Time markers. "10:15 AM-11:15 AM" appears in every Outlook meeting
        # invite ever sent, and "AM-11" passes every shape test.
        "AM", "PM",
    }
)


def _is_plausible_jira(project: str, number: str) -> bool:
    """Shape test, used only when the real project keys are unknown."""
    if project.upper() in DENYLIST:
        return False
    # A single letter is never a project key in practice, and "K-9" style
    # matches are overwhelmingly not issues.
    if len(project) < 2:
        return False
    # Leading zeros mean a version or a part number, not an issue.
    return not (len(number) > 1 and number.startswith("0"))


def jira_refs(text: str, known_projects: frozenset[str] | None = None) -> set[str]:
    """Jira issue keys in ``text``, canonicalised.

    ``known_projects`` is exact when supplied: only keys in real projects
    count, which removes the guesswork entirely. Supply it whenever the
    projects are known -- it is strictly better than the shape test.
    """
    found: set[str] = set()

    # URLs first: a /browse/ link is proof regardless of the key's shape.
    for match in _JIRA_URL.finditer(text or ""):
        found.add(f"{JIRA}:{match.group(1).upper()}")

    for match in _JIRA_KEY.finditer(text or ""):
        project, number = match.group(1), match.group(2)
        # A clock time before the match means this is a time range, whatever
        # the project key looks like -- including a tenant that really does
        # have a project called AM.
        if _PRECEDING_CLOCK.search((text or "")[max(0, match.start() - 12) : match.start()]):
            continue
        if known_projects is not None:
            if project.upper() in known_projects:
                found.add(f"{JIRA}:{project.upper()}-{number}")
            continue
        if _is_plausible_jira(project, number):
            found.add(f"{JIRA}:{project.upper()}-{number}")
    return found


def github_refs(text: str) -> set[str]:
    """GitHub issue and pull-request references.

    Only fully qualified forms. A bare ``#123`` is meaningless without knowing
    which repository is being discussed, and guessing from context is exactly
    the over-match this module exists to avoid.
    """
    found: set[str] = set()
    for pattern in (_GITHUB_QUALIFIED, _GITHUB_URL):
        for match in pattern.finditer(text or ""):
            owner, repo, number = match.group(1), match.group(2), match.group(3)
            found.add(f"{GITHUB}:{owner.lower()}/{repo.lower()}#{number}")
    return found


def extract(text: str, known_projects: frozenset[str] | None = None) -> set[str]:
    """Every cross-source reference in a blob of text."""
    return jira_refs(text, known_projects) | github_refs(text)
