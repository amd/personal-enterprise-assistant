# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Fetching what Lemonade could not: the right files, verified, with one restart."""

from __future__ import annotations

import hashlib
import io
import tarfile
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from chief_of_staff.models import activities, direct_download
from chief_of_staff.models.activities import ModelActivities, ModelRequirement
from chief_of_staff.models.direct_download import DirectDownload, DownloadError, resolve_files
from chief_of_staff.models.lemonade import Bundle, LemonadeStatus, Mode

BASE = "http://127.0.0.1:18999"
COMMIT = "a" * 40
MIB = 1 << 20
MODEL = b"model bytes " * (MIB // 4)  # 3 MiB


def backend_archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        info = tarfile.TarInfo("llama-b1/llama-server")
        info.size, info.mode = 2, 0o755
        tf.addfile(info, io.BytesIO(b"ok"))
    return buffer.getvalue()


class World:
    """Lemonade, Hugging Face and GitHub. Lemonade sees new files only after a restart."""

    def __init__(self, tmp_path, monkeypatch):
        self.hub = tmp_path / "hub"
        self.root = tmp_path / "bundle"
        self.archive = backend_archive()
        self.model_digest = hashlib.sha256(MODEL).hexdigest()
        self.backend_digest = hashlib.sha256(self.archive).hexdigest()
        self.requests: list[httpx.Request] = []
        self.starts = 0
        self.known: set[str] = set()
        self.loaded: list[str] = []
        self.drop_first = False
        self.gate = threading.Event()
        self.gate.set()
        self.bundle = Bundle(self.root)
        self.api_key = "synthetic-key"
        self.status = LemonadeStatus(Mode.SPAWNED, BASE, port=18999)
        transport = httpx.MockTransport(self.respond)
        real = httpx.Client
        monkeypatch.setattr(DirectDownload, "_client", staticmethod(
            lambda: real(transport=transport, follow_redirects=True)
        ))
        monkeypatch.setattr(direct_download.httpx, "request", self.lemonade)
        monkeypatch.setattr(httpx, "get", lambda url, **kw: self.lemonade("GET", url, **kw))
        monkeypatch.setattr(httpx, "post", lambda url, **kw: self.lemonade("POST", url, **kw))

    def stop(self) -> None:
        self.loaded.clear()

    def start(self) -> LemonadeStatus:
        self.starts += 1
        self.known = {p.name for p in self.hub.rglob("*.gguf")}
        if (self.root / "bin/llamacpp/metal/version.txt").is_file():
            self.known.add("metal")
        return self.status

    def lemonade(self, method, url, *, json=None, **_):
        path = url.split("/api/v1/")[1]
        name = (json or {}).get("model_name", "")
        payload = {
            "system-info": {"model_storage": {"path": str(self.hub)}, "recipes": {"llamacpp": {
                "backends": {
                    "vulkan": {"state": "unsupported"},
                    "metal": {"state": "installed" if "metal" in self.known else "installable"},
                }}}},
            "models?show_all=true": {"data": [
                {"id": m, "recipe": "llamacpp", "labels": ["chat"],
                 "registry_source": "huggingface", "downloaded": f"{m}-Q4_1.gguf" in self.known,
                 "checkpoints": {"main": f"org/{m}:Q4_1", "npu_cache": "org/npu:x.rai"}}
                for m in ("one", "two")]},
            "install/dry-run": {
                "repo": "org/llama", "version": "b1", "filename": "llama.tar.gz",
                "url": "https://github.com/org/llama/llama.tar.gz",
                "supports_split_archive": False},
            "downloads": [],
            "health": {"all_models_loaded": [
                {"model_name": m, "loaded": True, "backend_alive": True,
                 "backend_health": "ready"} for m in self.loaded]},
        }.get(path)
        if path == "pull":
            return httpx.Response(500, json={"error": "SSL peer certificate was not OK"})
        if path == "load":
            self.loaded.append(name)
            payload = {"status": "success"}
        return httpx.Response(200, json=payload)

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "api.github.com":
            return httpx.Response(200, json={"assets": [
                {"name": "llama.tar.gz", "digest": f"sha256:{self.backend_digest}"}]})
        if url.host == "github.com":
            return httpx.Response(200, content=self.archive)
        if url.path.startswith("/api/models/"):
            name = url.path.split("/")[4]
            return httpx.Response(200, json={"sha": COMMIT, "siblings": [
                {"rfilename": f"{name}-Q4_1.gguf", "lfs": {"sha256": self.model_digest}},
                {"rfilename": f"{name}-Q8_0.gguf"}]})
        self.gate.wait(5)
        start = int(request.headers.get("range", "bytes=0-")[6:-1])
        if self.drop_first:
            self.drop_first = False
            return httpx.Response(200, headers={"content-length": str(len(MODEL))},
                                  stream=Dropped(MODEL[: 2 * MIB + 100]))
        return httpx.Response(206 if start else 200, content=MODEL[start:])


class Dropped(httpx.SyncByteStream):
    def __init__(self, content: bytes) -> None:
        self.content = content

    def __iter__(self):
        yield self.content
        raise httpx.ReadError("connection dropped")


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def settle(manager: ModelActivities, *models: str) -> dict[str, dict]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rows = {row["model"]: row for row in manager.snapshot()}
        if all(rows[m]["status"] in {"ready", "failed", "unknown"} for m in models):
            return rows
        time.sleep(0.01)
    raise AssertionError(manager.snapshot())


class TestSupply:
    def test_it_installs_where_lemonade_looks(self, world):
        seen = []
        fallback = DirectDownload(world)
        assert fallback.supply("one", None, lambda *a: seen.append(a))
        repo = world.hub / "models--org--one"
        assert (repo / "snapshots" / COMMIT / "one-Q4_1.gguf").read_bytes() == MODEL
        assert (repo / "refs" / "main").read_text() == COMMIT
        assert (world.root / "bin/llamacpp/metal/version.txt").read_text() == "b1"
        assert (world.root / "bin/llamacpp/metal/llama-b1/llama-server").is_file()
        assert world.starts == 1
        assert seen[-1] == ("one-Q4_1.gguf", len(MODEL), len(MODEL))
        assert not any("npu" in str(r.url) for r in world.requests)

    def test_a_dropped_transfer_resumes(self, world):
        world.drop_first = True
        assert DirectDownload(world).supply("one", None, lambda *a: None)
        ranges = [r.headers["range"] for r in world.requests if "range" in r.headers]
        assert ranges == [f"bytes={2 * MIB}-"]

    def test_a_file_that_fails_its_checksum_is_not_installed(self, world):
        world.model_digest = "0" * 64
        with pytest.raises(DownloadError, match="SHA-256"):
            DirectDownload(world).supply("one", None, lambda *a: None)
        assert not list(world.hub.rglob("*.gguf*"))

    def test_a_bad_backend_never_replaces_a_working_one(self, world):
        working = world.root / "bin/llamacpp/metal"
        working.mkdir(parents=True)
        (working / "version.txt").write_text("b0")
        world.backend_digest = "0" * 64
        with pytest.raises(DownloadError, match="SHA-256"):
            DirectDownload(world).supply("one", None, lambda *a: None)
        assert (working / "version.txt").read_text() == "b0"
        assert [p.name for p in working.parent.iterdir()] == ["metal"]

    def test_a_download_waits_for_a_restart_in_progress(self, world):
        fallback = DirectDownload(world)
        started, finish, errors = threading.Event(), threading.Event(), []
        start = world.start

        def slow_start():
            started.set()
            finish.wait(5)
            return start()

        world.start = slow_start

        def refuse_while_stopped(*args, original=direct_download.httpx.request, **kwargs):
            if started.is_set() and not finish.is_set():
                errors.append(args)
            return original(*args, **kwargs)

        direct_download.httpx.request = refuse_while_stopped  # restored by the fixture
        first = threading.Thread(target=fallback.supply, args=("one", None, lambda *a: None))
        first.start()
        assert started.wait(5)
        second = threading.Thread(target=fallback.supply, args=("two", None, lambda *a: None))
        second.start()
        time.sleep(0.1)
        finish.set()
        first.join(5)
        second.join(5)
        assert not errors
        assert world.known >= {"one-Q4_1.gguf", "two-Q4_1.gguf"}

    def test_closing_the_app_never_restarts_lemonade(self, world):
        fallback = DirectDownload(world)
        supply = fallback._supply

        def close_afterwards(*args):
            supplied = supply(*args)
            fallback.close()
            return supplied

        fallback._supply = close_afterwards
        assert fallback.supply("one", None, lambda *a: None)
        assert world.starts == 0

    def test_closing_the_app_during_a_restart_leaves_lemonade_stopped(self, world):
        fallback = DirectDownload(world)
        world.stop = fallback.close
        fallback.supply("one", None, lambda *a: None)
        assert world.starts == 0

    def test_a_failed_health_check_does_not_block_the_restart(self, world, monkeypatch):
        lemonade = world.lemonade

        def unhealthy(method, url, **kwargs):
            if url.endswith("/health"):
                raise httpx.ConnectError("refused")
            return lemonade(method, url, **kwargs)

        monkeypatch.setattr(direct_download.httpx, "request", unhealthy)
        assert DirectDownload(world).supply("one", None, lambda *a: None)
        assert world.starts == 1

    def test_nothing_missing_means_no_restart(self, world):
        fallback = DirectDownload(world)
        fallback.supply("one", None, lambda *a: None)
        assert not fallback.supply("one", None, lambda *a: None)
        assert world.starts == 1

    def test_a_lemonade_we_only_attached_to_is_left_alone(self, world):
        world.status = LemonadeStatus(Mode.ATTACHED, BASE, port=18999)
        assert not DirectDownload(world).supply("one", None, lambda *a: None)
        assert not world.requests
        assert world.starts == 0


class TestPreparation:
    def test_models_lemonade_cannot_download_become_ready(self, world):
        world.gate.clear()
        manager = ModelActivities(BASE, poll_interval=0.01)
        manager.fallback = DirectDownload(world)
        manager.prepare([ModelRequirement("one", "chat"), ModelRequirement("two", "chat")])
        deadline = time.monotonic() + 5
        while manager.fallback._queued < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        world.gate.set()
        rows = settle(manager, "one", "two")
        assert {row["status"] for row in rows.values()} == {"ready"}, rows
        assert world.starts == 1, "one restart covers both downloads"
        archives = [r for r in world.requests if r.url.host == "github.com"]
        assert len(archives) == 1, "both models share the backend"

    def test_a_missing_backend_is_never_left_for_the_load_to_fetch(self, world):
        world.start()
        world.known = {"one-Q4_1.gguf"}  # Downloaded, as after a Lemonade update.
        snapshot = world.hub / "models--org--one/snapshots" / COMMIT
        snapshot.mkdir(parents=True)
        (snapshot / "one-Q4_1.gguf").write_bytes(MODEL)
        seen = []
        original = world.lemonade
        direct_download.httpx.post = lambda url, **kw: (
            seen.append((url.split("/api/v1/")[1], "metal" in world.known))
            or original("POST", url, **kw)
        )
        manager = ModelActivities(BASE, poll_interval=0.01)
        manager.fallback = DirectDownload(world)
        manager.prepare([ModelRequirement("one", "chat")])
        assert settle(manager, "one")["one"]["status"] == "ready"
        assert seen == [("load", True)]

    def test_a_later_download_reloads_what_it_unloaded(self, world):
        manager = ModelActivities(BASE, poll_interval=0.01)
        manager.fallback = DirectDownload(world)
        manager.prepare([ModelRequirement("one", "chat")])
        settle(manager, "one")
        manager.prepare([ModelRequirement("two", "chat")])
        settle(manager, "one", "two")
        deadline = time.monotonic() + 5
        while set(world.loaded) != {"one", "two"} and time.monotonic() < deadline:
            time.sleep(0.01)
        assert set(world.loaded) == {"one", "two"}

    def test_the_fallback_s_own_failure_is_reported(self, world):
        world.model_digest = "0" * 64
        manager = ModelActivities(BASE, poll_interval=0.01)
        manager.fallback = DirectDownload(world)
        manager.prepare([ModelRequirement("one", "chat")])
        row = settle(manager, "one")["one"]
        assert row["status"] == "failed"
        assert "Could not download one" in row["detail"]

    @pytest.mark.parametrize(("label", "jobs"), [
        ("chat", [{"model_name": "one", "status": "cancelled"}]),
        ("embedding", []),
    ])
    def test_a_cancelled_or_unsuitable_model_is_not_downloaded(self, world, label, jobs):
        original = world.lemonade

        def lemonade(method, url, **kw):
            if url.endswith("/downloads"):
                return httpx.Response(200, json=jobs)
            return original(method, url, **kw)

        direct_download.httpx.get = lambda url, **kw: lemonade("GET", url, **kw)
        manager = ModelActivities(BASE, poll_interval=0.01)
        manager.fallback = DirectDownload(world)
        manager.prepare([ModelRequirement("one", label)])
        assert settle(manager, "one")["one"]["status"] == "failed"
        assert not world.requests

    def test_without_a_fallback_lemonade_s_error_stands(self, world):
        manager = ModelActivities(BASE, poll_interval=0.01)
        manager.prepare([ModelRequirement("one", "chat")])
        assert "SSL peer certificate" in settle(manager, "one")["one"]["detail"]

    def test_status_stays_readable_during_our_restart(self, world, monkeypatch):
        manager = ModelActivities(BASE)
        manager.fallback = DirectDownload(world)
        manager._set("one", "downloading")
        monkeypatch.setattr(activities, "_MANAGERS", {BASE: manager})
        assert activities.restarting_activities() is None
        manager.fallback.available.clear()
        manager._mark_unavailable(ValueError("restarting"), budget=None)
        assert activities.restarting_activities() == manager.snapshot()
        assert manager.snapshot()[0]["status"] == "downloading"


REPO = [
    "README.md", "Qwen-Q4_0.gguf", "Qwen-Q4_1.gguf", "Qwen-Q4_K_M.gguf", "mmproj-F16.gguf",
    "BF16/Qwen-BF16-00001-of-00002.gguf", "BF16/Qwen-BF16-00002-of-00002.gguf",
    "Qwen-UD-Q8/part-1.gguf", "big-Q6_K-00001-of-00002.gguf", "big-Q6_K-00002-of-00002.gguf",
]


class TestResolveFiles:
    @pytest.mark.parametrize(("variant", "expected"), [
        (":Q4_1", ["Qwen-Q4_1.gguf"]),
        (":q4_k_m", ["Qwen-Q4_K_M.gguf"]),
        (":mmproj-F16.gguf", ["mmproj-F16.gguf"]),
        (":BF16", REPO[5:7]),
        (":UD-Q8", ["Qwen-UD-Q8/part-1.gguf"]),
        (":Q6_K", REPO[8:10]),
    ])
    def test_it_picks_what_lemonade_would(self, variant, expected):
        assert resolve_files(f"org/repo{variant}", REPO) == expected

    def test_no_variant_skips_the_projector(self):
        assert resolve_files("org/repo", ["mmproj-x.gguf", "b.gguf", "a.gguf"]) == ["a.gguf"]

    @pytest.mark.parametrize(("variant", "files", "message"), [
        ("Q4_0", ["a-Q4_0.gguf", "b-Q4_0.gguf"], "several"),
        ("IQ1_S", REPO, r"no \.gguf"),
        ("nope.gguf", REPO, "not in the repository"),
    ])
    def test_it_never_guesses(self, variant, files, message):
        with pytest.raises(DownloadError, match=message):
            resolve_files(f"org/repo:{variant}", files)


def test_the_app_attaches_it_only_to_a_lemonade_it_started(monkeypatch):
    from chief_of_staff import sidecar

    attached = []
    monkeypatch.setattr(sidecar, "MACOS", True)
    monkeypatch.setattr(sidecar, "_reassert_cloud_provider", lambda *a: None)
    monkeypatch.setattr(sidecar.endpoint_resolver, "remember", lambda *a: None)
    monkeypatch.setattr(sidecar, "_attach_fallback", lambda *a: attached.append(a))
    for mode in (Mode.ATTACHED, Mode.SPAWNED):
        supervisor = SimpleNamespace(start=lambda mode=mode: LemonadeStatus(mode, BASE, port=1))
        sidecar.start_in_background(supervisor, SimpleNamespace()).join(5)
    assert len(attached) == 1
