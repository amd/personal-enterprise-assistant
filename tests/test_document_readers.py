# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What happens when a document cannot be read, and who is told.

Every test here comes from one review of the documents branch, where five
questions about five real files were each answered "the synced record has no
document text". Three separate defects produced that one sentence, and the
reason it took a reviewer to find them is that each is silent by construction:

* The four extraction packages are imported *lazily*, inside each reader, so a
  virtualenv that predated them failed per file rather than at startup.
* The crawler cached the fingerprint of every file it failed on, so installing
  the packages would have fixed nothing -- the next crawl matches the
  fingerprint, counts the file unchanged, and never opens it again.
* The recorded reason was never carried out of the database, so the model could
  only report the absence of text, not its cause.

The through-line is that a fault in the *environment* was recorded as a verdict
on 500 *documents*. These tests pin the distinction.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from chief_of_staff import readiness
from chief_of_staff.connectors import files as files_connector
from chief_of_staff.connectors import files_extract
from chief_of_staff.connectors.base import FetchContext, Outcome, ScopeRef
from chief_of_staff.connectors.files import FilesConnector
from chief_of_staff.connectors.files_extract import (
    Unextractable,
    extract,
    missing_libraries,
)
from chief_of_staff.time_utils import Window

NOW = datetime(2026, 10, 29, 9, 0, tzinfo=UTC)
WINDOW = Window(NOW - timedelta(hours=24), NOW, 24, "default")


def ctx(folder) -> FetchContext:
    return FetchContext(
        window=WINDOW, me="", scopes=(ScopeRef(kind="folder", value=str(folder)),)
    )


def absent(name: str):
    """A reader whose package is not installed, as Python reports it."""

    def reader(path):
        raise ModuleNotFoundError(f"No module named '{name}'", name=name)

    return reader


def uninstalled(monkeypatch):
    """The four packages unimportable, the way they really are when absent.

    Patched at `import_module` rather than at `find_spec`, because that is
    where `missing_libraries` now asks -- a package whose files are on disk
    and which raises on import has a spec, and an interrupted `uv pip install`
    leaves exactly that.
    """
    real = files_extract.importlib.import_module

    def blocked(name, *args, **kwargs):
        if name in files_extract.PACKAGES:
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(files_extract.importlib, "import_module", blocked)


def locked(path):
    """A reader for a file somebody else has open."""
    raise PermissionError(13, "being used by another process")


def document(folder, name: str = "Linux.docx"):
    path = folder / name
    path.write_bytes(b"PK\x03\x04 not really a docx, the reader is stubbed")
    return path


class TestAMissingReaderIsNotTheDocumentsFault:
    def test_it_names_the_package_to_install_not_the_module_that_failed(
        self, tmp_path, monkeypatch
    ):
        """`No module named 'docx'` is not an instruction anybody can follow.
        The distribution is called python-docx and the module is not."""
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", absent("docx"))
        with pytest.raises(Unextractable) as raised:
            extract(document(tmp_path), retry_delay=0.0)
        assert "python-docx is not installed" == str(raised.value)

    def test_it_is_never_permanent(self, tmp_path, monkeypatch):
        """The whole point. A permanent verdict is cached, and this one would
        survive the install that fixes it."""
        monkeypatch.setitem(files_extract.EXTRACTORS, ".pptx", absent("pptx"))
        with pytest.raises(Unextractable) as raised:
            extract(tmp_path / "deck.pptx", retry_delay=0.0)
        assert raised.value.permanent is False

    def test_it_does_not_blame_the_file_on_the_way_past(self, tmp_path, monkeypatch):
        """`classify_failure` opens the file to decide whether retrying is
        futile. On a missing reader it finds a perfectly healthy document,
        reports "try again", and the retry raises the identical import error --
        which used to arrive as `ModuleNotFoundError: No module named 'docx'`
        against a file that was never the problem."""
        calls: list[object] = []

        def counted(path):
            calls.append(path)
            raise ModuleNotFoundError("No module named 'docx'", name="docx")

        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", counted)
        with pytest.raises(Unextractable):
            extract(document(tmp_path), retry_delay=0.0)
        assert len(calls) == 1, "a missing package is not worth a second attempt"

    def test_a_locked_file_is_not_permanent_either(self, tmp_path, monkeypatch):
        """Same class of mistake with a different cause: Word has the file
        open for ten minutes, and caching that would empty it forever."""
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", locked)
        with pytest.raises(Unextractable) as raised:
            extract(document(tmp_path), retry_delay=0.0)
        assert raised.value.permanent is False

    def test_a_format_we_do_not_read_is_permanent(self, tmp_path):
        """The contrast. Nothing about this machine will ever change it, so
        the crawler is right to record it and move on."""
        with pytest.raises(Unextractable) as raised:
            extract(tmp_path / "drawing.vsdx", retry_delay=0.0)
        assert raised.value.permanent is True

    def test_text_needs_no_package_at_all(self, tmp_path, monkeypatch):
        """Why the reviewer's `space.txt` answered while every Office file did
        not -- the one observation that identified the cause."""
        uninstalled(monkeypatch)
        assert missing_libraries() == ["python-docx", "python-pptx", "pypdf", "openpyxl"]
        note = tmp_path / "space.txt"
        note.write_text("Spiderman is in space", encoding="utf-8")
        assert extract(note) == "Spiderman is in space"


class TestTheCrawlerDoesNotCacheAFailureItMayHaveCaused:
    """The defect that made the other two unrecoverable.

    A fingerprint is the crawler's promise that a file has been dealt with.
    Storing one for a failure it caused itself means the repair -- installing
    the package -- changes nothing: the next crawl sees a file it already has.
    There is no `--force`, so "nothing" is permanent.
    """

    def fetch(self, folder, monkeypatch, *, known=None):
        monkeypatch.setattr(files_connector, "_stored_fingerprints", lambda: known or {})
        return FilesConnector().fetch(ctx(folder))

    def test_a_missing_reader_leaves_the_file_stale(self, tmp_path, monkeypatch):
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", absent("docx"))
        document(tmp_path)
        result = self.fetch(tmp_path, monkeypatch)
        assert len(result.items) == 1, "the title is still worth finding"
        assert result.items[0].body == ""
        assert result.items[0].raw["fingerprint"] == ""

    def test_and_so_the_next_crawl_reads_it_again(self, tmp_path, monkeypatch):
        """The round trip the bug actually broke: what the first pass stored,
        handed back to the second as what is already known."""
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", absent("docx"))
        path = document(tmp_path)
        first = self.fetch(tmp_path, monkeypatch)
        stored = {i.external_id: i.raw["fingerprint"] for i in first.items}

        # The package arrives.
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", lambda p: "Linux ecosystem")
        second = self.fetch(tmp_path, monkeypatch, known=stored)
        assert [i.body for i in second.items] == ["Linux ecosystem"]
        assert second.items[0].raw["fingerprint"] != ""
        assert second.items[0].external_id == str(path)

    def test_a_sensitivity_label_is_remembered(self, tmp_path, monkeypatch):
        """The contrast, and the reason this is not simply "never cache a
        failure": an encrypted file is encrypted on every pass, and re-reading
        40 of them every sync forever is what the fingerprint is for."""
        def encrypted(path):
            raise ValueError("not a zip file")

        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", encrypted)
        monkeypatch.setattr(files_extract, "classify_failure",
                            lambda path: "protected by a sensitivity label")
        document(tmp_path)
        result = self.fetch(tmp_path, monkeypatch)
        assert result.items[0].raw["unextractable"] == "protected by a sensitivity label"
        assert result.items[0].raw["fingerprint"] != ""

    def test_the_second_crawl_then_leaves_it_alone(self, tmp_path, monkeypatch):
        def encrypted(path):
            raise ValueError("not a zip file")

        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", encrypted)
        monkeypatch.setattr(files_extract, "classify_failure",
                            lambda path: "protected by a sensitivity label")
        document(tmp_path)
        first = self.fetch(tmp_path, monkeypatch)
        stored = {i.external_id: i.raw["fingerprint"] for i in first.items}
        second = self.fetch(tmp_path, monkeypatch, known=stored)
        assert second.items == []
        assert second.stats["unchanged"] == 1


class TestTheRunReportsIt:
    def test_a_missing_package_makes_the_source_partial(self, tmp_path, monkeypatch):
        """Not a statistic buried in `stats["reasons"]`. The reviewer's sync
        reported every source green while indexing nothing readable."""
        monkeypatch.setattr(files_connector, "_stored_fingerprints", dict)
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", absent("docx"))
        uninstalled(monkeypatch)
        document(tmp_path)
        result = FilesConnector().fetch(ctx(tmp_path))
        assert result.outcome is Outcome.PARTIAL
        assert "python-docx" in result.error
        assert "titles with no text" in result.error

    def test_a_healthy_run_says_nothing_about_packages(self, tmp_path, monkeypatch):
        monkeypatch.setattr(files_connector, "_stored_fingerprints", dict)
        monkeypatch.setitem(files_extract.EXTRACTORS, ".docx", lambda p: "text")
        document(tmp_path)
        result = FilesConnector().fetch(ctx(tmp_path))
        assert result.outcome is Outcome.OK
        assert result.error == ""


class TestDoctorAsksBeforeTheUserDoes:
    def test_it_warns_and_names_the_packages(self, monkeypatch):
        uninstalled(monkeypatch)
        step = readiness._documents()
        assert step.state is readiness.State.WARN
        assert "python-docx" in step.detail

    def test_it_does_not_block_an_install_that_indexes_no_documents(self, monkeypatch):
        """A judgement about blast radius, not severity. `Readiness.ready`
        gates startup, and somebody who never watches a folder is not broken
        by this -- the source's own PARTIAL is what reaches anyone who is."""
        uninstalled(monkeypatch)
        assert readiness._documents().blocking is False

    def test_it_is_quiet_when_everything_imports(self):
        assert readiness._documents().state is readiness.State.OK
