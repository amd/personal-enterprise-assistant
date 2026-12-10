# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Telling the user that a first run is happening, while it happens.

The user chose to pull the whole backlog on first install rather than give
half-baked answers from a partial one: *"its better to have all the info and
have good answers from the beginning"*. On the surveyed account that is 176
shared documents and 1.14 GB of network, then up to an hour of GPU. That
decision is only safe if the application says what it is doing -- from
outside, a silent gigabyte is indistinguishable from a hang, and the honest
reading of "no answers yet" is "this product does not work".

What is tested here is the *reporting while the work happens* half -- the
connectors, and the pipeline that names them. The other half, "how far behind
is the index between runs", is a `/status` field and lives with the rest of
that contract in `test_api_routes.py`; the line the two of them feed is
`desktop/src/lib/setupProgress.test.ts`.
"""

from __future__ import annotations

import pytest

from chief_of_staff.connectors.base import FetchContext, Outcome, ScopeRef
from chief_of_staff.time_utils import Window, utc_now


def context(**over):
    now = utc_now()
    window = Window(start=now, end=now, lookback_hours=24, reason="manual")
    return FetchContext(window=window, me="me@example.com", **over)


def shared_context(**over):
    return context(scopes=(ScopeRef("collection", "sharedWithMe"),), **over)


class TestTheChannelItself:
    def test_a_connector_need_not_know_whether_anyone_is_listening(self):
        """`progress()` is a method rather than a bare optional callback so no
        loop is littered with `if ctx.on_progress is not None`. Every CLI run
        and almost every test builds a context without one."""
        context().progress(1, 2)  # must not raise

    def test_a_broken_listener_cannot_cost_the_fetch(self):
        """The rule `stage_log` already follows. Losing a sync *because of* its
        own progress reporting would be an absurd way to lose one."""

        def explode(done: int, total: int) -> None:
            raise RuntimeError("the UI went away")

        context(on_progress=explode).progress(1, 2)  # must not raise


class TestSharedDocumentsReportWhileTheyDownload:
    """The source this was built for: minutes of transfer, previously silent."""

    @pytest.fixture
    def connector(self, monkeypatch, tmp_path):
        from chief_of_staff.connectors import shared

        monkeypatch.setattr(shared, "_stored_fingerprints", dict)
        monkeypatch.setattr(shared, "extract", lambda p: "text")

        class Graph:
            def paged(self, path, **kwargs):
                return [_entry(f"deck{n}.pptx") for n in range(4)]

            def download(self, path, **kwargs):
                return b"bytes"

            @property
            def auth(self):
                return type("A", (), {"is_authenticated": staticmethod(lambda: True)})()

        return shared.SharedConnector(client=Graph())

    def test_it_says_how_many_before_it_fetches_any(self, connector):
        """The first report lands before the first byte. Without it a first run
        is several minutes of nothing, and nothing looks exactly like a hang."""
        seen: list[tuple[int, int]] = []
        connector.fetch(shared_context(on_progress=lambda d, t: seen.append((d, t))))
        assert seen[0] == (0, 4)

    def test_it_counts_every_document_through(self, connector):
        seen: list[tuple[int, int]] = []
        connector.fetch(shared_context(on_progress=lambda d, t: seen.append((d, t))))
        assert seen == [(0, 4), (1, 4), (2, 4), (3, 4), (4, 4)]

    def test_the_total_counts_only_what_will_be_fetched(self, connector, monkeypatch):
        """Not the 500 items `sharedWithMe` lists, and not the 176 extractable
        ones -- the ones whose fingerprint actually changed. Both halves of
        that check come from the listing, which is what lets this source know
        the size of its own job before starting it.

        A denominator that counted unchanged documents would show a bar that
        stops a long way short of its end on every run after the first.
        """
        from chief_of_staff.connectors import shared

        monkeypatch.setattr(
            shared,
            "_stored_fingerprints",
            lambda: {f"id-deck{n}.pptx": _fingerprint_of() for n in range(2)},
        )
        seen: list[tuple[int, int]] = []
        connector.fetch(shared_context(on_progress=lambda d, t: seen.append((d, t))))
        assert [t for _, t in seen] == [2, 2, 2]

    def test_nothing_to_do_reports_nothing(self, connector, monkeypatch):
        """A pass with no changed documents should not flash "0 of 0" at the
        user on its way past."""
        from chief_of_staff.connectors import shared

        monkeypatch.setattr(
            shared,
            "_stored_fingerprints",
            lambda: {f"id-deck{n}.pptx": _fingerprint_of() for n in range(4)},
        )
        seen: list[tuple[int, int]] = []
        connector.fetch(shared_context(on_progress=lambda d, t: seen.append((d, t))))
        assert seen == []


class TestLocalDocumentsReportWhileTheyAreRead:
    def test_it_counts_the_files_it_opens(self, tmp_path):
        from chief_of_staff.connectors.base import ScopeRef
        from chief_of_staff.connectors.files import FilesConnector

        for n in range(3):
            (tmp_path / f"note{n}.md").write_text("# Notes\n\nSome real prose here.")

        seen: list[tuple[int, int]] = []
        result = FilesConnector().fetch(
            context(
                scopes=(ScopeRef(kind="folder", value=str(tmp_path)),),
                on_progress=lambda d, t: seen.append((d, t)),
            )
        )
        assert result.outcome is Outcome.OK
        assert seen == [(0, 3), (1, 3), (2, 3), (3, 3)]

    def test_an_unextractable_file_still_advances_the_count(self, tmp_path, monkeypatch):
        """Unlike `shared`, this connector stores an item for a file it could
        not read -- the name is still worth finding, and the fingerprint is
        what stops the next run paying for the same failure. So the counter
        follows files *opened*, not files that yielded text."""
        from chief_of_staff.connectors import files
        from chief_of_staff.connectors.base import ScopeRef
        from chief_of_staff.connectors.files_extract import Unextractable

        (tmp_path / "locked.md").write_text("x" * 50)
        monkeypatch.setattr(
            files, "extract", lambda p: (_ for _ in ()).throw(Unextractable("encrypted"))
        )

        seen: list[tuple[int, int]] = []
        files.FilesConnector().fetch(
            context(
                scopes=(ScopeRef(kind="folder", value=str(tmp_path)),),
                on_progress=lambda d, t: seen.append((d, t)),
            )
        )
        assert seen == [(0, 1), (1, 1)]


class TestTheSyncPipelineCarriesItToTheUi:
    def test_a_source_is_named_in_its_own_progress(self, monkeypatch):
        """A connector reports "48 of 176" and knows nothing about what it is
        called. The name is bound in by the pipeline, which is the only part
        that has to care which row of the snapshot to write."""
        from chief_of_staff.briefing import collect

        class Stub:
            name = "shared"
            credential = "none"

            def is_configured(self, *a, **k):
                return True

            def fetch(self, ctx):
                from chief_of_staff.connectors.base import FetchResult

                ctx.progress(48, 176)
                return FetchResult(source=self.name, outcome=Outcome.OK)

        monkeypatch.setattr(collect, "build_configured", lambda: [Stub()])

        class Scopes:
            def refs_for(self, name):
                return ()

        seen: list[tuple[str, int, int]] = []
        now = utc_now()
        collect.fetch_all_sources(
            Window(start=now, end=now, lookback_hours=24, reason="manual"),
            collect.Identity(me="me@example.com"),
            Scopes(),
            on_progress=lambda source, done, total: seen.append((source, done, total)),
        )
        assert seen == [("shared", 48, 176)]


def _entry(name: str, *, size: int = 10, modified: str = "2026-10-17T10:00:00Z"):
    return {
        "id": f"id-{name}",
        "name": name,
        "size": size,
        "lastModifiedDateTime": modified,
        "file": {"mimeType": "application/octet-stream"},
        "webUrl": f"https://example.sharepoint.com/{name}",
        "remoteItem": {
            "id": f"remote-id-{name}",
            "name": name,
            "size": size,
            "lastModifiedDateTime": modified,
            "file": {"mimeType": "application/octet-stream"},
            "parentReference": {"driveId": "b!drive"},
        },
    }


def _fingerprint_of() -> str:
    """What `_entry` above would fingerprint to -- every entry it builds shares
    one size and one modified time, so one value covers all of them."""
    from chief_of_staff.connectors.shared import _fingerprint

    return _fingerprint(10, "2026-10-17T10:00:00Z")
