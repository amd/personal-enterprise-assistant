# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Per-tag and per-embedding Lemonade host overrides.

`ModelRouter.complete()`/`embed()` already re-read `self._settings` on every
call (`models/router.py`), so a host override that lives *inside* `ModelSpec`
(for a tag) or `ModelSettings.embedding_host` (for embeddings) takes effect at
every one of the application's construction sites with no change to any of
them. These tests prove the override actually changes which URL gets called,
that an untouched tag is unaffected, and that `set_host`/`set_embedding_host`
apply in place and survive a restart -- the same two facts constraint #27
requires of any assignment change.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from chief_of_staff.config import ModelSettings, ModelSpec, Provider, Settings, Tag
from chief_of_staff.models.assignments import hydrate, set_embedding_host, set_host
from chief_of_staff.models.router import ModelRouter
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo

LOCAL = "http://127.0.0.1:13305"
REMOTE = "http://192.0.2.29:13305"


class _Capture:
    """Records every URL `httpx.post` is called with, and answers plausibly."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def post(self, url: str, *, json: dict[str, Any] | None = None, **_: Any) -> httpx.Response:
        self.urls.append(url)
        request = httpx.Request("POST", url)
        body = json or {}
        if url.endswith("/embeddings"):
            n = len(body.get("input", []))
            return httpx.Response(
                200,
                json={"data": [{"index": i, "embedding": [0.0, 0.0]} for i in range(n)]},
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "model": body.get("model", ""),
                "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
            request=request,
        )


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> _Capture:
    fake = _Capture()
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


@pytest.fixture
def settings() -> ModelSettings:
    return ModelSettings()


@pytest.fixture
def db(tmp_path):  # type: ignore[no-untyped-def]
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


class TestCompleteRespectsTagHost:
    def test_default_host_when_no_override(
        self, capture: _Capture, settings: ModelSettings
    ) -> None:
        ModelRouter(LOCAL, settings).complete(Tag.CLASSIFY, "hi")
        assert capture.urls == [f"{LOCAL}/api/v1/chat/completions"]

    def test_tag_override_wins(self, capture: _Capture, settings: ModelSettings) -> None:
        settings.assignments[Tag.CLASSIFY] = settings.assignments[Tag.CLASSIFY].model_copy(
            update={"host": REMOTE}
        )
        ModelRouter(LOCAL, settings).complete(Tag.CLASSIFY, "hi")
        assert capture.urls == [f"{REMOTE}/api/v1/chat/completions"]

    def test_only_the_overridden_tag_moves(
        self, capture: _Capture, settings: ModelSettings
    ) -> None:
        """The whole point: moving `classify` must not drag `extract` with it."""
        settings.assignments[Tag.CLASSIFY] = settings.assignments[Tag.CLASSIFY].model_copy(
            update={"host": REMOTE}
        )
        router = ModelRouter(LOCAL, settings)
        router.complete(Tag.CLASSIFY, "hi")
        router.complete(Tag.EXTRACT, "hi")
        assert capture.urls == [
            f"{REMOTE}/api/v1/chat/completions",
            f"{LOCAL}/api/v1/chat/completions",
        ]


class TestEmbedRespectsEmbeddingHost:
    def test_default_host_when_no_override(
        self, capture: _Capture, settings: ModelSettings
    ) -> None:
        settings.embedding_dim = 2
        ModelRouter(LOCAL, settings).embed(["hello"])
        assert capture.urls == [f"{LOCAL}/api/v1/embeddings"]

    def test_embedding_host_override_wins(
        self, capture: _Capture, settings: ModelSettings
    ) -> None:
        settings.embedding_dim = 2
        settings.embedding_host = REMOTE
        ModelRouter(LOCAL, settings).embed(["hello"])
        assert capture.urls == [f"{REMOTE}/api/v1/embeddings"]


class TestSetHostAppliesInPlaceAndPersists:
    def test_set_host_updates_the_live_object(self, settings: ModelSettings, db: Any) -> None:
        set_host(settings, db, Tag.CLASSIFY, REMOTE)
        assert settings.assignments[Tag.CLASSIFY].host == REMOTE

    def test_only_the_named_tag_is_touched(self, settings: ModelSettings, db: Any) -> None:
        set_host(settings, db, Tag.CLASSIFY, REMOTE)
        assert settings.assignments[Tag.EXTRACT].host == ""

    def test_the_model_is_unchanged(self, settings: ModelSettings, db: Any) -> None:
        before = settings.assignments[Tag.CLASSIFY].model
        set_host(settings, db, Tag.CLASSIFY, REMOTE)
        assert settings.assignments[Tag.CLASSIFY].model == before

    def test_it_survives_a_restart(self, db: Any) -> None:
        set_host(ModelSettings(), db, Tag.CLASSIFY, REMOTE)

        restarted = Settings()
        assert restarted.models.assignments[Tag.CLASSIFY].host == ""
        hydrate(restarted, db)
        assert restarted.models.assignments[Tag.CLASSIFY].host == REMOTE

    def test_clearing_it_restores_local_and_survives_too(self, db: Any) -> None:
        live = ModelSettings()
        set_host(live, db, Tag.CLASSIFY, REMOTE)
        set_host(live, db, Tag.CLASSIFY, "")
        assert live.assignments[Tag.CLASSIFY].host == ""

        restarted = Settings()
        hydrate(restarted, db)
        assert restarted.models.assignments[Tag.CLASSIFY].host == ""

    def test_the_override_is_stored_by_tag(self, settings: ModelSettings, db: Any) -> None:
        set_host(settings, db, Tag.CLASSIFY, REMOTE)
        assert SettingsRepo(db).assignment_overrides()["classify"]["host"] == REMOTE

    def test_a_cloud_tag_s_host_survives_a_restart(self, db: Any) -> None:
        """A configured cloud default can leave `provider_name` empty. Stored as-is it
        would be refused by `hydrate` (issue #71) and the host lost with it,
        so `set_host` pins the provider it was looking at when it wrote."""
        settings = ModelSettings()
        settings.assignments[Tag.CHAT] = ModelSpec(provider=Provider.CLOUD, model="gpt-6-sol")
        set_host(settings, db, Tag.CHAT, REMOTE)
        assert SettingsRepo(db).assignment_overrides()["chat"]["provider_name"] == "amdoai"

        restarted = Settings()
        hydrate(restarted, db)
        assert restarted.models.assignments[Tag.CHAT].host == REMOTE

    def test_a_host_stored_before_pinning_still_survives(self, db: Any) -> None:
        """Rows `set_host` wrote before it pinned carry `provider_name: ""`.
        Refusing them outright would silently send that tag local again."""
        SettingsRepo(db).set_assignment_override(
            "chat",
            {"provider": "cloud", "model": "gpt-6-sol", "provider_name": "", "host": REMOTE},
        )
        restarted = Settings()
        current_default = restarted.models.assignments[Tag.CHAT]
        assert current_default.provider is Provider.LEMONADE
        assert hydrate(restarted, db) == [Tag.CHAT]
        assert restarted.models.assignments[Tag.CHAT] == current_default.model_copy(
            update={"host": REMOTE}
        )
        assert hydrate(restarted, db) == []


class TestSetEmbeddingHostAppliesInPlaceAndPersists:
    def test_updates_the_live_object(self, settings: ModelSettings, db: Any) -> None:
        set_embedding_host(settings, db, REMOTE)
        assert settings.embedding_host == REMOTE

    def test_it_survives_a_restart(self, db: Any) -> None:
        set_embedding_host(ModelSettings(), db, REMOTE)

        restarted = Settings()
        assert restarted.models.embedding_host == ""
        hydrate(restarted, db)
        assert restarted.models.embedding_host == REMOTE

    def test_clearing_it_restores_local_and_survives_too(self, db: Any) -> None:
        live = ModelSettings()
        set_embedding_host(live, db, REMOTE)
        set_embedding_host(live, db, "")

        restarted = Settings()
        hydrate(restarted, db)
        assert restarted.models.embedding_host == ""
