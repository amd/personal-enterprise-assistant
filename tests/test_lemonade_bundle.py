# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which Lemonade gets staged, and whether it arrived whole.

These exist because the distribution is no longer always the public release.
A patched build carrying unmerged PRs is pointed at by configuration, and the
failure mode that introduces is quiet: stage the wrong archive and everything
starts, with `/usage` reporting no per-model telemetry and nobody able to say
why.
"""

from __future__ import annotations

import hashlib

import pytest

from chief_of_staff.config import LemonadeSettings
from chief_of_staff.errors import ConfigError
from chief_of_staff.models import lemonade as module
from chief_of_staff.models.lemonade import EXE_SUFFIX, Bundle, BundleSource, embeddable_asset


class TestBundleSource:
    def test_blank_settings_mean_the_public_release(self):
        """The default has to stay the default: a developer who has not
        configured anything must keep getting stock Lemonade."""
        source = BundleSource.from_settings(LemonadeSettings())
        assert source.version == module.LEMONADE_VERSION
        assert source.url == module.DOWNLOAD_URL
        assert source.sha256 == ""

    def test_a_version_alone_derives_the_public_url_for_it(self):
        source = BundleSource.from_settings(LemonadeSettings(bundle_version="2030.1.2"))
        assert source.version == "2030.1.2"
        assert source.url.endswith(f"/v2030.1.2/{embeddable_asset('2030.1.2')}")

    def test_an_explicit_url_is_used_verbatim(self):
        """The patched build does not live at a github.com path, so the URL
        cannot be derived from a version number."""
        settings = LemonadeSettings(
            bundle_version="2026.39.1-amd", bundle_url="https://internal/lemonade.zip"
        )
        assert BundleSource.from_settings(settings).url == "https://internal/lemonade.zip"

    def test_a_digest_is_normalised(self):
        """Pasted from a `sha256sum` or a release page, it arrives in either
        case and often with trailing whitespace."""
        settings = LemonadeSettings(bundle_sha256="  ABCDEF  ")
        assert BundleSource.from_settings(settings).sha256 == "abcdef"


def stream_bytes(monkeypatch, payload: bytes, *, calls: list | None = None):
    """Fake httpx.stream yielding `payload`, in the style of test_provider."""

    class FakeResponse:
        def raise_for_status(self):
            return None

        def iter_bytes(self, size):
            yield payload

    class FakeStream:
        def __init__(self, method, url, **kwargs):
            if calls is not None:
                calls.append(url)

        def __enter__(self):
            return FakeResponse()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(module.httpx, "stream", FakeStream)


class TestChecksum:
    def test_a_matching_digest_passes(self, monkeypatch, tmp_path):
        payload = b"a zip, allegedly"
        stream_bytes(monkeypatch, payload)
        source = BundleSource(sha256=hashlib.sha256(payload).hexdigest())
        archive = Bundle(tmp_path, source).download()
        assert archive.read_bytes() == payload

    def test_a_mismatch_raises_and_discards_the_archive(self, monkeypatch, tmp_path):
        """Keeping it would be worse than useless: the cached-archive branch
        would then hand the same bad file back on every subsequent run."""
        stream_bytes(monkeypatch, b"not what was promised")
        source = BundleSource(sha256="0" * 64)
        bundle = Bundle(tmp_path, source)
        with pytest.raises(ConfigError) as caught:
            bundle.download()
        assert "checksum mismatch" in str(caught.value)
        assert not (tmp_path / "_embeddable.zip").exists()
        assert not (tmp_path / "_embeddable.zip.part").exists()

    def test_no_configured_digest_means_no_check(self, monkeypatch, tmp_path):
        """The public release publishes nothing to check against, and
        inventing a pin for it would break on the next upstream bump."""
        stream_bytes(monkeypatch, b"anything at all")
        assert Bundle(tmp_path, BundleSource()).download().is_file()

    def test_a_cached_archive_is_re_verified(self, monkeypatch, tmp_path):
        """The usual way to hold a corrupt archive is a download interrupted
        on an earlier run -- which is exactly the file the cache branch skips.
        """
        (tmp_path / "_embeddable.zip").write_bytes(b"truncated")
        calls: list = []
        stream_bytes(monkeypatch, b"whole", calls=calls)
        bundle = Bundle(tmp_path, BundleSource(url="https://x.test/l.zip", sha256="0" * 64))
        with pytest.raises(ConfigError):
            bundle.download()
        assert calls == [], "a cached archive should be checked, not re-fetched"

    def test_an_interrupted_download_leaves_no_archive_to_cache(self, monkeypatch, tmp_path):
        """Written to `.part` and renamed, so a failure mid-stream cannot
        leave a short file that the next run treats as already downloaded."""

        class Boom:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                class R:
                    def raise_for_status(self):
                        return None

                    def iter_bytes(self, size):
                        yield b"half"
                        raise OSError("connection dropped")

                return R()

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(module.httpx, "stream", Boom)
        with pytest.raises(OSError):
            Bundle(tmp_path, BundleSource()).download()
        assert not (tmp_path / "_embeddable.zip").exists()


class TestStagingFailureNamesTheSource:
    def test_an_archive_without_lemond_names_the_url_it_came_from(
        self, monkeypatch, tmp_path
    ):
        """With a configurable source the likely fault is *which* archive was
        fetched, and a wrong-but-valid zip extracts cleanly."""
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("something/readme.txt", "not a lemonade distribution")
        stream_bytes(monkeypatch, buffer.getvalue())

        source = BundleSource(url="https://internal/wrong.zip")
        with pytest.raises(ConfigError) as caught:
            Bundle(tmp_path, source).stage()
        assert "https://internal/wrong.zip" in str(caught.value)


class TestWhereTheBundleIsStaged:
    """A packaged install must not stage the sidecar inside the virtualenv.

    The old arithmetic resolved to `<venv>/Lib/resources/lemonade` from an
    installed copy -- plausible, writable, and wiped by the next reinstall,
    which would silently discard a staged bundle and re-download it.
    """

    def test_an_explicit_bundle_dir_always_wins(self, tmp_path, monkeypatch):
        from chief_of_staff.api import paths
        from chief_of_staff.config import Settings

        chosen = tmp_path / "elsewhere"
        settings = Settings(data_dir=tmp_path, lemonade=LemonadeSettings(bundle_dir=chosen))
        monkeypatch.setattr(paths, "get_settings", lambda: settings)
        assert paths.bundle_root() == chosen

    def test_a_checkout_keeps_using_the_gitignored_resources_dir(
        self, tmp_path, monkeypatch
    ):
        """So a developer's already-staged bundle is not abandoned."""
        from chief_of_staff.api import paths
        from chief_of_staff.config import Settings

        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.setattr(paths, "get_settings", lambda: Settings(data_dir=tmp_path))
        monkeypatch.setattr(paths, "repo_root", lambda: repo)
        assert paths.bundle_root() == repo / "resources" / "lemonade"

    def test_an_installed_package_stages_under_the_data_dir(self, tmp_path, monkeypatch):
        from chief_of_staff.api import paths
        from chief_of_staff.config import Settings

        monkeypatch.setattr(paths, "get_settings", lambda: Settings(data_dir=tmp_path))
        monkeypatch.setattr(paths, "repo_root", lambda: None)
        assert paths.bundle_root() == tmp_path / "lemonade"

    def test_the_checkout_is_detected_by_marker_not_by_depth(self):
        """Depth arithmetic lands somewhere plausible from both layouts, which
        is why it was never caught. The marker file cannot be ambiguous."""
        from chief_of_staff.api import paths

        found = paths.repo_root()
        assert found is not None, "tests run from a checkout"
        assert (found / "pyproject.toml").is_file()

    def test_the_cli_and_the_api_cannot_disagree(self):
        """They each computed this once, with different parent depths. The
        duplication was invisible because both answers coincided."""
        from chief_of_staff.api.paths import bundle_root
        from chief_of_staff.cli import _bundle_root

        assert _bundle_root() == bundle_root()


class TestStagingFromALocalArchive:
    """How a packaged install gets its sidecar: from the zip it shipped in.

    No URL to resolve, nothing fetched at install time, and no digest for
    someone to configure on a machine whose owner has never seen this code.
    """

    @staticmethod
    def _embeddable(tmp_path):
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr(f"lemonade-embeddable-x/lemond{EXE_SUFFIX}", "binary")
            zf.writestr(f"lemonade-embeddable-x/lemonade{EXE_SUFFIX}", "binary")
            zf.writestr("lemonade-embeddable-x/resources/defaults.json", "{}")
        archive = tmp_path / "sidecar.zip"
        archive.write_bytes(buffer.getvalue())
        return archive

    def test_it_stages_without_touching_the_network(self, tmp_path, monkeypatch):
        def explode(*a, **k):
            raise AssertionError("stage_from must not download")

        monkeypatch.setattr(module.httpx, "stream", explode)
        archive = self._embeddable(tmp_path)
        bundle = Bundle(tmp_path / "root", BundleSource())
        bundle.stage_from(archive)
        assert bundle.is_staged()

    def test_a_configured_digest_is_still_enforced(self, tmp_path):
        archive = self._embeddable(tmp_path)
        bundle = Bundle(tmp_path / "root", BundleSource(sha256="0" * 64))
        with pytest.raises(ConfigError) as caught:
            bundle.stage_from(archive)
        assert "checksum mismatch" in str(caught.value)

    def test_a_missing_archive_says_so(self, tmp_path):
        bundle = Bundle(tmp_path / "root", BundleSource())
        with pytest.raises(ConfigError) as caught:
            bundle.stage_from(tmp_path / "absent.zip")
        assert "No such archive" in str(caught.value)

    def test_a_wrong_archive_is_rejected_rather_than_half_staged(self, tmp_path):
        """An asset that is not an embeddable distribution extracts cleanly
        and simply has no lemond.exe in it."""
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("something/readme.txt", "not lemonade")
        archive = tmp_path / "wrong.zip"
        archive.write_bytes(buffer.getvalue())

        bundle = Bundle(tmp_path / "root", BundleSource())
        with pytest.raises(ConfigError) as caught:
            bundle.stage_from(archive)
        assert "does not look like an embeddable" in str(caught.value)
