# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Documents other people shared with this account.

Indexing only what the user created covers half a corporate corpus. The deck
that prompted this source lives in a colleague's OneDrive and is not on this
machine at all.

Almost every test here is about what the connector *declines* to do, because
that is where the cost is. The surveyed account shared 500 items totalling
34.5 GB, of which 180 were extractable documents; a connector that downloads
first and filters second moves tens of gigabytes to learn nothing. Deciding
from the listing alone -- extension, size, and a fingerprint built from fields
the listing already carries -- is the whole design.
"""

from __future__ import annotations

import pytest

from chief_of_staff.connectors.base import Outcome
from chief_of_staff.connectors.files_extract import Unextractable
from chief_of_staff.connectors.shared import SharedConnector, _fingerprint
from chief_of_staff.connectors.shared_cache import cached_path

DRIVE = "b!drive-id"


def entry(name: str, *, size: int = 1_000, modified: str = "2026-10-17T10:00:00Z", **extra):
    """One `sharedWithMe` row, in the shape Graph really returns it."""
    item_id = extra.pop("id", f"id-{name}")
    body = {
        "id": item_id,
        "name": name,
        "size": size,
        "lastModifiedDateTime": modified,
        "file": {"mimeType": "application/octet-stream"},
        "webUrl": f"https://contoso-my.sharepoint.com/x/{name}",
        "remoteItem": {
            "id": f"remote-{item_id}",
            "name": name,
            "size": size,
            "lastModifiedDateTime": modified,
            "file": {"mimeType": "application/octet-stream"},
            "parentReference": {"driveId": DRIVE},
        },
    }
    body.update(extra)
    return body


class FakeGraph:
    """Records what was asked for, so a test can assert on what was *not*."""

    def __init__(self, listing, content=b"bytes"):
        self._listing = listing
        self._content = content
        self.downloaded: list[str] = []

    def paged(self, path, **kwargs):
        assert path == "/me/drive/sharedWithMe"
        return self._listing

    def download(self, path, **kwargs):
        self.downloaded.append(path)
        return self._content

    @property
    def auth(self):
        return type("A", (), {"is_authenticated": staticmethod(lambda: True)})()


def connector(listing, content=b"bytes"):
    graph = FakeGraph(listing, content)
    conn = SharedConnector(client=graph)
    return conn, graph


def test_no_opt_in_skips_graph(monkeypatch):
    from dataclasses import replace

    conn, graph = connector([])
    monkeypatch.setattr(graph, "paged", lambda *a, **kw: pytest.fail("unexpected Graph request"))
    assert conn.fetch(replace(_ctx(), scopes=())).outcome is Outcome.SKIPPED
    assert graph.downloaded == []


class TestItFiltersBeforeDownloading:
    def test_a_video_is_never_fetched(self):
        """158 of 500 shared items were `.mp4` on the surveyed account, and
        they are most of the 34.5 GB. Filtering after the transfer would be
        filtering after the cost."""
        conn, graph = connector([entry("keynote.mp4", size=900_000_000)])
        assert conn._candidates(graph._listing) == []

    def test_a_loose_image_is_not_a_document(self):
        conn, graph = connector([entry("photo.png"), entry("chart.jpg")])
        assert conn._candidates(graph._listing) == []

    def test_a_folder_is_skipped(self):
        shared_folder = entry("Team Documents")
        shared_folder.pop("file")
        shared_folder["folder"] = {"childCount": 12}
        conn, graph = connector([shared_folder])
        assert conn._candidates(graph._listing) == []

    def test_an_enormous_document_is_skipped(self):
        conn, graph = connector([entry("archive.pdf", size=500_000_000)])
        assert conn._candidates(graph._listing) == []

    @pytest.mark.parametrize("name", ["deck.pptx", "spec.docx", "report.pdf",
                                      "sheet.xlsx", "notes.md", "recipe.txt"])
    def test_the_formats_we_can_read_are_kept(self, name):
        conn, graph = connector([entry(name)])
        assert len(conn._candidates(graph._listing)) == 1


class TestItDownloadsFromTheOwnersDrive:
    def test_the_route_names_the_drive_the_file_lives_in(self, tmp_path, monkeypatch):
        """`/me/drive/items/{id}` addresses *this* account's drive, where a
        file somebody else owns does not exist. The driveId and the remote id
        both come off `remoteItem`."""
        conn, graph = connector([entry("deck.pptx")])
        [candidate] = conn._candidates(graph._listing)
        conn._download(candidate, tmp_path / "deck.pptx")
        assert graph.downloaded == [f"/drives/{DRIVE}/items/remote-id-deck.pptx/content"]

    def test_an_item_with_no_drive_is_refused_rather_than_guessed_at(self, tmp_path):
        from chief_of_staff.errors import CosError

        conn, _ = connector([])
        with pytest.raises(CosError):
            conn._download({"id": "x", "_drive_id": "", "_remote_id": "x"}, tmp_path / "x")


class TestUnchangedDocumentsCostNothing:
    def test_the_fingerprint_is_size_and_modified_time(self):
        """Both arrive in the listing, so "has this changed?" is answered with
        no download at all. Not a content hash -- that means fetching the thing
        the check exists to avoid -- and not an eTag, which changes when a
        permission does and would re-download a 40 MB deck nobody edited."""
        assert _fingerprint(10, "2026-10-17T10:00:00Z") == "10:2026-10-17T10:00:00Z"
        assert _fingerprint(10, "a") != _fingerprint(11, "a")

    def test_a_known_document_is_not_downloaded_again(self, monkeypatch):
        listing = [entry("deck.pptx", size=10, modified="2026-10-17T10:00:00Z")]
        conn, graph = connector(listing)
        monkeypatch.setattr(
            "chief_of_staff.connectors.shared._stored_fingerprints",
            lambda: {"id-deck.pptx": "10:2026-10-17T10:00:00Z"},
        )
        result = conn.fetch(_ctx())
        assert graph.downloaded == []
        assert result.items == []
        assert result.stats["unchanged"] == 1

    def test_an_edited_document_is_downloaded_again(self, monkeypatch):
        listing = [entry("deck.pptx", size=10, modified="2026-10-18T09:00:00Z")]
        conn, graph = connector(listing)
        monkeypatch.setattr(
            "chief_of_staff.connectors.shared._stored_fingerprints",
            lambda: {"id-deck.pptx": "10:2026-10-17T10:00:00Z"},
        )
        monkeypatch.setattr("chief_of_staff.connectors.shared.extract", lambda p: "new text")
        assert len(conn.fetch(_ctx()).items) == 1
        assert graph.downloaded


class TestOneBadDocumentDoesNotCostThePass:
    def test_a_download_failure_leaves_the_others_indexed(self, monkeypatch):
        conn, graph = connector([entry("bad.pptx"), entry("good.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        monkeypatch.setattr("chief_of_staff.connectors.shared.extract", lambda p: "text")

        def sometimes(path, **kwargs):
            if "bad" in path:
                raise OSError("connection reset")
            return b"bytes"

        graph.download = sometimes
        result = conn.fetch(_ctx())
        assert [i.title for i in result.items] == ["good"]
        assert result.stats["failed"] == 1

    def test_a_failed_document_stores_no_fingerprint_so_it_is_retried(self, monkeypatch):
        """A *transport* failure is not a property of the document, so
        recording it as current would mean never trying again."""
        conn, graph = connector([entry("deck.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        graph.download = lambda path, **k: (_ for _ in ()).throw(OSError("reset"))
        assert conn.fetch(_ctx()).items == []

    def test_a_missing_reader_is_retried_too(self, monkeypatch):
        """The same rule one layer up, and the one that was missing. An
        `Unextractable` used to store its fingerprint unconditionally, so a
        document this process could not read *yet* -- because four packages
        were absent from the virtualenv -- was recorded as read and never
        opened again, with the packages installed and the store unrepairable."""
        conn, _ = connector([entry("deck.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        monkeypatch.setattr(
            "chief_of_staff.connectors.shared.extract",
            lambda p: (_ for _ in ()).throw(
                Unextractable("python-pptx is not installed", permanent=False)
            ),
        )
        [item] = conn.fetch(_ctx()).items
        assert item.body == "", "the title is still worth finding"
        assert item.raw["fingerprint"] == "", "...but it is not a document we have read"

    def test_a_sensitivity_label_is_still_remembered(self, monkeypatch):
        """The contrast. An encrypted document is encrypted on every pass, and
        re-downloading it every sync forever is what the fingerprint prevents."""
        conn, _ = connector([entry("deck.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        monkeypatch.setattr(
            "chief_of_staff.connectors.shared.extract",
            lambda p: (_ for _ in ()).throw(
                Unextractable("protected by a sensitivity label")
            ),
        )
        [item] = conn.fetch(_ctx()).items
        assert item.raw["fingerprint"] != ""

    def test_the_run_names_the_package_rather_than_reporting_success(self, monkeypatch):
        conn, _ = connector([entry("deck.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        monkeypatch.setattr(
            "chief_of_staff.connectors.shared.missing_libraries", lambda: ["python-pptx"]
        )
        monkeypatch.setattr(
            "chief_of_staff.connectors.shared.extract",
            lambda p: (_ for _ in ()).throw(
                Unextractable("python-pptx is not installed", permanent=False)
            ),
        )
        result = conn.fetch(_ctx())
        assert result.outcome is Outcome.PARTIAL
        assert "python-pptx" in result.error

    def test_graph_being_down_fails_the_source_not_the_sync(self, monkeypatch):
        """`Connector.fetch` must not raise."""
        conn, graph = connector([])
        graph.paged = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("503"))
        result = conn.fetch(_ctx())
        assert result.outcome == Outcome.FAILED
        assert "503" in result.error


class TestTheItemItProduces:
    def test_it_cites_the_sharepoint_url(self, monkeypatch):
        """https, so it opens through the desktop window's existing grant --
        none of the `file://` machinery a local document needs."""
        conn, _ = connector([entry("deck.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        monkeypatch.setattr("chief_of_staff.connectors.shared.extract", lambda p: "text")
        [item] = conn.fetch(_ctx()).items
        assert item.url.startswith("https://")

    def test_its_identity_is_the_graph_id_not_the_path(self, monkeypatch):
        """A rename upstream, two people sharing files of the same name, and a
        pruned cache all break a path identity. The id survives all three."""
        conn, _ = connector([entry("deck.pptx")])
        monkeypatch.setattr("chief_of_staff.connectors.shared._stored_fingerprints", dict)
        monkeypatch.setattr("chief_of_staff.connectors.shared.extract", lambda p: "text")
        [item] = conn.fetch(_ctx()).items
        assert item.external_id == "id-deck.pptx"
        assert item.item_key == "shared:pptx:id-deck.pptx"


class TestTheCacheLayout:
    def test_the_path_is_derived_from_the_id(self, tmp_path):
        path = cached_path(tmp_path, "01ABCDEF", "pptx")
        assert path.name == "01ABCDEF.pptx"
        assert path.parent == tmp_path / "shared"

    def test_an_id_cannot_escape_the_cache_directory(self, tmp_path):
        """Graph ids are opaque; nothing guarantees what is in one."""
        path = cached_path(tmp_path, "../../etc/passwd", "pptx")
        # The property that matters is containment, not the absence of dots:
        # separators are what let a name climb, and they are gone.
        assert path.parent == tmp_path / "shared"
        assert path.resolve().is_relative_to((tmp_path / "shared").resolve())

    def test_an_id_that_is_only_dots_does_not_name_the_directory(self, tmp_path):
        """`..` survives the character filter -- dots are legal in filenames --
        so an id of nothing else would resolve to the cache's parent."""
        path = cached_path(tmp_path, "..", "pptx")
        assert path.resolve().is_relative_to((tmp_path / "shared").resolve())


def _ctx():
    from chief_of_staff.connectors.base import FetchContext, ScopeRef
    from chief_of_staff.time_utils import Window, utc_now

    now = utc_now()
    window = Window(start=now, end=now, lookback_hours=24, reason="manual")
    scopes = (ScopeRef("collection", "sharedWithMe"),)
    return FetchContext(window=window, me="me@example.com", scopes=scopes)
