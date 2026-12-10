# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""OneNote pages, through Microsoft Graph.

A sibling of `outlook_mail` and `shared`, not a mode of `files`: the unit of
change is a Graph page, there is nothing on disk to walk, and a page carries
its own `lastModifiedDateTime` -- so "has this changed?" needs no fingerprint
at all, just a string compare.

**This source holds write permission and must only ever read.** The issued
token carries `Notes.ReadWrite.All`, inherited from the app registration the
same way `Mail.ReadWrite` and `Calendars.ReadWrite` are, so `auth.SCOPES` does
not change and constraint #1 is not at risk. But nothing in the API stops a
careless call from editing somebody's notes, and these are shared team
notebooks. Every request here is a GET, and that is a rule rather than an
accident of what was needed.

Three things were measured on the real account (`.dev-docs/survey_onenote.py`)
and each one changes the shape of the code:

**`/me/onenote/notebooks` is not the whole story, and fails silently.** It
returned **1** notebook. `getRecentNotebooks(includePersonalNotebooks=true)`
returned **7**, across three SharePoint sites -- including the 147-page team
notebook that prompted the stage. A connector built on `/me` alone would ship,
succeed, report no error, and index almost nothing.

**The site-wide page listing cannot be relied on.** Of the three sites, two
refused it:

    /sites/{first_site}/onenote/pages  -> 422  20258  "Sync of this section is
                                                   not supported"
    /sites/{other_site}/onenote/pages -> 400  20266  "The number of maximum
                                                   sections is exceeded ...
                                                   we recommend getting pages
                                                   for one section at a time"

Graph names the remedy in its own error. Walking notebook -> section -> page
instead, **every one of the 76 sections succeeded** and returned 759 pages
where the site-wide call returned 35. So the slower route is the only correct
one, and the fast one is not worth trying first: its failure is per-site and
total, not partial.

**A section can genuinely be unsyncable** -- that is what 20258 says -- so one
failing section must cost its own pages and nothing else. The same rule the
other connectors follow for one bad document.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections import Counter
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlparse

from ..errors import CosError
from ..events import emit
from ..integrations.graph.client import GraphClient
from ..time_utils import parse_iso
from .base import (
    AuthState,
    AuthStatus,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
)
from .registry import register

SOURCE = "onenote"

#: Notebooks per site, sections per notebook, pages per section. Generous
#: against the measured account (6 notebooks, 26 sections, 211 pages were the
#: largest seen) so nothing is silently truncated, while still bounding a
#: pathological one.
MAX_NOTEBOOKS = 100
MAX_SECTIONS = 200
MAX_PAGES_PER_SECTION = 500

#: How many page bodies to fetch in one pass, and the number here is measured
#: rather than chosen for roundness.
#:
#: A single page's content takes **0.4-0.6s**. Three hundred of them took
#: **1,922s** -- about 6s each, so roughly nine tenths of that run was
#: `GraphClient`'s throttle backoff rather than transfer. Graph throttles the
#: OneNote content API hard under sustained reads.
#:
#: 32 minutes matters because the sync runs every 30. A connector that
#: outlasts the interval means the next sync is refused by single-flight, so
#: this one source would quietly stop every other source from running. Sixty
#: keeps a pass to roughly a minute even when throttled.
#:
#: The cost is that a 764-page backlog takes around a dozen syncs to drain
#: rather than three. That is the right trade now that Stage 6b reports
#: progress: a slow fill the user can see beats a fast one that blocks mail
#: and calendar behind it.
MAX_FETCHED_PER_RUN = 60

#: Same cap as mail. A 17,000-character page was typical here; this bounds the
#: pathological one without truncating anything real.
BODY_CHARS = 32_000


class _Text(HTMLParser):
    """HTML to readable text, keeping the line structure OneNote notes rely on.

    A regex would be shorter and would run the two failure modes this avoids:
    `<p>a</p><p>b</p>` collapsing to `ab`, and anything inside `<style>` being
    read as prose. Notes are mostly lists and short paragraphs, so losing the
    breaks between them turns a page of bullets into one long sentence and
    costs the chunker every boundary it has.

    `img` is kept as a marker rather than dropped. A page whose content is a
    pasted screenshot would otherwise extract to nothing and look identical to
    a page that is genuinely empty -- and the `has_words` gate would drop it
    from the vector index with no record of why.
    """

    #: Produce a line break, because they separate thoughts in a note.
    BREAKING = frozenset({"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"})
    #: Never prose, whatever is between the tags.
    SILENT = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._muted = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SILENT:
            self._muted += 1
        elif tag == "br":
            # Void: no end tag fires for `<br>`, so it has to break here.
            self._parts.append("\n")
        elif tag == "img":
            self._parts.append("\n[image]\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SILENT and self._muted:
            self._muted -= 1
        elif tag in self.BREAKING:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._muted:
            self._parts.append(data)

    def text(self) -> str:
        """One newline between blocks, never several.

        Breaking on the *end* tag alone already avoids doubling every
        paragraph, but it cannot handle nesting: OneNote wraps almost every
        line in an absolutely-positioned `div`, so `</p></div>` closes two
        breaking tags over one line of text. Left alone that is a blank line
        after every line on the page.

        So runs collapse to a single newline, which loses the distinction
        between a paragraph break and a line break. That is the right trade
        here: notes are short lines and bullets, nothing downstream reads a
        blank line as meaning anything, and the alternative is a document that
        is half empty lines by character count.
        """
        text = "".join(self._parts)
        # U+FFFC, OBJECT REPLACEMENT CHARACTER. OneNote leaves one in the text
        # wherever an embedded object sat, so a page with a pasted screenshot
        # arrives with a run of them that no font renders and no reader wants
        # quoted back at them. Seen on a real page as a line of 100+.
        text = text.replace("￼", " ")
        # Horizontal runs only -- `[^\S\n]` is "whitespace that is not a
        # newline", so the line structure above survives. A hundred object
        # characters would otherwise become a hundred spaces, and OneNote's
        # positioned spans leave runs of their own regardless.
        text = re.sub(r"[^\S\n]{2,}", " ", text)
        lines = [line.strip() for line in text.splitlines()]
        return re.sub(r"\n+", "\n", "\n".join(lines)).strip()


def to_text(html: str) -> str:
    """Readable text from a OneNote page's HTML.

    `unescape` runs after parsing as well as during it. `convert_charrefs`
    handles entities in text nodes, but a page that has been round-tripped
    through another editor can carry a *double*-escaped one (`&amp;#39;`),
    which decodes to the entity rather than to the character.
    """
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        # A malformed page is one page. `HTMLParser` is lenient, but it is
        # parsing somebody else's markup and this must not cost the pass.
        return unescape(re.sub(r"<[^>]+>", " ", html)).strip()
    return unescape(parser.text())


def site_of(web_url: str) -> tuple[str, str]:
    """``(host, "/sites/Name")`` from a `oneNoteWebUrl`, or ``("", "")``.

    `getRecentNotebooks` is the only call that sees shared notebooks, and it
    returns **no id that `/me/onenote` or `/sites` will accept** -- only this
    URL. So the site has to be read back out of it and resolved separately.
    An empty tuple means a personal notebook, which needs no site at all.
    """
    parsed = urlparse(unquote(web_url or ""))
    match = re.match(r"(/sites/[^/]+)", parsed.path or "")
    if not match or not parsed.netloc:
        return "", ""
    return parsed.netloc, match.group(1)


def _stored_stamps() -> dict[str, str]:
    """``external_id -> lastModifiedDateTime`` for pages already indexed.

    Reads the items table directly, for the reason `files._stored_fingerprints`
    records: `source_state.cursor_json` is the slot the schema intended and
    nothing in the codebase reads or writes it.

    Simpler than the document sources: a page carries a server-side modified
    stamp, so there is no size or hash to combine -- the stamp *is* the
    fingerprint.
    """
    from ..config import get_settings
    from ..storage.db import get_connection

    try:
        conn = get_connection(get_settings().db_path)
        rows = conn.execute(
            "SELECT external_id, json_extract(raw_json, '$.modified') AS modified "
            "FROM items WHERE source = ?",
            (SOURCE,),
        ).fetchall()
    except (CosError, sqlite3.Error):
        return {}
    return {str(r["external_id"]): str(r["modified"] or "") for r in rows}


class OneNoteConnector:
    """Pages from every notebook this account can reach."""

    name = SOURCE
    credential = "graph"

    def __init__(self, client: GraphClient | None = None) -> None:
        self._client = client

    def _graph(self) -> GraphClient:
        if self._client is None:
            self._client = GraphClient()
        return self._client

    # -- contract ---------------------------------------------------------

    def is_configured(self) -> bool:
        """Being signed in is the whole configuration.

        No scopes. Which notebooks to read is discovered rather than chosen,
        and the discovery is already bounded by what the account has opened --
        `getRecentNotebooks` is the user's own working set, not the tenant's.
        """
        return bool(self._graph().auth.is_authenticated())

    def check_auth(self) -> AuthStatus:
        if not self.is_configured():
            return AuthStatus(
                source=SOURCE,
                state=AuthState.NEEDS_SIGN_IN,
                detail="No Microsoft Graph token.",
                remedy="cos auth graph",
            )
        return AuthStatus(source=SOURCE, state=AuthState.OK, account="Microsoft 365")

    # -- discovery --------------------------------------------------------

    def _sites(self, failures: Counter[str] | None = None) -> list[str]:
        """Resolved site ids holding notebooks this account has opened.

        Driven by `getRecentNotebooks` rather than by `/sites?search=`: the
        question is "which notebooks does this person use", and the tenant's
        full site list is neither an answer to it nor a bounded quantity.
        """
        graph = self._graph()
        recent = graph.get(
            "/me/onenote/notebooks/getRecentNotebooks(includePersonalNotebooks=true)"
        ).get("value", [])

        wanted: dict[tuple[str, str], None] = {}
        for notebook in recent:
            href = (
                ((notebook.get("links") or {}).get("oneNoteWebUrl") or {}).get("href")
                or ""
            )
            host, path = site_of(str(href))
            if host:
                wanted[(host, path)] = None

        resolved = []
        for host, path in wanted:
            try:
                resolved.append(str(graph.get(f"/sites/{host}:{path}")["id"]))
            except Exception as exc:
                # One unreachable site costs its own notebooks. A site the
                # account has lost access to since last opening a notebook
                # there is an ordinary state, not a failure of the source --
                # but it is reported, because "half the notebooks vanished"
                # is otherwise indistinguishable from "there were none".
                if failures is not None:
                    failures["skipped_sites"] += 1
                emit("onenote.site.skipped", site=f"{host}{path}", error=str(exc)[:200])
        return resolved

    def _sections(
        self, root: str, failures: Counter[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Every section under a `/me/onenote` or `/sites/{id}/onenote` root.

        Via notebooks rather than `{root}/sections` directly, so a section can
        be reported with the notebook it belongs to -- which is what makes a
        citation readable ("Team Notebook / Meeting Notes").
        """
        graph = self._graph()
        out: list[dict[str, Any]] = []
        try:
            notebooks = graph.paged(f"{root}/notebooks", max_items=MAX_NOTEBOOKS)
        except Exception as exc:
            if failures is not None:
                failures["skipped_notebook_sites"] += 1
            emit("onenote.notebooks.failed", root=root, error=str(exc)[:200])
            return out
        for notebook in notebooks:
            try:
                sections = graph.paged(
                    f"{root}/notebooks/{notebook['id']}/sections",
                    max_items=MAX_SECTIONS,
                )
            except Exception as exc:
                if failures is not None:
                    failures["skipped_notebooks"] += 1
                emit(
                    "onenote.sections.failed",
                    notebook=str(notebook.get("displayName") or "")[:80],
                    error=str(exc)[:200],
                )
                continue
            for section in sections:
                out.append(
                    {
                        "root": root,
                        "id": str(section.get("id") or ""),
                        "section": str(section.get("displayName") or ""),
                        "notebook": str(notebook.get("displayName") or ""),
                    }
                )
        return out

    def _pages(
        self, section: dict[str, Any], failures: Counter[str] | None = None,
    ) -> list[dict[str, Any]]:
        """One section's pages.

        **Per section, never per site.** The site-wide call is faster and
        returned 422 or 400 on two of the three real sites -- and Graph's own
        400 recommends this route by name. Measured: 76 sections, 76
        successes, 759 pages against the site-wide call's 35.
        """
        try:
            return self._graph().paged(
                f"{section['root']}/sections/{section['id']}/pages",
                max_items=MAX_PAGES_PER_SECTION,
            )
        except Exception as exc:
            if failures is not None:
                failures["skipped_sections"] += 1
            # 20258 "Sync of this section is not supported" is a real state
            # for a real section, so this is expected rather than exceptional
            # -- but it is still a section's worth of pages nobody will find,
            # so it is reported rather than swallowed.
            emit(
                "onenote.section.skipped",
                section=f"{section.get('notebook')}/{section.get('section')}"[:120],
                error=str(exc)[:200],
            )
            return []

    # -- fetch ------------------------------------------------------------

    def fetch(self, ctx: FetchContext) -> FetchResult:
        started = time.monotonic()
        failures: Counter[str] = Counter()
        try:
            roots = ["/me/onenote", *(f"/sites/{s}/onenote" for s in self._sites(failures))]
        except Exception as exc:
            # `fetch` must not raise (connector contract).
            return FetchResult(
                source=SOURCE,
                outcome=Outcome.FAILED,
                error=f"OneNote discovery failed: {exc}"[:200],
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        sections: list[dict[str, Any]] = []
        for root in roots:
            sections.extend(self._sections(root, failures))

        known = _stored_stamps()
        listed: list[tuple[dict[str, Any], dict[str, Any]]] = []
        unchanged = 0
        # Page ids already taken. Two roots can reach the same notebook -- a
        # personal notebook that also lives on a site, or two sites sharing
        # one -- and the same page fetched twice is two HTTP calls and two
        # rows racing for one `item_key`.
        seen: set[str] = set()
        for section in sections:
            for page in self._pages(section, failures):
                page_id = str(page.get("id") or "")
                if not page_id or page_id in seen:
                    continue
                seen.add(page_id)
                stamp = str(page.get("lastModifiedDateTime") or "")
                if known.get(page_id) == stamp and stamp:
                    unchanged += 1
                    continue
                listed.append((section, page))

        # Newest first, so a run that hits the cap takes the pages most likely
        # to be asked about and leaves the archive for the next sync.
        listed.sort(key=lambda pair: str(pair[1].get("lastModifiedDateTime") or ""), reverse=True)

        items: list[Item] = []
        failed = capped = 0
        expected = min(len(listed), MAX_FETCHED_PER_RUN)
        if expected:
            ctx.progress(0, expected)

        for section, page in listed:
            if len(items) >= MAX_FETCHED_PER_RUN:
                capped += 1
                continue
            try:
                html = self._content(section["root"], str(page["id"]))
            except Exception as exc:
                # No stamp is stored, so the next sync tries this page again
                # rather than treating a transport failure as current.
                failed += 1
                emit("onenote.page.failed", error=str(exc)[:200])
                continue
            items.append(_to_item(section, page, to_text(html)))
            ctx.progress(len(items), expected)

        gaps = []
        for count, singular, plural in (
            (failed, "page failed", "pages failed"),
            (failures["skipped_sites"], "shared site skipped", "shared sites skipped"),
            (failures["skipped_notebook_sites"], "notebook site skipped", "notebook sites skipped"),
            (failures["skipped_notebooks"], "notebook skipped", "notebooks skipped"),
            (failures["skipped_sections"], "section skipped", "sections skipped"),
        ):
            if count:
                gaps.append(f"{count} {singular if count == 1 else plural}")

        return FetchResult(
            source=SOURCE,
            items=items,
            outcome=Outcome.PARTIAL if gaps else Outcome.OK,
            error=(
                f"Incomplete OneNote sync: {'; '.join(gaps)}. Retrying next sync."
                if gaps else ""
            ),
            duration_ms=int((time.monotonic() - started) * 1000),
            stats={
                "sections": len(sections),
                "pages": len(listed) + unchanged,
                "changed": len(items),
                "unchanged": unchanged,
                "failed": failed,
                "over_cap": capped,
                **failures,
            },
        )

    def _content(self, root: str, page_id: str) -> str:
        """A page's HTML.

        `GraphClient.request` wraps a non-JSON body as ``{"raw": ...}``, which
        is exactly what this endpoint returns -- so the unwrapping is the
        normal path here, not a fallback.
        """
        body = self._graph().get(f"{root}/pages/{page_id}/content")
        if isinstance(body, dict):
            return str(body.get("raw") or "")
        return str(body)


def _to_item(section: dict[str, Any], page: dict[str, Any], text: str) -> Item:
    title = str(page.get("title") or "").strip() or "Untitled page"
    href = ((page.get("links") or {}).get("oneNoteWebUrl") or {}).get("href") or ""
    created = _stamp(str(page.get("createdDateTime") or ""))
    modified = _stamp(str(page.get("lastModifiedDateTime") or ""))
    notebook = section.get("notebook") or ""
    name = section.get("section") or ""
    return Item(
        source=SOURCE,
        kind="note",
        # Graph's page id. Stable across a rename and across the page being
        # moved between sections, neither of which a title or a path survives.
        external_id=str(page.get("id") or ""),
        title=title,
        # https, so a citation opens through the desktop window's existing
        # `opener:default` grant -- none of the `file://` machinery local
        # documents needed.
        url=str(href),
        body=text[:BODY_CHARS],
        # No author: Graph reports who last edited a page only on request, and
        # a note is usually the user's own. Signals stay at their defaults,
        # which is what keeps notes out of the task pipeline -- the same
        # choice `files` makes.
        created_at=created,
        updated_at=modified or created,
        raw={
            "modified": str(page.get("lastModifiedDateTime") or ""),
            "notebook": notebook,
            "section": name,
            # Where the page sits, ready to render: "Team Notebook /
            # Meeting Notes". Finer than the slide-level citation a deck gets.
            "location": " / ".join(part for part in (notebook, name) if part),
        },
    )


def _stamp(value: str) -> Any:
    try:
        return parse_iso(value) if value else None
    except ValueError:
        return None


@register(SOURCE)
def _build() -> OneNoteConnector:
    return OneNoteConnector()
