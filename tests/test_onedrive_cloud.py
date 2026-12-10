# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud-only files in a watched folder are downloaded into that folder, then read.

A Files On-Demand placeholder lists with its real size and modified time but
has no bytes on disk. Before this, the crawler skipped every one, so a
document plainly inside a watched folder answered "that document hasn't been
synced into the store". Reading it through the sync client downloads it where
the user can see it -- the same thing opening it in Word does.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from chief_of_staff.connectors import files as files_connector
from chief_of_staff.connectors import files_extract, files_rules
from chief_of_staff.connectors.base import FetchContext, ScopeRef
from chief_of_staff.connectors.files import FilesConnector
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")


def fetch(folder: Path, monkeypatch, known=None):
    monkeypatch.setattr(files_connector, "_stored_fingerprints", lambda: known or {})
    ctx = FetchContext(window=WINDOW, me="", scopes=(ScopeRef(kind="folder", value=str(folder)),))
    return FilesConnector().fetch(ctx)


def placeholders(monkeypatch, *paths: Path) -> set[Path]:
    """Files that report as cloud-only until something reads them."""
    cloud = set(paths)
    monkeypatch.setattr(files_rules, "is_dataless", lambda p: p in cloud)
    return cloud


def hydrations(monkeypatch, cloud: set[Path], *, fail: bool = False) -> list[Path]:
    hydrated: list[Path] = []

    def hydrate(path, skipped):
        if fail:
            skipped.note("in the cloud, download failed")
            return False
        hydrated.append(path)
        cloud.discard(path)
        return True

    monkeypatch.setattr(files_connector, "_hydrate", hydrate)
    return hydrated


class TestAPlaceholderIsDownloadedInPlace:
    def test_it_is_hydrated_then_read_from_its_own_path(self, tmp_path, monkeypatch):
        path = tmp_path / "Weather.docx"
        path.write_bytes(b"")
        cloud = placeholders(monkeypatch, path)
        hydrated = hydrations(monkeypatch, cloud)
        opened: list[Path] = []
        monkeypatch.setitem(
            files_extract.EXTRACTORS, ".docx", lambda p: opened.append(p) or "Sunny Days"
        )

        [item] = fetch(tmp_path, monkeypatch).items
        assert hydrated == [path]
        assert opened == [path], "read from the user's folder, not a private copy"
        assert item.body == "Sunny Days"
        assert item.external_id == str(path)

    def test_an_unchanged_placeholder_is_not_downloaded(self, tmp_path, monkeypatch):
        """Freeing up space again must stick: only a changed file is worth a download."""
        path = tmp_path / "Weather.docx"
        path.write_bytes(b"")
        stat = path.stat()
        cloud = placeholders(monkeypatch, path)
        hydrated = hydrations(monkeypatch, cloud)
        known = {str(path): files_connector._fingerprint(stat.st_size, stat.st_mtime)}
        result = fetch(tmp_path, monkeypatch, known=known)
        assert result.items == []
        assert hydrated == []

    def test_a_local_file_is_not_hydrated(self, tmp_path, monkeypatch):
        (tmp_path / "local.txt").write_text("here", encoding="utf-8")
        hydrated = hydrations(monkeypatch, placeholders(monkeypatch))
        result = fetch(tmp_path, monkeypatch)
        assert [i.body for i in result.items] == ["here"]
        assert hydrated == []


class TestWhenItCannotBeDownloaded:
    def test_it_is_skipped_and_stored_nowhere(self, tmp_path, monkeypatch):
        """Stored nowhere, so the next sync tries again."""
        path = tmp_path / "Weather.docx"
        path.write_bytes(b"")
        hydrations(monkeypatch, placeholders(monkeypatch, path), fail=True)
        result = fetch(tmp_path, monkeypatch)
        assert result.items == []
        assert result.stats["skipped"] == {"in the cloud, download failed": 1}

    def test_a_read_error_is_reported_not_raised(self, tmp_path):
        skipped = files_rules.Skipped()
        assert files_connector._hydrate(tmp_path / "gone.docx", skipped) is False
        assert skipped.counts == {"in the cloud, download failed": 1}
