# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""OneNote pages, and the two Graph behaviours that shape the connector.

Both were measured on the real account (`.dev-docs/survey_onenote.py`) and
both are the kind of thing that ships broken because it *succeeds*:

* `/me/onenote/notebooks` returned **1** notebook where `getRecentNotebooks`
  returned **7**. No error, no hint -- a connector built on `/me` alone would
  index almost nothing and report success.
* The site-wide page listing failed on two of three sites (422 "Sync of this
  section is not supported", 400 "The number of maximum sections is
  exceeded"). Walking notebook -> section -> page instead, all 76 sections
  succeeded and returned **759 pages against the site-wide call's 35**.

So most of what is asserted here is routing: which endpoint is asked, and what
happens when one of them refuses.
"""

from __future__ import annotations

import pytest

from chief_of_staff.connectors.base import FetchContext, Outcome
from chief_of_staff.connectors.onenote import OneNoteConnector, site_of, to_text
from chief_of_staff.time_utils import Window, utc_now

SITE = "contoso.sharepoint.com,cb007fb9,aaaa"


def context(**over):
    now = utc_now()
    return FetchContext(
        window=Window(start=now, end=now, lookback_hours=24, reason="manual"),
        me="me@example.com",
        **over,
    )


def notebook(name, *, site="contoso.sharepoint.com/sites/TeamSite"):
    href = f"https://{site}/SiteAssets/{name.replace(' ', '%20')}" if site else ""
    return {
        "id": f"nb-{name}",
        "displayName": name,
        "links": {"oneNoteWebUrl": {"href": href}},
    }


def page(pid, title="A note", modified="2026-10-20T10:00:00Z"):
    return {
        "id": pid,
        "title": title,
        "createdDateTime": "2026-03-28T22:06:03Z",
        "lastModifiedDateTime": modified,
        "links": {"oneNoteWebUrl": {"href": f"https://contoso.sharepoint.com/p/{pid}"}},
    }


class FakeGraph:
    """Records every path asked for, so a test can assert on what was *not*."""

    def __init__(self, *, recent=(), tree=None, refuse=(), content="<p>hello</p>"):
        self.recent = list(recent)
        self.tree = tree or {}
        self.refuse = set(refuse)
        self.content = content
        self.asked: list[str] = []

    def _check(self, path):
        self.asked.append(path)
        for bad in self.refuse:
            if bad in path:
                raise RuntimeError(f"graph HTTP 400: refused {bad}")

    def get(self, path, **kwargs):
        self._check(path)
        if "getRecentNotebooks" in path:
            return {"value": self.recent}
        if path.startswith("/sites/") and ":" in path:
            return {"id": SITE}
        if path.endswith("/content"):
            return {"raw": self.content}
        return {"value": self._listing(path)}

    def paged(self, path, **kwargs):
        self._check(path)
        return self._listing(path)

    def _listing(self, path):
        for key, rows in self.tree.items():
            if path.endswith(key):
                return rows
        return []

    @property
    def auth(self):
        return type("A", (), {"is_authenticated": staticmethod(lambda: True)})()


def connector(graph):
    return OneNoteConnector(client=graph), graph


class TestItFindsSharedNotebooksAtAll:
    def test_it_asks_the_only_call_that_sees_them(self):
        """`/me/onenote/notebooks` is personal-only and says so nowhere. The
        notebook that prompted this stage -- 147 pages -- is invisible to it."""
        conn, graph = connector(FakeGraph(recent=[notebook("Team Notes Notebook")]))
        conn._sites()
        assert any("getRecentNotebooks" in p for p in graph.asked)

    def test_it_reads_the_site_back_out_of_the_web_url(self):
        """`getRecentNotebooks` returns no id `/me/onenote` or `/sites` will
        accept -- only a `oneNoteWebUrl`. The site path has to be parsed from
        it and resolved separately, or a shared notebook cannot be reached."""
        host, path = site_of(
            "https://contoso.sharepoint.com/sites/TeamSite/SiteAssets/Team%20Notes.one"
        )
        assert (host, path) == ("contoso.sharepoint.com", "/sites/TeamSite")

    def test_a_personal_notebook_has_no_site(self):
        assert site_of("https://onedrive.live.com/view.aspx?resid=1") == ("", "")
        assert site_of("") == ("", "")

    def test_one_unreachable_site_does_not_cost_the_others(self):
        conn, _graph = connector(
            FakeGraph(
                recent=[
                    notebook("Gone", site="contoso.sharepoint.com/sites/DEAD"),
                    notebook("Fine", site="contoso.sharepoint.com/sites/LIVE"),
                ],
                refuse={"/sites/contoso.sharepoint.com:/sites/DEAD"},
            )
        )
        assert conn._sites() == [SITE]


class TestItListsPagesPerSectionNotPerSite:
    """The measured reason: the site-wide call refused two of three real sites,
    and Graph's own 400 recommends this route by name."""

    @pytest.fixture
    def tree(self):
        return {
            "/notebooks": [notebook("Team Notes Notebook")],
            "/sections": [{"id": "sec-1", "displayName": "Meeting Notes"}],
            "/sections/sec-1/pages": [page("p1"), page("p2")],
        }

    def test_it_never_asks_for_the_site_wide_listing(self, tree):
        conn, graph = connector(FakeGraph(recent=[notebook("Team Notes")], tree=tree))
        conn.fetch(context())
        assert not any(p.endswith("/onenote/pages") for p in graph.asked)
        assert any("/sections/sec-1/pages" in p for p in graph.asked)

    def test_it_carries_the_notebook_and_section_for_the_citation(self, tree):
        conn, _ = connector(FakeGraph(recent=[notebook("Team Notes")], tree=tree))
        [item, _] = conn.fetch(context()).items
        assert item.raw["location"] == "Team Notes Notebook / Meeting Notes"

    def test_an_unsyncable_section_costs_only_its_own_pages(self, tree):
        """422 code 20258, "Sync of this section is not supported" -- a real
        state for a real section on this account."""
        tree = {
            **tree,
            "/sections": [
                {"id": "sec-1", "displayName": "Meeting Notes"},
                {"id": "broken", "displayName": "Archive"},
            ],
        }
        conn, _ = connector(
            FakeGraph(recent=[notebook("Team Notes")], tree=tree, refuse={"sections/broken/pages"})
        )
        result = conn.fetch(context())
        assert [i.external_id for i in result.items] == ["p1", "p2"]
        assert result.outcome is Outcome.PARTIAL
        assert result.stats["skipped_sections"] == 2
        assert "2 sections skipped" in result.error


class TestUnchangedPagesCostNothing:
    @pytest.fixture
    def tree(self):
        return {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("p1", modified="2026-10-20T10:00:00Z")],
        }

    def test_the_stamp_is_the_whole_fingerprint(self, tree, monkeypatch):
        """Simpler than the document sources: a page carries a server-side
        modified time, so there is no size or hash to combine with it -- and
        no download at all is needed to decide."""
        conn, graph = connector(FakeGraph(recent=[notebook("N")], tree=tree))
        monkeypatch.setattr(
            "chief_of_staff.connectors.onenote._stored_stamps",
            lambda: {"p1": "2026-10-20T10:00:00Z"},
        )
        result = conn.fetch(context())
        assert result.items == []
        assert result.stats["unchanged"] == 1
        assert not any(p.endswith("/content") for p in graph.asked)

    def test_an_edited_page_is_fetched_again(self, tree, monkeypatch):
        conn, _ = connector(FakeGraph(recent=[notebook("N")], tree=tree))
        monkeypatch.setattr(
            "chief_of_staff.connectors.onenote._stored_stamps",
            lambda: {"p1": "2026-01-01T00:00:00Z"},
        )
        assert len(conn.fetch(context()).items) == 1


class TestOneBadPageDoesNotCostThePass:
    def test_a_failed_body_stores_no_stamp_so_it_is_retried(self, monkeypatch):
        tree = {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("bad"), page("good")],
        }
        conn, _ = connector(
            FakeGraph(recent=[notebook("N")], tree=tree, refuse={"pages/bad/content"})
        )
        result = conn.fetch(context())
        assert [i.external_id for i in result.items] == ["good"]
        assert result.stats["failed"] == 1
        assert result.outcome is Outcome.PARTIAL
        assert "1 page failed" in result.error

    @pytest.mark.parametrize(
        "refused, stat",
        [
            ("/sites/contoso.sharepoint.com:/sites/TeamSite", "skipped_sites"),
            (f"/sites/{SITE}/onenote/notebooks", "skipped_notebook_sites"),
            ("/notebooks/nb-N/sections", "skipped_notebooks"),
        ],
    )
    def test_discovery_failures_are_partial_and_reset_next_run(self, refused, stat):
        tree = {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("good")],
        }
        conn, graph = connector(
            FakeGraph(recent=[notebook("N")], tree=tree, refuse={refused})
        )
        result = conn.fetch(context())
        assert result.outcome is Outcome.PARTIAL
        assert result.stats[stat] >= 1
        assert result.error
        graph.refuse.clear()
        recovered = conn.fetch(context())
        assert recovered.outcome is Outcome.OK
        assert recovered.error == ""
        assert [i.external_id for i in recovered.items] == ["good"]

    def test_clean_empty_notebooks_are_successful(self):
        conn, _ = connector(FakeGraph())
        result = conn.fetch(context())
        assert result.outcome is Outcome.OK
        assert result.error == ""

    def test_partial_fetch_is_visible_in_the_sync_log(self):
        from chief_of_staff.briefing.collect import _log_source_done, _source_detail
        from chief_of_staff.progress_feed import attached
        from chief_of_staff.storage import stage_log

        tree = {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("bad"), page("good")],
        }
        conn, _ = connector(FakeGraph(tree=tree, refuse={"pages/bad/content"}))
        stage_log.start_progress("onenote-partial")
        try:
            with attached():
                result = conn.fetch(context())
                _log_source_done(result)
            snap = stage_log.latest_progress()
            assert snap is not None
            assert any("skipped a page" in line["text"] for line in snap["log"])
            assert any(
                "1 page, partial, some notes couldn't be refreshed" in line["text"]
                and line["level"] == "warn"
                for line in snap["log"]
            )
            assert _source_detail(result)["outcome"] == "partial"
            assert "HTTP" not in str(snap)
            assert [item.external_id for item in result.items] == ["good"]
        finally:
            stage_log.clear_progress()

    def test_graph_being_down_fails_the_source_not_the_sync(self):
        """`Connector.fetch` must not raise."""
        conn, graph = connector(FakeGraph())
        graph.get = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("503"))
        result = conn.fetch(context())
        assert result.outcome is Outcome.FAILED
        assert "503" in result.error


class TestTurningAPageIntoText:
    def test_paragraphs_do_not_run_together(self):
        """A note is mostly short lines. Collapsing them turns a page of
        bullets into one sentence and costs the chunker every boundary."""
        assert to_text("<p>first</p><p>second</p>") == "first\nsecond"

    def test_list_items_keep_their_breaks(self):
        assert to_text("<ul><li>one</li><li>two</li></ul>") == "one\ntwo"

    def test_entities_are_decoded(self):
        # The curly quote by code point, not as a literal: in a diff it is
        # indistinguishable from the ASCII apostrophe two words earlier, and
        # the whole point of the assertion is that they are different
        # characters arriving from different entities.
        curly = chr(0x2019)
        assert to_text("<p>Tom&#39;s &amp; Jerry&#8217;s</p>") == f"Tom's & Jerry{curly}s"

    def test_style_blocks_are_not_prose(self):
        assert "color" not in to_text("<style>p{color:red}</style><p>real</p>")

    def test_a_pasted_screenshot_leaves_a_mark(self):
        """A page whose content is one image would otherwise extract to
        nothing and be indistinguishable from an empty page -- and the
        `has_words` gate would drop it with no record of why."""
        assert "[image]" in to_text('<p><img src="x.png" /></p>')

    def test_object_replacement_characters_are_not_quoted_back(self):
        """OneNote leaves U+FFFC wherever an embedded object sat. One real
        page carried a run of over a hundred, which no font renders and
        nothing downstream should put in front of a reader."""
        assert to_text("<p>Bug Report￼￼￼ here</p>") == "Bug Report here"

    def test_malformed_markup_still_yields_its_words(self):
        """Somebody else's markup, and one page must not cost the pass."""
        assert "hello" in to_text("<p>hello<<<")

    def test_absolute_positioned_notes_do_not_gain_blank_lines(self):
        """OneNote wraps nearly every line in a positioned div; left alone
        that is one blank line per line of text."""
        html = '<div style="position:absolute"><p>a</p></div><div><p>b</p></div>'
        assert to_text(html) == "a\nb"


class TestTheItemItProduces:
    @pytest.fixture
    def item(self):
        tree = {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("p1", title="  2026-01-20  ")],
        }
        conn, _ = connector(FakeGraph(recent=[notebook("N")], tree=tree))
        return conn.fetch(context()).items[0]

    def test_it_cites_an_https_url(self, item):
        """So it opens through the desktop window's existing grant, with none
        of the `file://` machinery a local document needs."""
        assert item.url.startswith("https://")

    def test_its_identity_is_the_graph_page_id(self, item):
        """Stable across a rename and across a move between sections, neither
        of which a title or a path survives."""
        assert item.external_id == "p1"
        assert item.item_key == "onenote:note:p1"

    def test_a_title_is_trimmed(self, item):
        assert item.title == "2026-01-20"

    def test_an_untitled_page_still_has_a_name(self):
        tree = {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("p1", title="")],
        }
        conn, _ = connector(FakeGraph(recent=[notebook("N")], tree=tree))
        assert conn.fetch(context()).items[0].title == "Untitled page"

    def test_notes_stay_out_of_the_task_pipeline(self, item):
        """`is_task_candidate` needs `has_personal_signal`, and a note carries
        none -- the same choice `files` makes, and deliberately: a notebook is
        reference material, not somebody asking for something."""
        assert not item.signals.i_authored
        assert not item.signals.awaiting_me


class TestItOnlyEverReads:
    def test_no_request_is_a_write(self):
        """The token carries `Notes.ReadWrite.All`, inherited from the app
        registration. Nothing in the API stops a careless call from editing
        somebody's shared team notebook, so this is a rule rather than an
        accident of what was needed."""
        tree = {
            "/notebooks": [notebook("N")],
            "/sections": [{"id": "sec-1", "displayName": "S"}],
            "/sections/sec-1/pages": [page("p1")],
        }
        graph = FakeGraph(recent=[notebook("N")], tree=tree)

        def refuse_writes(*a, **k):
            raise AssertionError("OneNote must never POST, PATCH or DELETE")

        graph.post = graph.patch = graph.delete = refuse_writes
        OneNoteConnector(client=graph).fetch(context())
        assert graph.asked  # it really did call Graph
