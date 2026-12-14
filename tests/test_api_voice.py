# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The voice HTTP surface: configuration, and one transcription round trip.

``/voice/config`` is asserted as a whole object rather than field by field,
because the issue fixes the fresh-install reply to an exact JSON document and
an extra field riding along is a contract change nobody reviewed. The ``PUT``
is checked twice over: the reply it returns, and the row it left behind. Only
the second distinguishes "the setting changed" from "the setting changed until
the process restarts" -- which is the whole reason the ``settings`` table is
involved at all.

``/voice/transcribe`` is pinned to its *outbound* wire shape, not just its
reply. A wrong multipart field name answers ``400 Missing 'file' field``,
which reads like a validation error on our side rather than the routing
mistake it is, so the fields are asserted by name against a captured call.

The two failures are tested separately and must stay that way. "Lemonade is
not running" and "the ASR model was never pulled" produce the same empty
result and have opposite remedies -- start a service, or download a model --
which is the same reasoning already recorded for GitHub's ambiguous 403. One
status code for both would make the overlay tell half its users to do the
wrong thing.
"""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import time
import wave
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from chief_of_staff.api.app import create_app
from chief_of_staff.api.deps import db_dep, lemonade_base_url, settings_dep
from chief_of_staff.config import Settings, Tag
from chief_of_staff.models.catalogue import target_for
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from test_model_reassignment import FakeLemonade

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE_URL = "http://127.0.0.1:13305"

FRESH_INSTALL = {
    "enabled": True,
    "hotkey": "Ctrl+Shift+Space",
    "asr_model": "Whisper-Base",
    "language": "en",
    # Fifth field, added deliberately after this contract originally fixed
    # four. Lemonade's `whispercpp` default is `npu`, that backend does not
    # load on this hardware, and an option we do not name is one the server
    # picks for us -- so it is configuration, not an omission.
    "whispercpp_backend": "rocm",
}


def wav_bytes(seconds: float = 0.25) -> bytes:
    """A real 16 kHz mono WAV, which is the only format the endpoint takes."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(struct.pack("<h", 0) * int(16000 * seconds))
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def stored_token(monkeypatch):
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: TOKEN)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, api_port=8765)


@pytest.fixture
def db(tmp_path) -> sqlite3.Connection:
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


@pytest.fixture
def lemonade(monkeypatch) -> FakeLemonade:
    """A Lemonade holding the ASR model, with every call recorded."""
    fake = FakeLemonade(transcription=True)
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    monkeypatch.setattr(
        "chief_of_staff.api.deps.lemonade_base_url", lambda: BASE_URL
    )
    return fake


@pytest.fixture
def client(settings, db, monkeypatch):
    # `base_url` is load-bearing: `LocalOnlyMiddleware` checks the `Host`
    # header, and TestClient's default `testserver` is not in the allowlist.
    app = create_app(settings, with_scheduler=False)
    app.dependency_overrides[db_dep] = lambda: db
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[lemonade_base_url] = lambda: BASE_URL
    monkeypatch.setattr(
        "chief_of_staff.api.routes.model_activities._lemonade_base_url", lambda **_: BASE_URL
    )

    class SyncStatusBudget:
        def get(self, url: str, **kwargs: Any) -> httpx.Response:
            return httpx.get(url, headers=kwargs.get("headers"), timeout=kwargs.get("timeout"))

    monkeypatch.setattr(
        "chief_of_staff.api.routes.model_activities.StatusBudget", SyncStatusBudget
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def calls_to(fake: FakeLemonade, suffix: str) -> list[dict[str, Any]]:
    return [kwargs for url, kwargs in fake.calls if url.endswith(suffix)]


def stored_voice(conn: sqlite3.Connection) -> dict[str, Any]:
    """The voice settings as they survive the process, found by shape.

    The key this is filed under is the route's business; that it reached the
    ``settings`` table at all is this test's.
    """
    for row in conn.execute("SELECT value_json FROM settings").fetchall():
        try:
            value = json.loads(row["value_json"])
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict) and "hotkey" in value:
            return value
    return {}


# -- configuration ----------------------------------------------------------


class TestConfig:
    def test_it_requires_a_token(self, client):
        assert client.get("/voice/config").status_code == 401

    def test_a_fresh_install_returns_exactly_the_documented_object(self, client):
        response = client.get("/voice/config", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == FRESH_INSTALL

    def test_a_partial_put_returns_the_updated_whole(self, client):
        """The overlay sends one field; it gets the full object back, so the
        settings view never has to merge the reply with what it already had."""
        response = client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})
        assert response.status_code == 200
        assert response.json() == {**FRESH_INSTALL, "hotkey": "F9"}

    def test_the_change_is_visible_on_the_next_read(self, client):
        client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})
        assert client.get("/voice/config", headers=AUTH).json()["hotkey"] == "F9"

    def test_the_change_reaches_the_settings_table(self, client, db):
        """A change held only in the cached ``Settings`` object is reverted by
        the next start, silently and with the UI still showing the new value
        until then."""
        client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})
        assert stored_voice(db).get("hotkey") == "F9"

    def test_an_untouched_field_is_not_dropped(self, client, db):
        client.put("/voice/config", headers=AUTH, json={"hotkey": "F9"})
        assert stored_voice(db).get("asr_model") == "Whisper-Base"


class TestAsrModels:
    """What the settings section needs in order to show "model absent" as a
    state rather than as a 409 at first use (spec §7).

    No existing endpoint can answer this. ``GET /models`` is one row per tag,
    and its ``available`` list is filtered to models labelled ``chat`` -- an
    ASR model has none, which is the same property that keeps it out of
    ``Tag`` altogether.
    """

    def test_it_requires_a_token(self, client):
        assert client.get("/voice/asr-models").status_code == 401

    def test_an_installed_model_is_reported_present(self, client, lemonade):
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert body["configured"] == "Whisper-Base"
        assert body["present"] is True
        assert "Whisper-Base" in body["installed"]

    def test_an_absent_model_is_a_200_not_an_error(self, client, monkeypatch):
        """A missing model is a fact about the configuration, and this is the
        page where it gets fixed. An error here would make the settings
        section unable to render the very state it exists to show."""
        fake = FakeLemonade(transcription=False)
        monkeypatch.setattr(httpx, "get", fake.get)
        monkeypatch.setattr(httpx, "post", fake.post)

        response = client.get("/voice/asr-models", headers=AUTH)
        assert response.status_code == 200
        body = response.json()
        assert body["present"] is False
        assert body["configured"] == "Whisper-Base"

    def test_an_unreachable_lemonade_is_a_503(self, client):
        """Not `present: false`. "There is no such model" and "nobody could
        be asked" are different answers, and only one of them means pull
        something."""

        def unreachable() -> str:
            raise HTTPException(503, "No reachable Lemonade.")

        client.app.dependency_overrides[lemonade_base_url] = unreachable
        assert client.get("/voice/asr-models", headers=AUTH).status_code == 503

    def test_a_catalogue_error_is_a_503(self, client, monkeypatch):
        """Lemonade answering 500 is not evidence that the model is missing,
        and reporting it as `present: false` would send the user to pull a
        model they already have."""
        monkeypatch.setattr(
            httpx,
            "get",
            lambda *a, **k: httpx.Response(500, request=httpx.Request("GET", BASE_URL)),
        )
        assert client.get("/voice/asr-models", headers=AUTH).status_code == 503


# -- transcription ----------------------------------------------------------


class TestTranscribe:
    def test_it_requires_a_token(self, client):
        response = client.post(
            "/voice/transcribe", files={"file": ("d.wav", wav_bytes(), "audio/wav")}
        )
        assert response.status_code == 401

    def test_the_outbound_call_is_exactly_the_shape_lemonade_wants(
        self, client, lemonade
    ):
        """Pinned by name. ``file`` is the one field Lemonade checks for, and
        it reports its absence as a 400 that looks like our bug, not its."""
        client.post(
            "/voice/transcribe",
            headers=AUTH,
            files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
        )

        sent = calls_to(lemonade, "/api/v1/audio/transcriptions")
        assert len(sent) == 1
        files = dict(sent[0]["files"] or {})
        fields = {k: v for k, v in files.items() if k != "file" and isinstance(v, str)}
        fields.update(dict(sent[0]["data"] or {}))

        assert "file" in files
        assert fields["model"] == "Whisper-Base"
        assert fields["language"] == "en"

    def test_the_call_goes_to_the_running_lemonade(self, client, lemonade):
        client.post(
            "/voice/transcribe",
            headers=AUTH,
            files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
        )
        urls = [url for url, _ in lemonade.calls]
        assert f"{BASE_URL}/api/v1/audio/transcriptions" in urls

    def test_it_returns_the_raw_transcript_and_the_cleaned_text(
        self, client, lemonade
    ):
        """Both halves are returned. Only ``text`` is typed, but a user told
        the wrong words were heard cannot tell a mis-hearing from a cleanup
        that rewrote a correct transcript."""
        response = client.post(
            "/voice/transcribe",
            headers=AUTH,
            files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["transcript"] == "hello world"
        assert body["text"] == "pong"  # what the faked cleanup call answers
        assert isinstance(body["ms"], int)
        assert body["ms"] >= 0

    def test_the_cleanup_dispatches_to_the_dictate_tags_model(self, client, lemonade, settings):
        """Not any chat call: it names the model `Tag.DICTATE` is assigned,
        directly -- there is no tag metadata to carry anymore, so the model
        named in the request body is the only evidence of which tag this was."""
        client.post(
            "/voice/transcribe",
            headers=AUTH,
            files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
        )
        chats = calls_to(lemonade, "/api/v1/chat/completions")
        assert len(chats) == 1
        assert (chats[0]["json"] or {}).get("model") == target_for(settings.models, Tag.DICTATE)


class TestTheTwoFailuresAreNotReportedAlike:
    """Same symptom, opposite remedies. Collapsing them into one status is
    how the overlay ends up telling a user to start a service that is already
    running."""

    def test_an_unreachable_lemonade_is_a_503(self, client, monkeypatch, lemonade):
        def unreachable() -> str:
            raise HTTPException(503, "No reachable Lemonade.")

        monkeypatch.setattr("chief_of_staff.api.deps.lemonade_base_url", unreachable)
        client.app.dependency_overrides[lemonade_base_url] = unreachable

        response = client.post(
            "/voice/transcribe",
            headers=AUTH,
            files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
        )
        assert response.status_code == 503
        assert lemonade.calls == []

    def test_an_absent_asr_model_is_its_own_state(self, client, monkeypatch):
        """The catalogue answers 200 and simply holds no transcription row --
        Lemonade is up, so 503 would be a lie. 409 is this surface's
        "the server is fine, its contents are not"."""
        fake = FakeLemonade(transcription=False)
        monkeypatch.setattr(httpx, "get", fake.get)
        monkeypatch.setattr(httpx, "post", fake.post)
        monkeypatch.setattr(
            "chief_of_staff.api.deps.lemonade_base_url", lambda: BASE_URL
        )

        response = client.post(
            "/voice/transcribe",
            headers=AUTH,
            files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
        )
        assert response.status_code == 409
        # The remedy is in the message, because the overlay shows it verbatim.
        assert "Whisper-Base" in json.dumps(response.json())
        # And the audio never left: uploading it to a server that cannot
        # transcribe spools a ~2 MB WAV through `%TEMP%` for nothing.
        assert calls_to(fake, "/api/v1/audio/transcriptions") == []


# -- the third state --------------------------------------------------------
#
# A model can also be in the catalogue and refuse to start, which is neither
# of the two failures above and has a third remedy. It is in this file rather
# than its own because the fixtures are the same ones, and pytest fixtures do
# not import cleanly across test modules.

LOAD_ERROR = (
    "Failed to load model 'Whisper-Base': whisper-server failed to start or "
    "become ready"
)


def dictate(client: TestClient) -> httpx.Response:
    return client.post(
        "/voice/transcribe",
        headers=AUTH,
        files={"file": ("dictation.wav", wav_bytes(), "audio/wav")},
    )


@pytest.fixture(autouse=True)
def forget_load_outcomes():
    """No test inherits another's memory of a load.

    ``voice.load_state`` is process-local by design, which makes it shared
    across every test in one pytest run. A ``ready`` left behind by one test
    would make the next one's ``unverified`` assertion pass or fail depending
    on collection order -- the kind of failure nobody debugs on the first try.
    """
    from chief_of_staff.models.activities import forget_activities
    from chief_of_staff.voice import forget_loads

    forget_loads()
    forget_activities()
    yield
    forget_loads()
    forget_activities()


@pytest.fixture
def broken(monkeypatch) -> FakeLemonade:
    """A Lemonade holding the ASR model, which fails to start it."""
    fake = FakeLemonade(transcription=True, load_error=LOAD_ERROR)
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    monkeypatch.setattr("chief_of_staff.api.deps.lemonade_base_url", lambda: BASE_URL)
    return fake


@pytest.fixture
def empty(monkeypatch) -> FakeLemonade:
    """A Lemonade with no transcription row at all."""
    fake = FakeLemonade(transcription=False)
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    monkeypatch.setattr("chief_of_staff.api.deps.lemonade_base_url", lambda: BASE_URL)
    return fake


@pytest.fixture
def downloadable(empty) -> FakeLemonade:
    empty.catalogue.append({
        "id": "Whisper-Base", "recipe": "whispercpp",
        "labels": ["transcription"], "downloaded": False,
    })
    return empty


def wait_download(client, state: str, **fields: Any) -> dict[str, Any]:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        body = client.get("/voice/asr-models/download", headers=AUTH).json()
        if body.get("status") == state and all(body.get(k) == v for k, v in fields.items()):
            return body
        time.sleep(0.01)
    pytest.fail(f"Expected download {state} {fields}, got {body}")


class TestPresentIsNotTheSameQuestionAsUsable:
    """The failure that sent a user a raw 500, reproduced.

    `Whisper-Base` was downloaded, labelled ``transcription`` and listed by
    ``GET /api/v1/models``, and loading it failed anyway -- the only
    `whisper-server` build installed was the NPU one and its runtime was
    broken. Reported as the one boolean this endpoint had, a UI would have
    offered to download a model already on disk, which is the same class of
    wrong answer as telling someone to start a service that is already
    running.

    So ``present`` keeps meaning "in the catalogue" and ``state`` carries the
    rest. Two fields rather than a redefinition, because the two are settled
    by different evidence: a catalogue read, and an actual load.
    """

    def test_a_model_nobody_has_loaded_is_unverified_not_ready(self, client, lemonade):
        """``present`` says it is listed and ``state`` refuses to say more.

        Nothing probes to settle it: loading a whisper model evicts whatever
        holds the NPU slot (hard constraint #23), so a gate that loaded on
        every hotkey press would stop indexing in order to answer a question.
        """
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert body["present"] is True
        assert body["state"] == "unverified"
        assert body["detail"] is None

    def test_an_absent_model_is_absent_in_both_fields(self, client, empty):
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert body["present"] is False
        assert body["state"] == "absent"

    def test_a_failed_load_is_a_409_naming_the_real_reason(self, client, broken):
        """Not a 503, and not a status code. 409 because Lemonade answered and
        is plainly up; the message because "whisper-server failed to start" is
        a sentence someone can act on and "500" is not."""
        response = dictate(client)
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["reason"] == "model_load_failed"
        assert detail["model"] == "Whisper-Base"
        assert detail["message"] == LOAD_ERROR

    def test_the_two_409s_are_told_apart_by_a_field_not_by_prose(self, client, empty):
        """A client choosing between "download this" and "this will not start"
        must not have to parse a sentence to do it. Both are 409; only
        ``reason`` separates them."""
        assert dictate(client).json()["detail"]["reason"] == "model_absent"

    def test_the_failure_is_remembered_so_the_next_press_is_warned_first(
        self, client, broken
    ):
        """The whole point of having asked once. Without it the settings page
        and the dictation gate learn nothing from a failure that already
        happened, and every press repeats it."""
        dictate(client)
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert body["present"] is True
        assert body["state"] == "unloadable"
        assert body["detail"] == LOAD_ERROR

    def test_a_transcription_that_worked_is_evidence_the_model_loads(
        self, client, lemonade
    ):
        dictate(client)
        assert client.get("/voice/asr-models", headers=AUTH).json()["state"] == "ready"

    def test_an_unrelated_500_is_not_reported_as_a_load_failure(
        self, client, monkeypatch, lemonade
    ):
        """Only ``code: "model_load_error"`` means this. Any 500 reported as
        "the model will not load" sends the user to reinstall a model that is
        fine."""
        real_post = lemonade.post

        def post(url, **kwargs):
            if url.endswith("/api/v1/audio/transcriptions"):
                return httpx.Response(
                    500, text="upstream exploded", request=httpx.Request("POST", url)
                )
            return real_post(url, **kwargs)

        monkeypatch.setattr(httpx, "post", post)
        assert dictate(client).status_code == 503
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert body["state"] == "unverified"


# -- which backend actually runs it -----------------------------------------


class TestTheBackendIsNamedRatherThanInherited:
    """The fourth success-shaped failure in this feature, and the cheapest to
    reintroduce.

    `GET /api/v1/system-info` reports `recipes.whispercpp.default_backend:
    "npu"`, so a load that does not name a backend selects it -- and measured
    with `whisper-cli.exe` on a real WAV, `npu` will not load at all while
    `vulkan` loads, reports `status: "ready"` and `device: "gpu"`, and *then*
    dies during inference with exit 127. `rocm` works. None of that is
    visible from a status code, which is why the backend is a setting and is
    stated on every load rather than left out.
    """

    def test_the_load_names_the_backend_and_makes_it_stick(self, client, lemonade):
        """`save_options` is half the point. Without it this call is correct
        only until the next reload Lemonade decides to do on its own -- which
        takes `default_backend`, which is `npu`."""
        dictate(client)
        assert [load for load in lemonade.loads if load["model_name"] == "Whisper-Base"] == [
            {
                "model_name": "Whisper-Base",
                "whispercpp_backend": "rocm",
                "save_options": True,
            }
        ]

    def test_it_happens_before_the_audio_is_sent(self, client, lemonade):
        """Order, not just presence. A backend asserted after the
        transcription request is a backend asserted after Lemonade has
        already loaded the model on its own default."""
        dictate(client)
        urls = [url for url, _ in lemonade.calls]
        assert urls.index("http://127.0.0.1:13305/api/v1/load") < urls.index(
            "http://127.0.0.1:13305/api/v1/audio/transcriptions"
        )

    def test_it_is_asserted_once_rather_than_per_utterance(self, client, lemonade):
        """`save_options` wrote it to disk; repeating it would be a round trip
        and a disk write per utterance to restate a fact already stored."""
        dictate(client)
        dictate(client)
        assert len([load for load in lemonade.loads if load["model_name"] == "Whisper-Base"]) == 1

    def test_changing_the_configuration_re_asserts_it(self, client, lemonade):
        """The pin was made from the old settings. Keeping it would leave a
        user dictating through the backend they just moved off, while the
        settings page reported the new one."""
        dictate(client)
        client.put("/voice/config", headers=AUTH, json={"whispercpp_backend": "cpu"})
        dictate(client)
        assert [load["whispercpp_backend"] for load in lemonade.loads
                if load["model_name"] == "Whisper-Base"] == ["rocm", "cpu"]

    def test_a_load_that_fails_is_caught_even_though_it_answered_200(
        self, client, broken
    ):
        """Lemonade reports a failed load as `{"status": "error"}` with HTTP
        200 as readily as with a 4xx. A status-only check passes here and
        then sends the audio to a model that is not loaded."""
        response = dictate(client)
        assert response.status_code == 409
        assert response.json()["detail"]["reason"] == "model_load_failed"
        assert calls_to(broken, "/api/v1/audio/transcriptions") == []

    def test_a_failure_says_which_backend_and_what_else_exists(self, client, broken):
        """"This model cannot run" said to someone one command from fixing it
        is worse than saying nothing, so the reply carries what the running
        server reports about the alternatives."""
        detail = dictate(client).json()["detail"]
        assert detail["backend"] == "rocm"
        assert detail["backends"]["vulkan"] == "installable"

    def test_npu_is_never_offered(self, client, lemonade):
        """Not filtered in the UI -- filtered here, so there is nothing to
        offer. The NPU
        reports available while its runtime is missing an export, and it has
        no CPU fallback."""
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert "npu" not in body["backends"]
        assert set(body["backends"]) == {"cpu", "rocm", "vulkan"}
        assert body["backend"] == "rocm"

    def test_npu_cannot_be_configured_at_all(self, client):
        """A validator and not a convention, because the ways in are not all
        ours: this endpoint, a `settings` row left by an older build, and
        `COS_VOICE__WHISPERCPP_BACKEND` all reach the same field."""
        response = client.put(
            "/voice/config", headers=AUTH, json={"whispercpp_backend": "npu"}
        )
        assert response.status_code == 422
        assert client.get("/voice/config", headers=AUTH).json()[
            "whispercpp_backend"
        ] == ("rocm")

    def test_an_unaskable_server_does_not_cost_the_model_answer(
        self, client, monkeypatch, lemonade
    ):
        """The backend list is context. Failing the whole read for want of it
        would replace a useful answer -- is the model there? -- with none."""
        real_get = lemonade.get

        def get(url, **kwargs):
            if url.endswith("/api/v1/system-info"):
                raise httpx.ConnectError("no")
            return real_get(url, **kwargs)

        monkeypatch.setattr(httpx, "get", get)
        body = client.get("/voice/asr-models", headers=AUTH).json()
        assert body["present"] is True
        assert body["backends"] == {}


# -- installing the model ---------------------------------------------------


class TestDownload:
    """Spec §7's "we need this model -- may we fetch it?", made real.

    The shape of the call is the thing to pin. Lemonade's default ``pull``
    holds the HTTP response open for the whole download, so whoever closes the
    window first loses it; only ``stream=true, subscribe=false`` hands back a
    server-owned job that outlives the request, and only that mode has a
    percentage to report rather than a spinner to invent.
    """

    def test_it_requires_a_token(self, client):
        assert client.post("/voice/asr-models/download").status_code == 401

    def test_it_starts_a_server_owned_job_rather_than_blocking(self, client, downloadable):
        response = client.post("/voice/asr-models/download", headers=AUTH)
        assert response.status_code == 200
        wait_download(client, "downloading")
        assert calls_to(downloadable, "/api/v1/pull")[-1]["json"] == {
            "model_name": "Whisper-Base",
            "stream": True,
            "subscribe": False,
        }

    def test_it_pulls_the_configured_model_and_takes_no_name(self, client, downloadable):
        """No model parameter, on purpose: a parameterised installer on a
        local port downloads arbitrary checkpoints onto the user's disk, and
        the one legitimate caller already knows which model it means."""
        client.put("/voice/config", headers=AUTH, json={"asr_model": "Whisper-Tiny"})
        downloadable.catalogue.append({
            "id": "Whisper-Tiny", "recipe": "whispercpp",
            "labels": ["transcription"], "downloaded": False,
        })
        client.post("/voice/asr-models/download", headers=AUTH)
        wait_download(client, "downloading")
        assert calls_to(downloadable, "/api/v1/pull")[-1]["json"]["model_name"] == (
            "Whisper-Tiny"
        )

    def test_an_unsized_download_reports_no_percentage_rather_than_zero(
        self, client, downloadable
    ):
        """0% and "not measured yet" draw the same bar and mean different
        things -- one of them looks like a download that has stalled."""
        client.post("/voice/asr-models/download", headers=AUTH)
        body = wait_download(client, "downloading")
        assert body["percent"] is None
        assert body["status"] == "downloading"
        assert body["complete"] is False

    def test_progress_is_read_back_from_the_server_owned_job(self, client, downloadable):
        client.post("/voice/asr-models/download", headers=AUTH)
        wait_download(client, "downloading")
        downloadable.advance_download(
            "Whisper-Base",
            percent=40,
            total_download_size=2_684_354_560,
            overall_bytes_downloaded=1_073_741_824,
        )
        body = wait_download(client, "downloading", percent=40)
        assert body["percent"] == 40
        assert body["bytes_total"] == 2_684_354_560
        assert body["bytes_downloaded"] == 1_073_741_824

    def test_a_finished_job_says_so(self, client, downloadable):
        client.post("/voice/asr-models/download", headers=AUTH)
        wait_download(client, "downloading")
        downloadable.advance_download(
            "Whisper-Base",
            status="completed",
            complete=True,
            percent=100,
            total_download_size=10,
        )
        next(row for row in downloadable.catalogue
             if row["id"] == "Whisper-Base")["downloaded"] = True
        body = wait_download(client, "ready")
        assert body["complete"] is True
        assert body["status"] == "ready"

    def test_no_job_is_a_404_not_an_empty_bar(self, client, empty):
        """"Nothing is downloading" and "a download sitting at 0%" look
        identical as a number and mean opposite things about whether to keep
        polling."""
        assert client.get("/voice/asr-models/download", headers=AUTH).status_code == 404

    def test_an_unreachable_lemonade_is_a_503(self, client, empty):
        def unreachable() -> str:
            raise HTTPException(503, "No reachable Lemonade.")

        client.app.dependency_overrides[lemonade_base_url] = unreachable
        response = client.post("/voice/asr-models/download", headers=AUTH)
        assert response.status_code == 503

    def test_a_refused_pull_becomes_a_failed_activity_not_a_fake_job(self, client, monkeypatch):
        """A job snapshot invented from a rejected request is a progress bar
        for a download that was never started."""
        fake = FakeLemonade(transcription=False, accepts_pull=False)
        fake.catalogue.append({
            "id": "Whisper-Base", "recipe": "whispercpp",
            "labels": ["transcription"], "downloaded": False,
        })
        monkeypatch.setattr(httpx, "get", fake.get)
        monkeypatch.setattr(httpx, "post", fake.post)
        response = client.post("/voice/asr-models/download", headers=AUTH)
        assert response.status_code == 200
        assert "nope" in wait_download(client, "failed")["error"]


class TestSharedModelActivities:
    def test_all_activity_routes_require_authentication(self, client):
        assert client.get("/model-activities").status_code == 401
        assert client.post(
            "/model-activities/prepare", json={"purpose": "voice"}
        ).status_code == 401
        assert client.post("/model-activities/unknown/retry").status_code == 401

    def test_prepare_uses_shared_ids_and_one_server_owned_pull(self, client, downloadable):
        first = client.post(
            "/model-activities/prepare", headers=AUTH, json={"purpose": "voice"}
        ).json()
        second = client.post(
            "/model-activities/prepare", headers=AUTH, json={"purpose": "voice"}
        ).json()
        assert [row["id"] for row in first["activities"]] == [
            row["id"] for row in second["activities"]
        ]
        assert first["ready"] is False
        wait_download(client, "downloading")
        assert len(calls_to(downloadable, "/api/v1/pull")) == 1
        snapshot = client.get("/model-activities", headers=AUTH).json()
        whisper = next(row for row in snapshot["activities"] if row["model"] == "Whisper-Base")
        assert whisper["status"] == "downloading"
        assert whisper["percent"] is None

    def test_arbitrary_purposes_and_unknown_retry_ids_are_rejected(self, client, lemonade):
        assert client.post(
            "/model-activities/prepare", headers=AUTH, json={"purpose": "download-anything"}
        ).status_code == 422
        assert client.post("/model-activities/unconfigured/retry", headers=AUTH).status_code == 404
        assert calls_to(lemonade, "/api/v1/pull") == []

    def test_empty_asr_is_an_error_not_successful_blank_insertion(self, client, lemonade):
        lemonade.transcript = ""
        response = dictate(client)
        assert response.status_code == 422
        assert "No speech" in response.json()["detail"]
        assert calls_to(lemonade, "/api/v1/chat/completions") == []
