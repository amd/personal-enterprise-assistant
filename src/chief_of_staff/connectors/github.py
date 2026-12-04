# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""GitHub connector: issues and pull requests in watched repositories.

Scope-driven. A repository list is user config (``cos scopes add github repo
owner/name``), because a hardcoded one would make the product about whoever
wrote it. Optionally a ``login`` scope names the user on GitHub, which is what
turns "there is an open PR" into "there is a PR waiting on *you*".

One call per repository covers both kinds: ``/issues`` returns pull requests too,
distinguished by a ``pull_request`` key. Two endpoints would double the request
count against a 60/hour anonymous quota for no extra information.

A repository that fails does not fail the source. A private repo in the list, a
typo, or a deleted repo yields a ``PARTIAL`` result naming what was skipped --
the other repositories still contribute, which is the same principle
``safe_fetch`` applies one level up.

**Review requests are a second call, and a deliberately different shape.**
``Signals.awaiting_me`` was always documented as "assigned, review-requested,
or directly asked" (``connectors/base.py``), but only the "assigned" half was
ever implemented -- asked directly, a chat answered honestly that the store
had nothing, and had to infer from Teams and mail that a review was wanted.
``GET /search/issues?q=review-requested:{login}`` closes that gap. It is not
scoped to watched repos and not bounded by the sync window, on purpose: a
review request is current *state* ("is this still waiting on me"), not recent
*activity* -- it can be days old and still outstanding, and it can live in a
repo nobody added to the watch list. It runs on the Search API's own rate-limit
bucket, separate from the per-repo quota above, so it costs nothing from that
budget. The same PR can arrive from both calls; ``awaiting_me`` must come out
true either way, which is why it is resolved from one set built before any
``Item`` exists, rather than by hoping whichever write lands last in the
database is the one that was right.
"""

from __future__ import annotations

from typing import Any

from ..errors import AuthError, CosError, RateLimited
from ..integrations.github.client import ANON_HOURLY, GitHubClient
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
from .text import clean_text, mentions_deadline

SOURCE = "github"

BODY_CHARS = 8_000
PREVIEW_CHARS = 240

# Per repository. The window filter does the real limiting; this bounds a
# pathological repo that changes hundreds of times a day.
PER_REPO = 50


def _is_pull_request(payload: dict[str, Any]) -> bool:
    return "pull_request" in payload


class GitHubConnector:
    name = SOURCE
    credential = "github"

    def __init__(self, client: GitHubClient | None = None) -> None:
        self._client = client or GitHubClient()

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        """Configured means "has something to watch" -- a repo to read, or a
        login to find review requests for. Either alone is a real setup: a
        login with no watched repos still gets review requests across all of
        GitHub, not just a configured list.

        Deliberately not "has a token": public repositories are readable
        without one, and requiring a PAT to see anything would be a worse
        default than a slower rate limit.
        """
        from ..config import get_settings
        from ..storage.db import get_connection
        from ..storage.scopes_repo import ScopesRepo

        try:
            settings = get_settings()
            scopes = ScopesRepo(get_connection(settings.db_path)).list(SOURCE, enabled_only=True)
            return bool([s for s in scopes if s.kind in ("repo", "login")])
        except CosError:
            return False

    def check_auth(self) -> AuthStatus:
        if not self.is_configured():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NOT_CONFIGURED,
                detail="No repositories configured.",
                remedy="cos scopes add github repo owner/name",
            )
        if not self._client.is_authenticated():
            # Not an error. Anonymous reads work; the user should simply know
            # which quota they are on before a 7am run hits it.
            return AuthStatus(
                source=SOURCE,
                state=AuthState.OK,
                account="anonymous",
                detail=f"No token: {ANON_HOURLY} requests/hour.",
                remedy="cos auth github  (any fine-grained PAT raises this to 5000/hour)",
            )
        try:
            me = self._client.get("/user")
        except RateLimited as exc:
            # A 429 means the request never received an auth verdict at all, so
            # this row asserts nothing about the credential -- it is the one
            # row in the system that is ``OK`` with no account and no check
            # behind it. The remedy is what stops it reading as a confirmed
            # connection: the wizard collapses a screen's form only when every
            # row is ``ok`` *and* carries no remedy, so without this the screen
            # would hide the form over a token nobody managed to verify. See
            # ``docs/connect_wizard_spec.md`` -- "SETTLED requires positive
            # evidence".
            return AuthStatus(
                source=SOURCE,
                state=AuthState.OK,
                detail=str(exc),
                remedy="Rate limited before the token could be checked; try again shortly.",
            )
        except AuthError as exc:
            return AuthStatus(
                source=SOURCE,
                state=AuthState.EXPIRED,
                detail=str(exc),
                remedy=exc.remedy or "cos auth github",
            )
        except CosError as exc:
            return AuthStatus(source=SOURCE, state=AuthState.UNKNOWN, detail=str(exc))
        return AuthStatus(source=SOURCE, state=AuthState.OK, account=me.get("login"))

    def fetch(self, ctx: FetchContext) -> FetchResult:
        repos = ctx.of_kind("repo")
        login = ctx.one_of_kind("login").lower()
        if not repos and not login:
            return FetchResult(
                source=SOURCE,
                outcome=Outcome.SKIPPED,
                error="No repositories or GitHub login configured.",
            )

        since = ctx.window.start.strftime("%Y-%m-%dT%H:%M:%SZ")

        # Built before any Item, so `awaiting_me` comes out right regardless of
        # whether a given PR is produced by the per-repo loop below, the
        # review-request addition after it, or both -- see the module
        # docstring for why relying on write order would have been fragile.
        pending_reviews, review_error = self._review_requested(login)

        items: list[Item] = []
        failures: list[str] = []
        truncated: list[str] = []
        covered: set[tuple[str, int]] = set()

        # Every repository gets an equal share rather than competing for one
        # shared budget in list order. A single busy upstream project would
        # otherwise spend the whole allowance before a quieter repo is even
        # queried -- observed live: ggml-org/llama.cpp returned 50 issues in
        # 24 hours and the user's own repo was silently never fetched, while
        # the stats reported two repositories and no failures.
        share = max(1, ctx.max_items // len(repos)) if repos else PER_REPO

        for repo in repos:
            try:
                payloads = self._client.get(
                    f"/repos/{repo}/issues",
                    params={
                        "since": since,
                        "state": "all",
                        "sort": "updated",
                        "direction": "desc",
                        "per_page": str(min(PER_REPO, share)),
                    },
                )
            except CosError as exc:
                # One bad repo must not cost the others their contribution.
                failures.append(f"{repo}: {exc}")
                continue

            returned = payloads or []
            for payload in returned:
                number = payload.get("number")
                if isinstance(number, int):
                    covered.add((repo, number))
                items.append(
                    self._to_item(payload, repo, login, requested=(repo, number) in pending_reviews)
                )
            # A full page means there was more. Say so: a bounded read that
            # looks complete is how a briefing quietly stops being one.
            if len(returned) >= min(PER_REPO, share):
                truncated.append(repo)

        # Review requests the per-repo loop above did not already see -- an
        # unwatched repo, or outside the sync window. Still real and still
        # outstanding, so they are added rather than dropped for having missed
        # the window a window-bound fetch was never going to apply to them.
        for (repo, number), payload in pending_reviews.items():
            if (repo, number) in covered:
                continue
            items.append(self._to_item(payload, repo, login, requested=True))

        if review_error:
            failures.append(review_error)

        outcome = Outcome.OK
        if failures:
            outcome = Outcome.PARTIAL if items else Outcome.FAILED

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=outcome,
            error="; ".join(failures)[:500],
            stats={
                "repos": len(repos),
                "repos_failed": len(failures) - (1 if review_error else 0),
                "per_repo_limit": min(PER_REPO, share),
                "repos_truncated": truncated,
                "authenticated": self._client.is_authenticated(),
                "window_start": since,
                "review_requests": len(pending_reviews),
            },
        )

    # -- review requests ----------------------------------------------------

    def _review_requested(
        self, login: str
    ) -> tuple[dict[tuple[str, int], dict[str, Any]], str]:
        """Open PRs this login is asked to review, by ``(repo, number)``.

        One global search, not one call per watched repo: the question is
        "what is waiting on me", which is not bounded by which repos happen
        to be on the watch list. Runs on the Search API's own rate-limit
        bucket (10/min anonymous, 30/min authenticated), separate from the
        per-repo quota ``PER_REPO`` manages, so it never competes with it.

        Returns ``({}, "")`` rather than raising when there is no login to
        search for, or when the search itself fails -- a review-request
        failure costs the review signal, never the rest of the source, the
        same tolerance the per-repo loop already has for one bad repo.
        """
        if not login:
            return {}, ""
        try:
            response = self._client.get(
                "/search/issues",
                params={
                    "q": f"review-requested:{login} is:pr is:open",
                    "per_page": str(PER_REPO),
                },
            )
        except CosError as exc:
            return {}, f"review requests: {exc}"

        found: dict[tuple[str, int], dict[str, Any]] = {}
        for payload in (response or {}).get("items") or []:
            number = payload.get("number")
            repo_url = str(payload.get("repository_url") or "")
            repo = repo_url.rsplit("/repos/", 1)[-1] if "/repos/" in repo_url else ""
            if not repo or number is None:
                continue
            found[(repo, int(number))] = payload
        return found, ""

    # -- mapping ----------------------------------------------------------

    def _to_item(
        self, payload: dict[str, Any], repo: str, login: str, *, requested: bool = False
    ) -> Item:
        is_pr = _is_pull_request(payload)
        author = str((payload.get("user") or {}).get("login", "")).lower()
        assignees = [
            str((a or {}).get("login", "")).lower() for a in payload.get("assignees") or []
        ]
        labels = [
            str(label.get("name", "")) if isinstance(label, dict) else str(label)
            for label in payload.get("labels") or []
        ]

        body = clean_text(payload.get("body"))
        preview = body[:PREVIEW_CHARS]
        number = payload.get("number")
        title = str(payload.get("title") or "(no title)")

        i_authored = bool(login) and author == login
        # Assignment and a review request are both an explicit ask, unlike
        # being one of many subscribers -- `i_authored` wins over either, since
        # requesting your own review on your own PR is not something to be
        # asked to do. Without a configured login there is no "me" on GitHub,
        # so this stays false rather than guessing.
        awaiting_me = ((bool(login) and login in assignees) or requested) and not i_authored

        signals = Signals(
            # True even for a review-request-only item outside the sync
            # window: `is_recent` is read nowhere for this source today (only
            # a calendar check uses it), so there is nothing downstream for an
            # imprecise value here to mislead.
            is_recent=True,
            i_authored=i_authored,
            i_participated=i_authored or (bool(login) and login in assignees) or requested,
            awaiting_me=awaiting_me,
            mentions_me=bool(login) and f"@{login}" in body.lower(),
            # GitHub logins are not email addresses, so the org chain -- which is
            # keyed by address -- cannot resolve them. Left false rather than
            # invented; M4 can add a login->address mapping if it proves useful.
            from_chain=False,
            chain_distance=None,
            is_unread=False,
            has_deadline=mentions_deadline(title, preview),
        )

        return Item(
            source=SOURCE,
            kind="pull_request" if is_pr else "issue",
            # Numbers are unique per repo, not globally.
            external_id=f"{repo}#{number}",
            title=title,
            url=str(payload.get("html_url") or ""),
            body=body[:BODY_CHARS],
            author=author,
            scope=repo,
            created_at=parse_iso(payload["created_at"]) if payload.get("created_at") else None,
            updated_at=parse_iso(payload["updated_at"]) if payload.get("updated_at") else None,
            # Issues and PRs are their own threads; comments hang off them.
            thread_key=f"{repo}#{number}",
            signals=signals,
            raw={
                "repo": repo,
                "number": number,
                "state": payload.get("state"),
                "is_pull_request": is_pr,
                "draft": bool(payload.get("draft")),
                "assignees": assignees,
                "labels": labels,
                "comments": payload.get("comments", 0),
                "closed_at": payload.get("closed_at"),
                "review_requested": requested,
            },
        )


@register(SOURCE)
def _build() -> GitHubConnector:
    return GitHubConnector()
