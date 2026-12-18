# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Changing a task type's model, and proving the next call goes there.

Every failure this file used to be written around produced a *working*
application on the wrong model, because a Lemonade policy sat between config
and dispatch and could silently disagree with it (hard constraint #16).
Direct dispatch (``models/router.py``) removed that layer: a call names its
model directly, so config *is* the dispatch target and there is nothing left
that could hold a different answer. What remains worth testing is narrower:

* a model that cannot serve the tag at all is refused at assignment time --
  no ``chat`` surface (#25), or an Anthropic-wire provider this application
  cannot reach from ``chat/completions`` (#4);
* the change reaches every live holder of ``Settings`` in place, survives a
  restart, and only the tags actually moved are persisted;
* a real completion, taken after a reassignment, dispatches to the new model.

``FakeLemonade`` is a catalogue and a completions echo, not a routing engine
-- there is no policy for it to hold anymore. It still refuses what the real
server would refuse (an unknown model name, a 503 catalogue) so the same
tests that used to prove "the install reached the server" now prove "the
assignment call reached the catalogue and the completion call reached the
model it was told to".
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, ClassVar

import httpx
import pytest

from chief_of_staff.config import (
    DEFAULT_LOCAL_MODEL,
    ModelSettings,
    ModelSpec,
    Provider,
    Settings,
    Tag,
    WireFormat,
)
from chief_of_staff.deployment import load_deployment
from chief_of_staff.errors import AssignmentRejected, UpstreamError
from chief_of_staff.models.assignments import hydrate, reassign, reset
from chief_of_staff.models.catalogue import (
    available_models,
    is_dispatchable,
    target_for,
)
from chief_of_staff.models.router import ModelRouter
from chief_of_staff.storage.connection_accounts import AccountRepo
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.storage.settings_repo import SettingsRepo

BASE_URL = "http://127.0.0.1:13305"
LIVE_URL = "http://127.0.0.1:13305"


def lemonade_up() -> bool:
    try:
        return httpx.get(f"{LIVE_URL}/live", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


requires_lemonade = pytest.mark.skipif(not lemonade_up(), reason="no local Lemonade")


# -- a Lemonade that holds a catalogue and echoes completions ---------------

# Shapes copied from a live v2026.39.1 rather than invented: the cloud rows
# carry `recipe: "cloud"` and a `cloud_provider`, the embedding models carry no
# `chat` label, and a prior install can leave a `collection.router` row behind
# even though nothing creates one anymore.
CATALOGUE: list[dict[str, Any]] = [
    {"id": "Qwen3-4B-Instruct-2507-GGUF", "labels": ["chat"], "recipe": "llamacpp",
     "downloaded": True},
    {"id": "Qwen3-8B-GGUF", "labels": ["chat", "reasoning"], "recipe": "llamacpp",
     "downloaded": True},
    {"id": "Qwen3-0.6B-GGUF", "labels": ["chat"], "recipe": "llamacpp", "downloaded": True},
    {"id": "nomic-embed-text-v1-GGUF", "labels": ["embedding"], "recipe": "llamacpp",
     "downloaded": True},
    {"id": "amdoai.gpt-6-sol", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdoai"},
    {"id": "amdoai.gpt-5-nano", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdoai"},
    # The three live classes of tool-bearing behaviour, measured against the
    # real gateway on 2026-10-06 (one tool-bearing `/chat/completions` per
    # cell, with and without `reasoning_effort`). These rows exist so a test
    # can tell the classes apart; see `TOOL_PARAM_POLICY` below.
    {"id": "amdoai.gpt-5.4", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdoai"},
    {"id": "amdoai.gpt-6-luna", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdoai"},
    {"id": "amdoai.gpt-6-astra", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdoai"},
    # The second accepted-and-broken shape, and the one no existing filter
    # touches. Ten Claude rows are live here and every one of them sits under
    # `amdoai` on the **OpenAI** wire -- not under an Anthropic-wire
    # registration -- so `is_dispatchable` says yes, the picker offers it, and
    # a tool-bearing turn answers 500. Constraint #4 protects against a
    # different arrangement than the one this machine actually has.
    {"id": "amdoai.Claude-Haiku-4.5", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdoai"},
    {"id": "instinct-coder.glm-5.2", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "instinct-coder"},
    {"id": "amdgw.Claude-Sonnet-5", "labels": ["cloud", "chat"], "recipe": "cloud",
     "downloaded": True, "cloud_provider": "amdgw"},
    # A legacy install's leftover. Never created by anything now, but a
    # catalogue row from before this project stopped installing one, and
    # `available_models` must still keep it out of the picker.
    {"id": "user.cos-router", "labels": ["chat", "custom"], "recipe": "collection.router",
     "downloaded": True},
]

# Kept out of CATALOGUE on purpose. `Whisper-Base` is not installed on this
# machine, and "the ASR model is absent" is a first-class state the
# voice route has to report differently from "Lemonade is down" -- so the
# default fake holds no transcription row and a test opts into one.
WHISPER_ROW: dict[str, Any] = {
    "id": "Whisper-Base", "labels": ["transcription"], "recipe": "whispercpp",
    "downloaded": True,
}

# What a *tool-bearing* `/chat/completions` needs from each deployment, keyed
# by registry name. Three classes, all measured live on 2026-10-06:
#
#   absent from this table  -- class 1: accepts tools with no remediation
#                              (`amdoai.gpt-5.4`, `amdoai.gpt-5-nano`)
#   a string value          -- class 2: 400s unless `reasoning_effort` is that
#                              value (`amdoai.gpt-6-sol`, `amdoai.gpt-6-luna`)
#   None                    -- class 3: 400s at *every* value, including the
#                              one its own first error message asks for
#                              (`amdoai.gpt-6-astra`, `amdoai.gpt-6.1-sol`)
#
# Class 3 is the one the old two-outcome reading of this bug missed, and it is
# the model from the original report: it is in the catalogue, carries a `chat`
# label and is OpenAI-wire, so every existing filter passes it -- and it still
# cannot serve a chat turn.
#
# **Only measured models appear here.** An earlier revision listed
# `instinct-coder.glm-5.2` as class 2 to keep a test green. That was a guess
# wearing an empirical table's clothes, and wrong twice over: `instinct-coder`
# is not a registration on this machine at all (`system-info` reports exactly
# `amd` and `amdoai`), so no deployment existed to measure; and `config.py`'s
# own comment on `Tag.SUMMARIZE` says glm-5.2 "does not advertise
# tool-calling", which is the stated reason summarize was put on it -- calling
# it class 2 asserts it takes tool-bearing calls at all.
TOOL_PARAM_POLICY: dict[str, str | None] = {
    "amdoai.gpt-6-sol": "none",
    "amdoai.gpt-6-luna": "none",
    "amdoai.gpt-6-astra": None,
}

# Deployments that answer **500** to a tool-bearing request, at every value --
# a separate failure from class 3's 400, and separate in the fixture because
# the two must not be allowed to collapse into one branch under test. Every
# live `amdoai.Claude-*` row does this. Measured on 2026-10-06.
TOOL_UNSUPPORTED_DEPLOYMENTS = frozenset({"amdoai.Claude-Haiku-4.5"})

CLAUDE_UNSUPPORTED = (
    "Generator of Request Content is not supported for specific deployment. "
    "Version: 2023-06-01."
)

# The gateway's own two refusals, verbatim. Reproduced as fixture realism only
# -- nothing under test parses either one; the probe keys on status.
TOOLS_UNSUPPORTED = (
    "Function tools with reasoning_effort are not supported for this model in "
    "/v1/chat/completions. To use function tools, use /v1/responses or set "
    "reasoning_effort to 'none'."
)

# `GET /api/v1/system-info` -> `cloud.providers`.
#
# **Two of these four are not registered on this machine, and an earlier
# revision of this file did not say so** -- which let a reader take the list
# for a measurement. What is actually live here, measured 2026-10-06:
# `amd` (base `https://llm-api.example.test/Unified/v1`, 0 models discovered) and
# `amdoai` (48 models). That is the whole set. There is no `amdgw` and no
# `instinct-coder`, so neither one's presence below is evidence of anything
# about this gateway.
#
# They are retained anyway, as *shapes the code must handle*, because each is
# the only thing exercising live code in `src/`:
#   `amdgw`          -- `is_dispatchable`'s Anthropic-wire branch (#4) and
#                       `available_models`' wire-format filter. Dropping it
#                       would leave that branch untested rather than correct.
#   `instinct-coder` -- the per-spec `provider_name` path, which `config.py`
#                       ships a default pointing at (`Tag.SUMMARIZE`). That
#                       default being aimed at an unregistered provider is a
#                       real bug, filed separately; it is not this file's to
#                       fix, and removing the fixture would hide it.
# `amd` is included because it is live and it explains a real report: a model
# resolving to that prefix 404s, since the registration holds zero models.
PROVIDERS = [
    {"name": "amd", "wire_format": "openai"},
    {"name": "amdoai", "wire_format": "openai"},
    # Not registered here; see above.
    {"name": "instinct-coder", "wire_format": "openai"},
    {
        "name": "amdgw",
        "wire_format": "anthropic",
        "models_discovered": 0,
        "runtime_key_set": False,
        "env_var_set": False,
    },
]


# `GET /api/v1/system-info` -> `recipes`, trimmed to the recipe this project
# reads and copied from the running server's own answer. `default_backend` is
# `npu` there and is reproduced here *because* it is the trap: a load that
# does not name a backend takes it, and that backend does not work.
RECIPES: dict[str, Any] = {
    "whispercpp": {
        "default_backend": "npu",
        "backends": {
            "cpu": {"state": "installed", "devices": ["cpu"]},
            "npu": {"state": "installed", "devices": ["amd_npu"]},
            "rocm": {"state": "installed", "devices": ["amd_gpu"]},
            "vulkan": {"state": "installable", "devices": ["amd_gpu", "cpu"]},
            "metal": {"state": "unsupported", "devices": []},
        },
    }
}


class FakeLemonade:
    """A Lemonade catalogue, plus a completions endpoint that echoes the
    model it was asked for.

    There is nothing left to hold between calls that a policy used to hold --
    direct dispatch means the request already says everything. What this
    still has to simulate faithfully is the catalogue (so assignment refusals
    are tested against real shapes), the multipart transcription call (so the
    voice route's wire format is pinned), and -- since 2026-10-06 -- what a
    *tool-bearing* completion costs: the completions branch was previously a
    200 for every model regardless of body, which made every deployment look
    identical and left nothing able to discriminate the three live classes.
    See ``TOOL_PARAM_POLICY``.
    """

    def __init__(
        self,
        *,
        transcription: bool = False,
        transcript: str = "hello world",
        load_error: str | None = None,
        unknown_models: frozenset[str] = frozenset(),
        accepts_pull: bool = True,
        tool_param_policy: dict[str, str | None] | None = None,
        tool_unsupported: frozenset[str] | None = None,
    ) -> None:
        # Per instance, so a test can model a deployment these tables do not
        # describe without changing what any other test sees.
        self.tool_param_policy: dict[str, str | None] = (
            dict(TOOL_PARAM_POLICY) if tool_param_policy is None
            else dict(tool_param_policy)
        )
        # Deployments that 500 on a tool-bearing request rather than 400.
        self.tool_unsupported: frozenset[str] = (
            TOOL_UNSUPPORTED_DEPLOYMENTS if tool_unsupported is None
            else tool_unsupported
        )
        # A model that is in the catalogue and will not start -- the state
        # that reached a user as a raw 500. Separate from `transcription`
        # because the two are independent: the row is there either way, and
        # that is exactly why a catalogue read cannot answer this.
        self.load_error = load_error
        # Whether a model-download request (`/api/v1/pull` with a bare
        # `model_name`) is accepted. Nothing to do with policy anymore -- this
        # is the real remaining job that endpoint does.
        self.accepts_pull = accepts_pull
        # Names a completion call should 404 on, the way the real server does
        # for a model it does not hold -- confirmed empirically (`404
        # model_not_found`), never a silent substitution.
        self.unknown_models = unknown_models
        # Every `POST /api/v1/load` body, in order. The backend named on each
        # one is the thing to assert: Lemonade's own default is `npu`, so a
        # call that omits it is a call that selects the broken backend.
        self.loads: list[dict[str, Any]] = []
        # Server-owned download jobs, keyed by model name, as
        # `GET /api/v1/downloads` reports them.
        self.downloads: dict[str, dict[str, Any]] = {}
        # Per instance, so opting into a transcription row cannot change what
        # any other test's catalogue holds.
        self.catalogue: list[dict[str, Any]] = list(CATALOGUE)
        if transcription:
            self.catalogue.append(WHISPER_ROW)
        self.transcript = transcript
        # Every completions call, in order -- the model each one named. The
        # thing every test in this file that touches dispatch actually cares
        # about: not a routing decision, just "who did we ask for".
        self.completions: list[str] = []
        # Every outbound call, in order: (url, kwargs). The multipart shape of
        # the transcription call is the thing to pin -- a wrong field name
        # answers `400 Missing 'file' field`, which reads like validation
        # rather than the routing mistake it is -- and kwargs are kept whole
        # so a test asserts the wire, not a summary of it.
        self.calls: list[tuple[str, dict[str, Any]]] = []

    # -- transport ----------------------------------------------------------

    def get(self, url: str, **_: Any) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url.split("?")[0].endswith("/api/v1/models"):
            rows = (
                self.catalogue if "show_all=true" in url
                else [row for row in self.catalogue if row.get("downloaded")]
            )
            return httpx.Response(200, json={"data": rows}, request=request)
        if url.endswith("/api/v1/downloads"):
            return httpx.Response(
                200, json=list(self.downloads.values()), request=request
            )
        if url.endswith("/api/v1/health"):
            return httpx.Response(200, json={"all_models_loaded": [
                {"model_name": body["model_name"], "loaded": True,
                 "backend_alive": True, "backend_health": "ready", "recipe_options": body}
                for body in self.loads
            ]}, request=request)
        if url.endswith("/api/v1/system-info"):
            return httpx.Response(
                200,
                json={"cloud": {"providers": PROVIDERS}, "recipes": RECIPES},
                request=request,
            )
        return httpx.Response(404, json={}, request=request)

    def post(
        self,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        files: Any = None,
        data: Any = None,
        **_: Any,
    ) -> httpx.Response:
        request = httpx.Request("POST", url)
        body = json or {}
        self.calls.append((url, {"json": json, "files": files, "data": data}))
        if url.endswith("/api/v1/load"):
            self.loads.append(dict(body))
            if self.load_error:
                # Lemonade reports a failed load as a 200 with
                # `status: "error"` as readily as it does with a 4xx, which is
                # why the code under test checks the body and not just the
                # status. The fake uses the shape that would slip through a
                # status-only check.
                return httpx.Response(
                    200,
                    json={"status": "error", "message": self.load_error},
                    request=request,
                )
            return httpx.Response(
                200,
                json={"status": "success", "message": "Loaded"},
                request=request,
            )
        if url.endswith("/api/v1/audio/transcriptions"):
            if self.load_error:
                # The real body, verbatim: a 500 whose only useful content is
                # nested two levels down. Reproducing the envelope rather than
                # a flat string is the point -- the code under test has to dig
                # the sentence out of exactly this shape.
                return httpx.Response(
                    500,
                    json={
                        "error": {
                            "code": "model_load_error",
                            "message": self.load_error,
                        }
                    },
                    request=request,
                )
            # Lemonade answers OpenAI's transcription shape: one `text` field.
            return httpx.Response(200, json={"text": self.transcript}, request=request)
        if url.endswith("/api/v1/pull"):
            # The one job this endpoint still does: downloading a *model*.
            if not self.accepts_pull:
                return httpx.Response(400, text="nope", request=request)
            return self._start_download(body, request)
        if url.endswith("/api/v1/chat/completions"):
            model = str(body.get("model") or "")
            self.completions.append(model)
            if model in self.unknown_models:
                return httpx.Response(
                    404,
                    json={
                        "error": {
                            "code": "model_not_found",
                            "message": f"Model {model!r} was not found.",
                        }
                    },
                    request=request,
                )
            if body.get("tools"):
                refusal = self._tool_refusal(model, body, request)
                if refusal is not None:
                    return refusal
            return httpx.Response(200, json=self._echo(model), request=request)
        return httpx.Response(404, json={}, request=request)

    def _tool_refusal(
        self, model: str, body: dict[str, Any], request: httpx.Request
    ) -> httpx.Response | None:
        """How this deployment answers a request that carries tools.

        ``None`` means it answers normally. Everything else is the gateway's
        real 400, envelope included -- it names ``reasoning_effort`` in
        ``error.param`` exactly as the live one does, which is precisely the
        thing nothing under test is allowed to read.
        """
        if model in self.tool_unsupported:
            # The Claude shape: a 500 that is nonetheless the deployment's own
            # answer about itself, carried in the same wrapper as a 400. A
            # classifier that treats every 5xx as "could not ask" lets this
            # one through and stores a model that cannot serve chat.
            return httpx.Response(
                500,
                json=self._wrap(CLAUDE_UNSUPPORTED, 500, "InternalServerError"),
                request=request,
            )
        if model not in self.tool_param_policy:
            return None  # class 1 -- tools need no remediation here
        required = self.tool_param_policy[model]
        sent = body.get("reasoning_effort")
        if required is not None and sent == required:
            return None  # class 2, remediated
        if required is None and sent is not None:
            # The other half of class 3's catch-22: having asked for 'none',
            # the deployment then refuses 'none'.
            message = (
                f"Unsupported value: 'reasoning_effort' does not support {sent!r} "
                f"with this model. Supported values are: 'low', 'medium', "
                f"'high', and 'xhigh'."
            )
        else:
            message = TOOLS_UNSUPPORTED
        return httpx.Response(400, json=self._wrap(message, 400), request=request)

    @staticmethod
    def _wrap(
        message: str, status: int, upstream: str = "BadRequest"
    ) -> dict[str, Any]:
        """Lemonade's error envelope, captured live on 2026-10-06.

        Two things about it are load-bearing and both were got wrong once.

        **The useful sentence is nested two levels down** (#22's shape). The
        top level reads only `"cloud (amdoai) request failed"`, so a flat fake
        would let a top-level read look correct while collapsing every
        distinct refusal into the same four words.

        **`error.details` is present only when a gateway actually replied.**
        That is the one structural difference between "this deployment refuses
        this" and "nobody could ask it", and it is what lets a 500 about a
        Claude deployment be told apart from a 500 from a sick sidecar.
        """
        inner: dict[str, Any] = {
            "statusCode": upstream,
            "llmService": "AzureOpenAI",
            "message": f"... returned {upstream}. Reason: {message}",
            # Null on the live Claude 500, populated on the 400s. Reproduced
            # so the message dig has to cope with both.
            "response": (
                None
                if status >= 500
                else {
                    "error": {
                        "code": None,
                        "message": message,
                        "param": "reasoning_effort",
                        "type": "invalid_request_error",
                    }
                }
            ),
        }
        return {
            "error": {
                "message": "cloud (amdoai) request failed",
                "type": "backend_error",
                "details": {"status_code": status, "response": inner},
            }
        }

    def _start_download(
        self, body: dict[str, Any], request: httpx.Request
    ) -> httpx.Response:
        """A server-owned download job, answered immediately.

        Only `stream=true, subscribe=false` behaves this way. The default
        holds the response open for the whole download, so a caller that
        forgot either flag gets the blocking shape here too -- which is what
        it would get from the real server.
        """
        name = str(body["model_name"])
        if not (body.get("stream") and body.get("subscribe") is False):
            return httpx.Response(
                200,
                json={"status": "success", "message": f"Installed model: {name}"},
                request=request,
            )
        job = {
            "id": f"model:{name}",
            "type": "model",
            "model_name": name,
            "status": "downloading",
            "running": True,
            "percent": 0,
            "total_download_size": 0,
            "overall_bytes_downloaded": 0,
            "complete": False,
        }
        self.downloads[name] = job
        return httpx.Response(200, json=job, request=request)

    def advance_download(self, name: str, **fields: Any) -> None:
        """Move an existing job on, as the server would between two polls."""
        self.downloads[name] = {**self.downloads[name], **fields}

    def _echo(self, model: str) -> dict[str, Any]:
        """A successful completion. Direct dispatch means whatever was asked
        for is what served it -- there is no decision left to simulate."""
        return {
            "model": model,
            "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }


@pytest.fixture
def lemonade(monkeypatch) -> FakeLemonade:
    fake = FakeLemonade()
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


@pytest.fixture
def settings() -> ModelSettings:
    return ModelSettings()


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "cos.db")
    migrate(conn)
    return conn


# -- the fixture's own three classes ---------------------------------------


class TestTheFakeTellsTheThreeClassesApart:
    """The fixture is the measuring instrument here, so it is measured first.

    Until this branch existed the fake returned 200 for every completion and
    never read ``tools``, so a probe asking it "does this deployment need a
    remediation" would have heard "no" from all of them -- and a test built on
    that would have passed identically before and after any fix.
    """

    def _ask(self, fake: FakeLemonade, model: str, **extra: Any) -> int:
        return fake.post(
            f"{BASE_URL}/api/v1/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "tools": [{"type": "function", "function": {"name": "probe"}}],
                **extra,
            },
        ).status_code

    def test_class_one_accepts_tools_bare(self):
        fake = FakeLemonade()
        assert self._ask(fake, "amdoai.gpt-5.4") == 200

    def test_class_two_refuses_bare_and_accepts_none(self):
        fake = FakeLemonade()
        assert self._ask(fake, "amdoai.gpt-6-luna") == 400
        assert self._ask(fake, "amdoai.gpt-6-luna", reasoning_effort="none") == 200

    def test_class_three_refuses_at_every_value(self):
        """The catch-22 verbatim: the first refusal asks for `none`, and the
        second refuses `none`."""
        fake = FakeLemonade()
        assert self._ask(fake, "amdoai.gpt-6-astra") == 400
        assert self._ask(fake, "amdoai.gpt-6-astra", reasoning_effort="none") == 400
        assert self._ask(fake, "amdoai.gpt-6-astra", reasoning_effort="low") == 400

    def test_a_tool_free_call_is_unaffected_on_every_class(self):
        """`rank`, `summarize` and the rest send no tools, so none of this
        reaches them -- which is why the branch is gated on `tools` and not on
        the model."""
        fake = FakeLemonade()
        for model in ("amdoai.gpt-5.4", "amdoai.gpt-6-luna", "amdoai.gpt-6-astra"):
            response = fake.post(
                f"{BASE_URL}/api/v1/chat/completions",
                json={"model": model, "messages": []},
            )
            assert response.status_code == 200


# -- what may be assigned ---------------------------------------------------


class TestAModelThatCannotServeTheTagIsRefused:
    """Both refusals below would otherwise be accepted and then fail on the
    first real call: the tag either reaches something with no chat surface or
    dispatches at a wire format ``chat/completions`` cannot reach."""

    def test_an_embedding_model_has_no_chat_surface(self, lemonade, settings, db):
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.SUMMARIZE, "nomic-embed-text-v1-GGUF")

    @pytest.mark.parametrize("target", ["amdoai.gpt-6-sol", "Experimental-1B"])
    def test_unsupported_dictation_choice_preserves_running_and_stored_assignment(
        self, lemonade, settings, db, target
    ):
        lemonade.catalogue.append({
            "id": "Experimental-1B", "labels": ["chat"], "recipe": "llamacpp",
            "downloaded": True,
        })
        reassign(db, settings, BASE_URL, Tag.DICTATE, "Qwen3-8B-GGUF")
        previous = settings.assignments[Tag.DICTATE].model_copy(deep=True)
        stored = SettingsRepo(db).assignment_overrides()
        with pytest.raises(AssignmentRejected, match="dictation"):
            reassign(db, settings, BASE_URL, Tag.DICTATE, target)
        assert settings.assignments[Tag.DICTATE] == previous
        assert SettingsRepo(db).assignment_overrides() == stored

    def test_an_anthropic_wire_model_cannot_be_dispatched_from_here(
        self, lemonade, settings, db
    ):
        """An Anthropic-wire registration answers `/v1/messages` only, so a
        tag pointed at one would dispatch at a surface that does not serve it.

        **Read what this does and does not prove.** `amdgw` is not registered
        on this machine -- `system-info` reports only `amd` and `amdoai` -- so
        this exercises `is_dispatchable`'s Anthropic branch against a shape,
        not against the live catalogue. Constraint #4's protection is real
        code and worth keeping tested, but it is *not* what stops a Claude
        model being assigned here, because every live Claude row is OpenAI-wire
        under `amdoai` and sails straight through this check. The test below
        is the one that covers the arrangement this machine actually has.
        """
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdgw.Claude-Sonnet-5")

    def test_a_claude_row_on_the_openai_surface_passes_every_catalogue_filter(
        self, lemonade, settings, db
    ):
        """The control for the test above, and the reason the probe exists.

        Ten `amdoai.Claude-*` rows are live here. They carry `['cloud',
        'chat']`, their provider is OpenAI-wire, and they are `downloaded` --
        so every filter `available_models` applies says yes, and the picker
        offers them. Nothing before this change stood between that and a chat
        window that 500s on every message.
        """
        offered = {entry.name for entry in available_models(BASE_URL)}
        assert "amdoai.Claude-Haiku-4.5" in offered
        assert is_dispatchable(settings, Tag.CHAT)

    def test_a_legacy_routing_policy_row_is_not_a_model(self, lemonade, settings, db):
        """`user.cos-router` can still be sitting in the catalogue from before
        this project stopped creating one. `available_models` filters it by
        recipe, so it never reaches the picker regardless of label."""
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.RANK, "user.cos-router")

    def test_a_model_this_lemonade_does_not_hold_is_refused(self, lemonade, settings, db):
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.RANK, "gpt-9-imaginary")

    def test_a_provider_that_discovered_nothing_is_named_instead_of_the_model(
        self, lemonade, settings, db
    ):
        """The refusal has to say which kind of wrong it is.

        A provider with no key registers perfectly well and discovers zero
        models, so none of its models appear in the catalogue -- and the
        generic sentence then blames the *model* for being uninstalled, having
        no `chat` label, or carrying the wrong wire format, all three of which
        are false. Measured: with `amdonprem` keyless, every on-prem
        assignment was refused with a message about `GLM-5.3-Flash`, and the
        time went into checking the model name.

        `amdonprem` is absent from this fixture's catalogue entirely, which is
        exactly the state a keyless provider produces.
        """
        with pytest.raises(AssignmentRejected) as refusal:
            reassign(db, settings, BASE_URL, Tag.RANK, "amdonprem.GLM-5.3-Flash")

        message = str(refusal.value)
        assert "amdonprem" in message
        assert "cos lemonade provider" in message
        # And NOT the three reasons that are untrue here.
        assert "chat" not in message.lower()

    def test_a_missing_model_under_a_known_provider_still_blames_the_model(
        self, lemonade, settings, db
    ):
        """The control for the test above. `amdoai` contributes rows, so a
        name missing under it is genuinely about the model -- the provider's
        key is demonstrably fine."""
        with pytest.raises(AssignmentRejected) as refusal:
            reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-9-imaginary")

        assert "cos lemonade provider" not in str(refusal.value)

    def test_the_bare_name_of_a_cloud_model_is_not_enough(self, lemonade, settings, db):
        """`gpt-6-sol` is served by a registration, and more than one can be
        live with different wire formats. Only the registry name identifies
        one, so the unqualified name is refused rather than guessed at."""
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.RANK, "gpt-6-sol")

    def test_an_unreadable_catalogue_is_not_reported_as_a_bad_model(
        self, monkeypatch, settings, db
    ):
        """Empty means "could not ask", never "there are none" -- Lemonade
        always holds at least a handful of models. Calling it a rejected model
        would send the user off to pick a different one, which cannot help."""
        from chief_of_staff.errors import UpstreamError

        monkeypatch.setattr(
            httpx,
            "get",
            lambda url, **kw: httpx.Response(
                503, json={}, request=httpx.Request("GET", url)
            ),
        )
        with pytest.raises(UpstreamError):
            reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")

    def test_nothing_is_changed_by_a_refusal(self, lemonade, settings, db):
        before = settings.assignments[Tag.RANK]
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.RANK, "user.cos-router")
        assert settings.assignments[Tag.RANK] == before
        assert SettingsRepo(db).assignment_overrides() == {}


# -- the change applies in place, persists, and nothing half-happens --------


class TestTheAssignmentChanges:
    def test_the_spec_moves(self, lemonade, settings, db):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        assert settings.assignments[Tag.RANK].model == "gpt-5-nano"
        assert target_for(settings, Tag.RANK) == "amdoai.gpt-5-nano"

    def test_a_failed_persist_restores_the_previous_spec(
        self, monkeypatch, lemonade, settings, db
    ):
        """Half a change is worse than none: a spec stored under the new
        model with nothing else changed would leave config and the database
        disagreeing about what was actually chosen."""
        from chief_of_staff.storage.settings_repo import SettingsRepo as RealRepo

        def boom(self, *a, **kw):
            raise RuntimeError("disk full")

        monkeypatch.setattr(RealRepo, "set_assignment_override", boom)
        before = settings.assignments[Tag.RANK]

        with pytest.raises(RuntimeError):
            reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        assert settings.assignments[Tag.RANK] == before

    def test_moving_a_tag_local_drops_it_to_the_lemonade_provider(
        self, lemonade, settings, db
    ):
        reassign(db, settings, BASE_URL, Tag.RANK, "Qwen3-0.6B-GGUF")
        assert settings.assignments[Tag.RANK].provider is Provider.LEMONADE

    def test_a_second_provider_serving_the_same_model_is_a_real_change(
        self, lemonade, settings, db
    ):
        """`glm-5.2` and `instinct-coder.glm-5.2` are the same model; which
        registration serves it is the whole difference, and it is the part
        that ends up in the dispatch target."""
        reassign(db, settings, BASE_URL, Tag.SUMMARIZE, "instinct-coder.glm-5.2")
        assert settings.assignments[Tag.SUMMARIZE].provider_name == "instinct-coder"
        assert target_for(settings, Tag.SUMMARIZE) == "instinct-coder.glm-5.2"

    def test_every_other_tag_is_untouched(self, lemonade, settings, db):
        before = {tag: target_for(settings, tag) for tag in Tag if tag is not Tag.RANK}
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        for tag, target in before.items():
            assert target_for(settings, tag) == target


# -- a real call lands on the new model ------------------------------------


class TestTheNextCallGoesToTheNewModel:
    """The property the whole feature is for, asserted on a real completion --
    and on a ``ModelRouter`` built *before* the change, because a long-lived
    one is how the application actually holds it."""

    def test_the_completion_names_the_new_model(self, lemonade, settings, db):
        router = ModelRouter(BASE_URL, settings)

        before = router.complete(Tag.RANK, "ping")
        assert before.route_to == DEFAULT_LOCAL_MODEL
        assert before.routed_correctly

        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")

        after = router.complete(Tag.RANK, "ping")
        assert after.route_to == "amdoai.gpt-5-nano"
        assert lemonade.completions[-1] == "amdoai.gpt-5-nano"
        assert after.routed_correctly

    def test_no_new_router_is_needed(self, monkeypatch, lemonade, settings, db):
        """`ModelRouter.__init__` captures `settings` into `self._settings`,
        and `api/deps` and `scheduler/jobs` both hold one for longer than a
        single call. The change is applied to that object rather than to a
        replacement, so an instance built before it still sends the new
        budget parameter -- which is how a local-to-cloud move avoids a 426
        on the first call after it."""
        router = ModelRouter(BASE_URL, settings)
        sent: dict[str, Any] = {}

        original = lemonade.post

        def capture(url: str, *, json: dict[str, Any] | None = None, **kw: Any):
            if url.endswith("/chat/completions"):
                sent.clear()
                sent.update(json or {})
            return original(url, json=json, **kw)

        monkeypatch.setattr(httpx, "post", capture)

        router.complete(Tag.CLASSIFY, "ping")
        assert "max_tokens" in sent and "max_completion_tokens" not in sent

        sent.clear()
        reassign(db, settings, BASE_URL, Tag.CLASSIFY, "amdoai.gpt-5-nano")
        router.complete(Tag.CLASSIFY, "ping")
        assert "max_completion_tokens" in sent and "max_tokens" not in sent

    def test_an_unavailable_model_fails_loudly_not_silently(self, lemonade, settings, db):
        """The control for the test above: this is what replaces the router's
        old fall-through. A name Lemonade does not actually hold 404s on the
        spot rather than answering from something else."""
        from chief_of_staff.errors import UpstreamError

        lemonade.unknown_models = frozenset({target_for(settings, Tag.RANK)})
        with pytest.raises(UpstreamError):
            ModelRouter(BASE_URL, settings).complete(Tag.RANK, "ping")


# -- it survives a restart --------------------------------------------------


class TestItOutlivesTheProcess:
    def test_the_choice_is_stored(self, lemonade, settings, db):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        assert SettingsRepo(db).assignment_overrides()["rank"]["model"] == "gpt-5-nano"

    def test_a_fresh_process_comes_up_on_it(self, lemonade, settings, db):
        """The restart, simulated exactly: a brand new `Settings` built from
        the build's defaults, hydrated from the database."""
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")

        restarted = Settings()
        assert restarted.models.assignments[Tag.RANK].model == DEFAULT_LOCAL_MODEL
        hydrate(restarted, db)
        assert restarted.models.assignments[Tag.RANK].model == "gpt-5-nano"
        assert target_for(restarted.models, Tag.RANK) == "amdoai.gpt-5-nano"

    def test_untouched_tags_still_follow_the_build(self, lemonade, settings, db):
        """Only overridden tags are stored. Writing the whole table on the
        first change would freeze today's defaults into every install that
        ever opened the picker."""
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        assert set(SettingsRepo(db).assignment_overrides()) == {"rank"}

        moved_on = Settings()
        moved_on.models.assignments[Tag.CLASSIFY] = ModelSpec(
            provider=Provider.LEMONADE, model="a-better-default"
        )
        hydrate(moved_on, db)
        assert moved_on.models.assignments[Tag.CLASSIFY].model == "a-better-default"

    def test_an_override_this_build_cannot_read_is_dropped(self, db):
        """A tag that no longer exists, or a spec shape that changed. Falling
        back to the build's default is a model that certainly works; refusing
        to start is not."""
        SettingsRepo(db).set_assignment_override("no_such_tag", {"model": "x"})
        SettingsRepo(db).set_assignment_override("rank", {"provider": "made-up"})
        fresh = Settings()
        assert hydrate(fresh, db) == []
        assert fresh.models.assignments[Tag.RANK].model == DEFAULT_LOCAL_MODEL

    def test_an_unparseable_settings_row_is_treated_as_absent(self, db):
        db.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("models.assignments", "{not json", "2026-01-01T00:00:00Z"),
        )
        assert SettingsRepo(db).assignment_overrides() == {}


# -- a stored choice names one model, whatever the environment says (#71) ---


class TestAStoredAssignmentNamesAFixedModel:
    """Issue #71. A cloud spec with an empty ``provider_name`` resolves
    against ``cloud_provider_name`` on every read, so a stored one names no
    fixed model -- an older build wrote them, and one environment variable
    re-points them."""

    UNPINNED: ClassVar[dict[str, Any]] = {
        "provider": "cloud",
        "model": "gpt-5-nano",
        "provider_name": "",
        "budget_param": "max_completion_tokens",
    }

    def test_an_unpinned_cloud_spec_is_refused_at_hydrate(self, monkeypatch, db):
        monkeypatch.setenv("COS_MODELS__CLOUD_PROVIDER_NAME", "amd")
        events: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(
            "chief_of_staff.models.assignments.emit",
            lambda type_, **data: events.append((type_, data)),
        )
        SettingsRepo(db).set_assignment_override("rank", dict(self.UNPINNED))

        restarted = Settings()
        assert hydrate(restarted, db) == []
        assert restarted.models.assignments[Tag.RANK].model == DEFAULT_LOCAL_MODEL
        assert target_for(restarted.models, Tag.RANK) != "amd.gpt-5-nano"
        assert (
            "models.override_unreadable",
            {"tag": "rank", "reason": "no provider_name"},
        ) in events

    def test_a_local_spec_needs_no_provider(self, db):
        SettingsRepo(db).set_assignment_override(
            "rank", {"provider": "lemonade", "model": "Qwen3-0.6B-GGUF"}
        )
        restarted = Settings()
        assert hydrate(restarted, db) == [Tag.RANK]

    def test_the_environment_cannot_re_point_a_stored_choice(
        self, monkeypatch, lemonade, settings, db
    ):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")

        monkeypatch.setenv("COS_MODELS__CLOUD_PROVIDER_NAME", "amd")
        restarted = Settings()
        assert restarted.models.cloud_provider_name == "amd"
        hydrate(restarted, db)
        assert target_for(restarted.models, Tag.RANK) == "amdoai.gpt-5-nano"


class TestAStoredChoiceCanBeCleared:
    def test_reset_returns_the_live_tag_to_the_build_default(self, lemonade, settings, db):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        reset(settings, db, Tag.RANK)
        assert settings.assignments[Tag.RANK] == Settings().models.assignments[Tag.RANK]
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_and_it_stays_there_after_a_restart(self, lemonade, settings, db):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        reset(settings, db, Tag.RANK)
        restarted = Settings()
        assert hydrate(restarted, db) == []
        assert restarted.models.assignments[Tag.RANK].model == DEFAULT_LOCAL_MODEL

    def test_it_clears_a_row_hydrate_refused(self, db):
        SettingsRepo(db).set_assignment_override(
            "chat", dict(TestAStoredAssignmentNamesAFixedModel.UNPINNED)
        )
        reset(ModelSettings(), db, Tag.CHAT)
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_it_needs_no_lemonade(self, monkeypatch, settings, db):
        """The way out of a broken choice cannot depend on the thing that may
        be broken."""

        def refuse(*_: Any, **__: Any) -> httpx.Response:
            raise AssertionError("reset must not call Lemonade")

        monkeypatch.setattr(httpx, "get", refuse)
        monkeypatch.setattr(httpx, "post", refuse)
        reset(settings, db, Tag.CHAT)

    def test_other_tags_keep_their_choices(self, lemonade, settings, db):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")
        reassign(db, settings, BASE_URL, Tag.CODE_REVIEW, "amdoai.gpt-5-nano")
        reset(settings, db, Tag.RANK)
        assert set(SettingsRepo(db).assignment_overrides()) == {"code_review"}
        assert settings.assignments[Tag.CODE_REVIEW].model == "gpt-5-nano"

    def test_a_failed_delete_leaves_the_choice_in_place(
        self, monkeypatch, lemonade, settings, db
    ):
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-5-nano")

        def boom(*_: Any) -> None:
            raise RuntimeError("disk full")

        monkeypatch.setattr(SettingsRepo, "clear_assignment_override", boom)
        with pytest.raises(RuntimeError):
            reset(settings, db, Tag.RANK)
        assert settings.assignments[Tag.RANK].model == "gpt-5-nano"

    def test_the_cli_clears_it(self, monkeypatch, tmp_path, db):
        from typer.testing import CliRunner

        from chief_of_staff.cli import app

        SettingsRepo(db).set_assignment_override(
            "chat", dict(TestAStoredAssignmentNamesAFixedModel.UNPINNED)
        )
        live = Settings(data_dir=tmp_path)
        monkeypatch.setattr("chief_of_staff.cli.get_settings", lambda: live)
        monkeypatch.setattr("chief_of_staff.storage.db.get_connection", lambda path: db)

        result = CliRunner().invoke(app, ["models", "reset", "chat"])
        assert result.exit_code == 0, result.output
        assert DEFAULT_LOCAL_MODEL in result.output
        assert SettingsRepo(db).assignment_overrides() == {}


# -- what a reassignment carries over --------------------------------------


class TestTheSpecItBuilds:
    def test_a_cloud_assignment_takes_the_newer_budget_parameter(
        self, lemonade, settings, db
    ):
        """Newer gateway deployments 426 on `max_tokens`; the older ones take
        either. The catalogue does not say which, so the safe one is used."""
        reassign(db, settings, BASE_URL, Tag.CLASSIFY, "amdoai.gpt-5-nano")
        assert settings.assignments[Tag.CLASSIFY].budget_param == "max_completion_tokens"

    def test_a_local_assignment_takes_the_plain_one(self, lemonade, settings, db):
        reassign(db, settings, BASE_URL, Tag.RANK, "Qwen3-0.6B-GGUF")
        assert settings.assignments[Tag.RANK].budget_param == "max_tokens"

    def test_the_task_s_token_budget_is_kept(self, lemonade, settings, db):
        """`max_tokens` is sized to the stage, not to the model -- a reasoning
        model spends the budget on thinking and returns empty content with
        `finish_reason: stop` if it is too small."""
        before = settings.assignments[Tag.CLASSIFY].max_tokens
        reassign(db, settings, BASE_URL, Tag.CLASSIFY, "Qwen3-0.6B-GGUF")
        assert settings.assignments[Tag.CLASSIFY].max_tokens == before

    def test_a_provider_swap_keeps_the_deployment_workarounds(
        self, lemonade, settings, db
    ):
        """Same model, different registration, on a tag that sends no tools.

        **This test used to run on `Tag.CHAT` and its premise was false.** It
        asserted that `reasoning_effort: "none"` is "a property of the model's
        deployment, so it still applies" -- but the live table refutes the
        frame it rests on: `gpt-5.4` and `gpt-6-luna` share a registration and
        differ in class, while `gpt-6-sol` and `gpt-6-luna` differ in name and
        share one. The requirement is per *model deployment*, which a provider
        swap does not change -- and for `chat` it is no longer carried at all,
        because `reassign` now measures it (see the sibling test below).

        What survives, and is what this now pins: for a tag the probe does not
        touch, the carry contract in `spec_for` is unchanged.
        """
        settings.assignments[Tag.SUMMARIZE] = ModelSpec(
            provider=Provider.CLOUD, model="glm-5.2",
            tool_params={"reasoning_effort": "none"},
        )
        reassign(db, settings, BASE_URL, Tag.SUMMARIZE, "instinct-coder.glm-5.2")
        assert settings.assignments[Tag.SUMMARIZE].tool_params == {
            "reasoning_effort": "none"
        }

    def test_a_tool_bearing_tag_is_re_measured_rather_than_carried(
        self, lemonade, settings, db
    ):
        """The other half, and the actual contract change.

        A carried value is a fact about the deployment that *used* to serve
        the tag. For `chat` it is replaced by what the new deployment says,
        even on a same-model provider swap -- otherwise the fix would have
        moved the guess rather than removed it.
        """
        settings.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.CLOUD, model="glm-5.2",
            tool_params={"reasoning_effort": "none"},
        )
        reassign(db, settings, BASE_URL, Tag.CHAT, "instinct-coder.glm-5.2")
        assert settings.assignments[Tag.CHAT].tool_params == {}

    def test_a_different_model_starts_with_none(self, lemonade, settings, db):
        """Nothing in the catalogue reports them, so carrying one model's
        workaround onto another would be a guess dressed as a fact."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5-nano")
        assert settings.assignments[Tag.CHAT].tool_params == {}

    def test_the_provider_and_wire_format_are_recorded_on_the_spec(
        self, lemonade, settings, db
    ):
        """Not left to the global defaults: `is_dispatchable` keys off the
        wire format, and a later change to `cloud_wire_format` must not
        silently reinterpret an assignment made against a different
        provider."""
        reassign(db, settings, BASE_URL, Tag.SUMMARIZE, "instinct-coder.glm-5.2")
        spec = settings.assignments[Tag.SUMMARIZE]
        assert spec.provider_name == "instinct-coder"
        assert spec.wire_format is WireFormat.OPENAI
        assert is_dispatchable(settings, Tag.SUMMARIZE)

    def test_no_reassignment_can_produce_an_undispatchable_tag(
        self, lemonade, settings, db
    ):
        """The invariant behind the refusals: whatever is assignable leaves
        every tag dispatchable, so no tag can be moved into a silent
        fall-through -- which, under direct dispatch, is structurally not a
        fall-through anymore but a loud HTTP error either way."""
        for name in ("Qwen3-0.6B-GGUF", "amdoai.gpt-5-nano", "instinct-coder.glm-5.2"):
            reassign(db, settings, BASE_URL, Tag.RANK, name)
            assert is_dispatchable(settings, Tag.RANK)


# -- what a tool-bearing tag needs, asked rather than assumed ---------------


def _tool_bearing(fake: FakeLemonade) -> list[dict[str, Any]]:
    """Every completions body the fake saw that actually carried tools."""
    return [
        kwargs["json"]
        for url, kwargs in fake.calls
        if url.endswith("/api/v1/chat/completions") and (kwargs["json"] or {}).get("tools")
    ]


class TestChatDiscoversWhatItsDeploymentNeeds:
    """The defect behind issue #69, stated as behaviour.

    ``chat`` is the only tag that sends tools, and whether a deployment
    accepts them is not in the catalogue -- so it is asked. Three answers are
    possible and all three occur live: nothing needed, one remediation needed,
    or no remediation works at all.
    """

    def _extra(self, settings: ModelSettings) -> dict[str, Any]:
        """``extra_body`` of the chat model this assignment would build.

        No transport mocking and no HTTP: ``build_chat_model`` only
        constructs, and ``extra_body`` is a public attribute of what it
        returns. This is the request shape the chat path would actually send.
        """
        from chief_of_staff.models.chat_model import build_chat_model

        return dict(build_chat_model(BASE_URL, settings, Tag.CHAT).extra_body or {})

    def test_a_class_two_model_arrives_with_the_param_it_needs(
        self, lemonade, settings, db
    ):
        """The discriminator. `gpt-6-luna` 400s on a tool-bearing request
        unless `reasoning_effort` is "none", and nothing in source knows that
        -- `gpt-6-sol` is the only model the build default describes."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        assert self._extra(settings)["reasoning_effort"] == "none"

    def test_a_class_one_model_arrives_with_nothing_extra(
        self, lemonade, settings, db
    ):
        """The negative half, and the reason a blanket "cloud chat gets
        reasoning_effort: none" would be wrong: `gpt-5.4` accepts tools bare,
        and sending the param anyway would disable its reasoning silently."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5.4")
        assert "reasoning_effort" not in self._extra(settings)

    def test_a_model_that_cannot_serve_tools_at_all_is_refused(
        self, lemonade, settings, db
    ):
        """`gpt-6-astra` -- the model from the original report. It is in the
        catalogue, carries a `chat` label and is OpenAI-wire, so every
        existing filter passes it, and it still cannot complete a chat turn at
        any value. Accepted-and-broken is the outcome this refuses."""
        before = settings.assignments[Tag.CHAT]
        with pytest.raises(AssignmentRejected):
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-astra")
        # Both halves. The rollback is the one that fails silently (#27).
        assert settings.assignments[Tag.CHAT] == before
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_deployment_that_500s_about_itself_is_refused_too(
        self, lemonade, settings, db
    ):
        """The second accepted-and-broken shape, reached a different way.

        `amdoai.Claude-Haiku-4.5` answers **500** rather than 400 -- "Generator
        of Request Content is not supported for specific deployment" -- at
        every value. A classifier that reads 400 as "refused" and every 5xx as
        "could not ask" would store it and leave chat answering 500 on every
        message, which is the exact outcome AC3 exists to prevent. The rule is
        "cannot serve a tool-bearing turn", not "returned 400".
        """
        before = settings.assignments[Tag.CHAT]
        with pytest.raises(AssignmentRejected) as caught:
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.Claude-Haiku-4.5")
        assert CLAUDE_UNSUPPORTED in str(caught.value)
        assert settings.assignments[Tag.CHAT] == before
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_5xx_with_no_gateway_answer_in_it_is_not_a_rejected_model(
        self, monkeypatch, lemonade, settings, db
    ):
        """The control for the test above, and the line it has to not cross.

        A sick sidecar also answers 5xx. The difference is structural, not
        textual: Lemonade carries the gateway's own response under
        `error.details` only when a gateway replied. Without that envelope
        this is "could not ask", and calling it a bad model would send the
        user off to pick a different one, which cannot help.
        """
        from chief_of_staff.errors import UpstreamError

        original = lemonade.post

        def sick(url: str, *, json: dict[str, Any] | None = None, **kw: Any):
            if url.endswith("/chat/completions") and (json or {}).get("tools"):
                return httpx.Response(
                    503,
                    json={"detail": "service unavailable"},
                    request=httpx.Request("POST", url),
                )
            return original(url, json=json, **kw)

        monkeypatch.setattr(httpx, "post", sick)
        with pytest.raises(UpstreamError):
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5.4")
        assert settings.assignments[Tag.CHAT].model == DEFAULT_LOCAL_MODEL
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_throttle_is_never_a_rejected_model(
        self, monkeypatch, lemonade, settings, db
    ):
        """429 says something about the gateway's load, nothing about the
        model -- even though it is a 4xx and every other 4xx here is an
        answer about the request."""
        from chief_of_staff.errors import UpstreamError

        original = lemonade.post

        def throttled(url: str, *, json: dict[str, Any] | None = None, **kw: Any):
            if url.endswith("/chat/completions") and (json or {}).get("tools"):
                return httpx.Response(
                    429, json={}, request=httpx.Request("POST", url)
                )
            return original(url, json=json, **kw)

        monkeypatch.setattr(httpx, "post", throttled)
        with pytest.raises(UpstreamError):
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5.4")

    def test_the_refusal_quotes_what_the_deployment_said(
        self, lemonade, settings, db
    ):
        """Not a paraphrase. Lemonade wraps the gateway's error, so the top
        level reads only "cloud (amdoai) request failed" while the sentence
        that says what to do is nested two levels below it (#22's shape).
        Reporting the top level would collapse every distinct refusal --
        an expiring deployment, a wrong call shape -- into four identical
        words with opposite remedies."""
        with pytest.raises(AssignmentRejected) as caught:
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-astra")
        said = str(caught.value)
        assert TOOLS_UNSUPPORTED in said
        assert "does not support 'none' with this model" in said

    def test_the_refusal_discriminates(self, lemonade, settings, db):
        """Not "any difficulty means no": the same run that refuses astra
        accepts gpt-5.4, which needed nothing, and gpt-6-luna, which needed
        one thing."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5.4")
        assert settings.assignments[Tag.CHAT].model == "gpt-5.4"
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        assert settings.assignments[Tag.CHAT].model == "gpt-6-luna"

    def test_the_cheapest_answer_is_tried_first(self, lemonade, settings, db):
        """A class-1 model must cost exactly one round trip, and must never be
        offered a remediation it does not need."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5.4")
        bodies = _tool_bearing(lemonade)
        assert len(bodies) == 1
        assert "reasoning_effort" not in bodies[0]


class TestWhatTheProbeIsAllowedToSend:
    """The question is asked with a synthetic request, and that is a security
    boundary rather than tidiness.

    ``chat``'s real tool list is ``build_read_tools(...) +
    build_calendar_tools(gate, ...)`` -- the ``propose_*`` surface. Binding it
    here would ship the calendar gate's schemas to the gateway, and driving
    the agent loop to ask the question would run a gate-bound tool loop from
    inside a request handler with no human in it.
    """

    def test_it_sends_one_synthetic_tool_and_no_user_data(
        self, lemonade, settings, db
    ):
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        bodies = _tool_bearing(lemonade)
        assert bodies, "nothing asked the deployment anything"
        for body in bodies:
            names = [
                (tool.get("function") or {}).get("name", "") for tool in body["tools"]
            ]
            assert not any(name.startswith("propose_") for name in names)
            assert len(body["tools"]) == 1
            assert all(
                message["role"] == "user" for message in body.get("messages") or []
            )

    def test_it_uses_langchain_s_tool_shape(self, lemonade, settings, db):
        """`{"type": "function", "function": {...}}`, not the legacy
        `functions` key -- otherwise the probe asks a question the chat path
        never asks."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        body = _tool_bearing(lemonade)[0]
        assert "functions" not in body
        assert body["tools"][0]["type"] == "function"
        assert "parameters" in body["tools"][0]["function"]

    def test_it_sends_the_candidate_spec_s_budget_parameter(
        self, lemonade, settings, db
    ):
        """Omit it and a #8-class 426 is indistinguishable from a tool-shape
        refusal, so the table would remediate the wrong quirk."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        body = _tool_bearing(lemonade)[0]
        assert "max_completion_tokens" in body
        assert "max_tokens" not in body

    def test_it_names_the_registry_name(self, lemonade, settings, db):
        """A bare model name never identifies an assignable model (#26)."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        assert _tool_bearing(lemonade)[0]["model"] == "amdoai.gpt-6-luna"


class TestWhenTheQuestionCannotBeAsked:
    """"Could not ask" and "the model refused" are different outcomes.

    ``reassign`` already draws this line for an empty catalogue:
    ``UpstreamError``, not ``AssignmentRejected``, because telling the user
    the model is bad would send them off to pick a different one, which cannot
    help. A probe that times out is the same situation.
    """

    def test_a_transport_failure_is_not_a_rejected_model(
        self, monkeypatch, lemonade, settings, db
    ):
        from chief_of_staff.errors import UpstreamError

        original = lemonade.post

        def flaky(url: str, *, json: dict[str, Any] | None = None, **kw: Any):
            if url.endswith("/chat/completions") and (json or {}).get("tools"):
                raise httpx.ConnectTimeout("probe timed out")
            return original(url, json=json, **kw)

        monkeypatch.setattr(httpx, "post", flaky)
        before = settings.assignments[Tag.CHAT]

        with pytest.raises(UpstreamError):
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-6-luna")
        assert settings.assignments[Tag.CHAT] == before
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_timeout_is_a_rejection_not_an_acceptance(
        self, monkeypatch, lemonade, settings, db
    ):
        """Stated separately because the tempting shortcut -- treat an
        unanswered probe as "nothing needed" -- stores an unconfirmed
        assignment, which looks exactly like success and might not be one."""
        from chief_of_staff.errors import UpstreamError

        original = lemonade.post

        def flaky(url: str, *, json: dict[str, Any] | None = None, **kw: Any):
            if url.endswith("/chat/completions") and (json or {}).get("tools"):
                raise httpx.ReadTimeout("probe timed out")
            return original(url, json=json, **kw)

        monkeypatch.setattr(httpx, "post", flaky)
        with pytest.raises(UpstreamError):
            reassign(db, settings, BASE_URL, Tag.CHAT, "amdoai.gpt-5.4")
        assert settings.assignments[Tag.CHAT].model == DEFAULT_LOCAL_MODEL


class TestWhatIsNotProbed:
    """Two gates, each protecting against a different silent harm."""

    def test_a_tag_that_sends_no_tools_is_never_probed(
        self, lemonade, settings, db
    ):
        """`rank` and `summarize` send no tools and do want reasoning. A probe
        generalised across tags would write `reasoning_effort: "none"` onto
        their specs and silently disable it -- the exact hazard #17 warns
        about."""
        reassign(db, settings, BASE_URL, Tag.RANK, "amdoai.gpt-6-luna")
        assert _tool_bearing(lemonade) == []
        assert settings.assignments[Tag.RANK].tool_params == {}

    def test_a_local_model_is_never_probed(self, lemonade, settings, db):
        """`max_loaded_models` is 1 per type slot, so probing local chat model
        B evicts loaded local chat model A -- and `reassign`'s rollback
        restores config only. Config restored, eviction not."""
        reassign(db, settings, BASE_URL, Tag.CHAT, "Qwen3-8B-GGUF")
        assert _tool_bearing(lemonade) == []


class TestChatRequestParameters:
    def test_fresh_local_chat_needs_no_gateway_parameters(self):
        from chief_of_staff.models.chat_model import build_chat_model

        fresh = ModelSettings()
        chat = build_chat_model(BASE_URL, fresh, Tag.CHAT)
        assert chat.model_name == DEFAULT_LOCAL_MODEL
        assert "reasoning_effort" not in (chat.extra_body or {})

    def test_configured_cloud_chat_sends_its_required_parameters(self, settings):
        from chief_of_staff.models.chat_model import build_chat_model

        settings.assignments[Tag.CHAT] = ModelSpec(
            provider=Provider.CLOUD, provider_name="example", model="chat",
            tool_params={"reasoning_effort": "none"},
        )
        chat = build_chat_model(BASE_URL, settings, Tag.CHAT)
        assert chat.model_name == "example.chat"
        assert (chat.extra_body or {})["reasoning_effort"] == "none"


# -- through the endpoint the UI actually calls -----------------------------


class TestOverHttp:
    """The same mechanism, driven the way the picker drives it.

    Every other test here calls ``reassign`` directly. This one goes through
    ``PUT /models/{tag}``, because the wiring between them is its own thing
    that can be wrong: the route has to hand the *request's* settings object
    to ``reassign`` -- not a fresh ``get_settings()`` -- or the process would
    change its mind and then keep serving from the object it did not touch.
    """

    TOKEN = "t" * 43

    @pytest.fixture
    def client(self, monkeypatch, lemonade, tmp_path, db):
        from fastapi.testclient import TestClient

        from chief_of_staff.api.app import create_app
        from chief_of_staff.api.deps import db_dep, settings_dep

        monkeypatch.setattr(
            "chief_of_staff.api.security.current_token", lambda: self.TOKEN
        )
        monkeypatch.setattr(
            "chief_of_staff.api.deps._lemonade_endpoint",
            lambda _: SimpleNamespace(base_url=BASE_URL),
        )
        settings = Settings(data_dir=tmp_path, api_port=8765)
        app = create_app(settings, with_scheduler=False)
        app.dependency_overrides[db_dep] = lambda: db
        app.dependency_overrides[settings_dep] = lambda: settings
        with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
            test_client.settings = settings  # type: ignore[attr-defined]
            yield test_client

    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.TOKEN}"}

    @pytest.mark.parametrize(
        ("initial_status", "diagnostic"),
        [
            pytest.param(
                {
                    "name": "amdoai",
                    "wire_format": "openai",
                    "models_discovered": 0,
                    "runtime_key_set": False,
                    "env_var_set": False,
                },
                "no runtime or environment key",
                id="keyless-zero-discovery",
            ),
            pytest.param(
                {
                    "name": "amdoai",
                    "wire_format": "openai",
                    "models_discovered": 0,
                    "runtime_key_set": True,
                    "env_var_set": False,
                },
                "registered key",
                id="key-present-zero-discovery",
            ),
            pytest.param(None, "no registration", id="absent-registration"),
        ],
    )
    def test_profile_retry_restores_the_original_verified_provider(
        self, client, lemonade, db, monkeypatch, initial_status, diagnostic
    ):
        """Two local jobs recover together when the original route discovers models."""
        from chief_of_staff.auth.secrets import SecretStore

        profile = client.settings.data_dir / "deployment.json"
        profile.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "connections": [
                        {
                            "id": "gateway",
                            "type": "gateway",
                            "label": "Example",
                            "authMethod": "api-key",
                            "endpoint": "https://llm-api.example.test/OpenAI",
                        }
                    ],
                }
            )
        )
        monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(profile))
        vault: dict[str, str] = {}
        monkeypatch.setattr(SecretStore, "get", lambda _self, key: vault.get(key))
        monkeypatch.setattr(
            SecretStore, "set", lambda _self, key, value: vault.__setitem__(key, value)
        )
        monkeypatch.setattr(SecretStore, "delete", lambda _self, key: vault.pop(key, None))

        gateway_db = connect(client.settings.db_path)
        migrate(gateway_db)
        repo = AccountRepo(gateway_db)
        spec = load_deployment().connections[0]
        original, sibling = repo.create(spec), repo.create(spec)
        for account, key in ((original, "synthetic-original"), (sibling, "synthetic-sibling")):
            account.store().set("gateway.key", key)
            repo.activate(account, account, key)

        target = "amdoai.gpt-5-nano"
        recovered = next(dict(row) for row in CATALOGUE if row["id"] == target)
        lemonade.catalogue = [
            row for row in lemonade.catalogue if row.get("cloud_provider") != "amdoai"
        ]
        statuses = [] if initial_status is None else [dict(initial_status)]
        plans = [[], [], [recovered]]
        installs: list[dict[str, Any]] = []
        get, post = lemonade.get, lemonade.post

        def gateway_get(url, **kwargs):
            if url.endswith("/api/v1/system-info"):
                return httpx.Response(
                    200, json={"cloud": {"providers": statuses}}, request=httpx.Request("GET", url)
                )
            return get(url, **kwargs)

        def gateway_post(url, *, json=None, **kwargs):
            if url.endswith("/api/v1/install"):
                body = dict(json or {})
                installs.append(body)
                rows = plans.pop(0)
                state = {
                    "name": body["provider"],
                    "wire_format": "openai",
                    "models_discovered": len(rows),
                    "runtime_key_set": True,
                    "env_var_set": False,
                }
                if statuses:
                    statuses[0].update(state)
                else:
                    statuses.append(state)
                lemonade.catalogue.extend(rows)
                return httpx.Response(
                    200,
                    json={
                        "provider": body["provider"],
                        "base_url": body["base_url"],
                        "models_discovered": len(rows),
                        "auth_state": {"runtime_key_set": True},
                    },
                    request=httpx.Request("POST", url),
                )
            return post(url, json=json, **kwargs)

        monkeypatch.setattr(httpx, "get", gateway_get)
        monkeypatch.setattr(httpx, "post", gateway_post)

        for index, tag in enumerate(("summarize", "chat")):
            response = client.put(f"/models/{tag}", json={"model": target}, headers=self.auth())
            assert response.status_code == 422
            expected = diagnostic if index == 0 else "registered key"
            assert expected in response.json()["detail"]
        assert all(
            client.settings.models.assignments[Tag(tag)].model == DEFAULT_LOCAL_MODEL
            for tag in ("summarize", "chat")
        )
        assert SettingsRepo(db).assignment_overrides() == {}
        assert [body["api_key"] for body in installs] == ["synthetic-original"] * 2

        for tag in ("summarize", "chat"):
            response = client.put(f"/models/{tag}", json={"model": target}, headers=self.auth())
            assert response.status_code == 200
        assert all(
            client.settings.models.assignments[Tag(tag)].provider_name == "amdoai"
            for tag in ("summarize", "chat")
        )
        assert [body["api_key"] for body in installs] == ["synthetic-original"] * 3

    @pytest.mark.parametrize(
        "metadata",
        [
            pytest.param({"cloud": {}}, id="providers-missing"),
            pytest.param(
                {
                    "cloud": {
                        "providers": [
                            {"name": "unrelated", "wire_format": "openai"},
                            {},
                        ]
                    }
                },
                id="provider-list-incomplete",
            ),
            pytest.param(
                {
                    "cloud": {
                        "providers": [
                            {
                                "name": "amdoai",
                                "wire_format": "openai",
                                "models_discovered": 0,
                            }
                        ]
                    }
                },
                id="key-state-missing",
            ),
        ],
    )
    def test_incomplete_provider_metadata_does_not_mutate_assignments(
        self, client, lemonade, db, monkeypatch, metadata
    ):
        """An incomplete provider response is not evidence that a route can be repaired."""
        target = "amdoai.gpt-5-nano"
        lemonade.catalogue = [
            row for row in lemonade.catalogue if row.get("cloud_provider") != "amdoai"
        ]
        get = lemonade.get

        def incomplete_get(url, **kwargs):
            if url.endswith("/api/v1/system-info"):
                return httpx.Response(200, json=metadata, request=httpx.Request("GET", url))
            return get(url, **kwargs)

        monkeypatch.setattr(httpx, "get", incomplete_get)
        monkeypatch.setattr(
            "chief_of_staff.models.assignments.recover_provider",
            lambda *_args, **_kwargs: pytest.fail("incomplete metadata must not repair a provider"),
        )
        response = client.put("/models/rank", json={"model": target}, headers=self.auth())

        assert response.status_code == 502
        assert "provider status" in response.json()["detail"]
        assert client.settings.models.assignments[Tag.RANK].model == DEFAULT_LOCAL_MODEL
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_put_changes_the_target_and_says_so(self, client, lemonade, db):
        response = client.put(
            "/models/rank", json={"model": "amdoai.gpt-5-nano"}, headers=self.auth()
        )
        assert response.status_code == 200
        row = next(r for r in response.json()["assignments"] if r["tag"] == "rank")
        assert row["target"] == "amdoai.gpt-5-nano"

    def test_the_settings_the_rest_of_the_process_reads_moved_too(self, client):
        client.put(
            "/models/rank", json={"model": "amdoai.gpt-5-nano"}, headers=self.auth()
        )
        assert client.settings.models.assignments[Tag.RANK].model == "gpt-5-nano"

    def test_a_refused_model_changes_nothing_anywhere(self, client, lemonade, db):
        response = client.put(
            "/models/chat",
            json={"model": "amdgw.Claude-Sonnet-5"},
            headers=self.auth(),
        )
        assert response.status_code == 422
        assert client.settings.models.assignments[Tag.CHAT].model == DEFAULT_LOCAL_MODEL
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_model_that_cannot_serve_chat_is_refused_where_the_user_stands(
        self, client, lemonade, db
    ):
        """AC3, driven the way the picker drives it. `gpt-6-astra` passes
        every catalogue filter and still cannot serve a chat turn, so the
        refusal has to come from asking it."""
        response = client.put(
            "/models/chat", json={"model": "amdoai.gpt-6-astra"}, headers=self.auth()
        )
        assert response.status_code == 422
        assert client.settings.models.assignments[Tag.CHAT].model == DEFAULT_LOCAL_MODEL
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_model_that_can_serve_chat_still_goes_through(
        self, client, lemonade, db
    ):
        response = client.put(
            "/models/chat", json={"model": "amdoai.gpt-5.4"}, headers=self.auth()
        )
        assert response.status_code == 200
        assert client.settings.models.assignments[Tag.CHAT].model == "gpt-5.4"

    def test_the_available_list_offers_no_model_the_put_would_refuse(self, client):
        """The picker and the endpoint have to agree, or the UI shows options
        that fail when chosen."""
        body = client.get("/models", headers=self.auth()).json()
        offered = {row["model"] for row in body["available"]}
        assert "nomic-embed-text-v1-GGUF" not in offered
        assert "amdgw.Claude-Sonnet-5" not in offered
        assert "user.cos-router" not in offered
        assert {"Qwen3-8B-GGUF", "amdoai.gpt-6-sol", "instinct-coder.glm-5.2"} <= offered

    def test_a_put_marks_the_row_overridden(self, client):
        client.put(
            "/models/rank", json={"model": "amdoai.gpt-5-nano"}, headers=self.auth()
        )
        body = client.get("/models", headers=self.auth()).json()
        rows = {r["tag"]: r for r in body["assignments"]}
        assert rows["rank"]["overridden"] is True
        assert rows["chat"]["overridden"] is False

    def test_a_delete_hands_the_tag_back_to_the_build(self, client, db):
        client.put(
            "/models/rank", json={"model": "amdoai.gpt-5-nano"}, headers=self.auth()
        )
        response = client.delete("/models/rank", headers=self.auth())
        assert response.status_code == 200
        row = next(r for r in response.json()["assignments"] if r["tag"] == "rank")
        assert row["target"] == DEFAULT_LOCAL_MODEL
        assert row["overridden"] is False
        assert client.settings.models.assignments[Tag.RANK].model == DEFAULT_LOCAL_MODEL
        assert SettingsRepo(db).assignment_overrides() == {}

    def test_a_delete_of_an_unknown_tag_is_refused(self, client):
        assert client.delete("/models/nope", headers=self.auth()).status_code == 422


def test_router_recovers_for_new_calls_without_replaying_a_completion(tmp_path, respx_mock):
    settings = Settings(data_dir=tmp_path)
    settings.lemonade.preferred_port = 38461
    settings.lemonade.attach_ports = [38462]
    settings.models.embedding_dim = 1
    old = "http://127.0.0.1:38461"
    new = "http://127.0.0.1:38462"
    old_health = respx_mock.get(f"{old}/api/v1/health").mock(side_effect=[
        httpx.Response(200, json={"version": "test"}), httpx.ConnectError("offline"),
    ])
    new_health = respx_mock.get(f"{new}/api/v1/health").respond(json={"version": "test"})
    dropped = respx_mock.post(f"{old}/api/v1/chat/completions").mock(
        side_effect=httpx.ReadError("response lost"),
    )
    replacement = respx_mock.post(f"{new}/api/v1/chat/completions").respond(json={
        "model": target_for(settings.models, Tag.SUMMARIZE),
        "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
    })
    embeddings = respx_mock.post(f"{new}/api/v1/embeddings").respond(json={
        "data": [{"index": 0, "embedding": [1.0]}],
    })
    router = ModelRouter(old, settings.models, settings_context=settings)

    with pytest.raises(UpstreamError):
        router.complete(Tag.SUMMARIZE, "synthetic ping")
    assert dropped.call_count == 1
    assert replacement.call_count == new_health.call_count == 0

    settings.models.assignments[Tag.RANK] = settings.models.assignments[Tag.RANK].model_copy(
        update={"host": old},
    )
    assert router.embed(["synthetic embedding"]) == [[1.0]]
    with pytest.raises(UpstreamError):
        router.complete(Tag.RANK, "synthetic explicit-host ping")
    router.complete(Tag.SUMMARIZE, "synthetic new request")

    assert dropped.call_count == old_health.call_count == 2
    assert replacement.call_count == embeddings.call_count == new_health.call_count == 1


# -- against the live server (read-only) ------------------------------------


@requires_lemonade
@pytest.mark.live_lemonade
def test_live_a_real_completion_reports_which_model_served_it():
    """The thing this feature is verified by, taken off a real call: a direct
    request naming the tag's assigned model reaches it, and the model named in
    the response confirms it rather than a trace having to."""
    settings = ModelSettings()
    completion = ModelRouter(LIVE_URL, settings).complete(
        Tag.EXTRACT, "Reply with the single word: pong", max_tokens=2048
    )
    assert completion.routed_correctly
    assert completion.route_to == target_for(settings, Tag.EXTRACT)
