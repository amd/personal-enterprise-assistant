# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The API contract, and the two ways it can rot.

Two people build against this boundary in parallel, so the schema is a
committed artifact rather than something regenerated on demand. These tests
are what make that artifact trustworthy.

``TestCommittedSchemaIsCurrent`` fails when the code and ``openapi.json``
disagree. That turns a contract change into a visible line in a pull request
-- which is the whole point, because the failure it replaces is silent: a
backend rename leaves TypeScript perfectly happy and breaks at runtime in the
other person's branch.

``TestEveryEndpointIsDocumented`` fails when a *new* route lands without a
response model. Without it the contract erodes one endpoint at a time, and
each individual omission looks harmless.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from chief_of_staff.api.app import create_app
from chief_of_staff.config import Settings

COMMITTED = Path(__file__).resolve().parents[1] / "openapi.json"
SCHEMA_D_TS = Path(__file__).resolve().parents[1] / "desktop" / "src" / "lib" / "schema.d.ts"

# Writes to a temp file and moves, rather than redirecting straight onto the
# committed one. The obvious `cos internal openapi > openapi.json` is a trap:
# `cos` is not on PATH in a worktree -- only `./.venv/Scripts/cos.exe` exists
# -- so the shell truncates the committed file to zero bytes *first*, then
# fails to find the command, and `&&` skips the `npm run gen` that would have
# told you. This string is what the failure below tells people to run, so a
# destructive one here means following the error message causes the damage.
REFRESH = (
    "./.venv/Scripts/cos.exe internal openapi > openapi.json.new "
    "&& mv openapi.json.new openapi.json "
    "&& (cd desktop && npm run gen)"
)

# Streams, not JSON documents. `/events` is server-sent events and `/health`
# is deliberately reachable without a token; only the first is exempt from
# having a response model, and it is named rather than pattern-matched so a
# second undocumented route cannot hide behind a rule.
NO_RESPONSE_MODEL = {"/events", "/internal/shutdown"}


@pytest.fixture(scope="module")
def spec(tmp_path_factory):
    """The schema this code produces right now.

    A throwaway data_dir: generating the document must not touch the real
    database, and `create_app` would otherwise resolve the user's own paths.
    """
    settings = Settings(data_dir=tmp_path_factory.mktemp("openapi"))
    return create_app(settings, with_scheduler=False).openapi()


class TestCommittedSchemaIsCurrent:
    def test_the_file_exists(self):
        assert COMMITTED.exists(), f"openapi.json is missing. Run: {REFRESH}"

    def test_it_matches_the_code(self, spec):
        committed = json.loads(COMMITTED.read_text(encoding="utf-8"))
        if committed != spec:
            paths_now, paths_file = set(spec["paths"]), set(committed["paths"])
            schemas_now = set(spec["components"]["schemas"])
            schemas_file = set(committed["components"]["schemas"])
            detail = [
                "openapi.json is out of date.",
                f"  routes added:   {sorted(paths_now - paths_file) or 'none'}",
                f"  routes removed: {sorted(paths_file - paths_now) or 'none'}",
                f"  models added:   {sorted(schemas_now - schemas_file) or 'none'}",
                f"  models removed: {sorted(schemas_file - schemas_now) or 'none'}",
                "",
                "If the change was intended, refresh the contract and commit it:",
                f"  {REFRESH}",
            ]
            pytest.fail("\n".join(detail))

    def test_it_was_generated_from_this_checkout(self):
        """Catches a refresh run against the **wrong** checkout.

        ``test_it_matches_the_code`` compares the committed spec to whatever
        the importing interpreter produces, so if a `cos` or `python` from the
        main checkout generates the spec *and* then runs the suite, it
        compares main's app to main's spec and passes. With no CI in this
        repo, that is caught never.

        Naming a route this branch adds is the one assertion a spec generated
        from another checkout cannot satisfy.
        """
        committed = json.loads(COMMITTED.read_text(encoding="utf-8"))
        assert "/auth/status" in committed["paths"], (
            "openapi.json has no /auth routes, so it was generated from a "
            f"checkout without them. Regenerate from THIS worktree: {REFRESH}"
        )

    def test_the_typescript_types_were_regenerated_alongside(self):
        """`schema.d.ts` is generated from `openapi.json` by a *separate*
        command, and nothing checked that the second one was ever run --
        leaving the frontend compiling against a contract the backend no
        longer serves, which is exactly the silent rot this module exists to
        prevent."""
        generated = SCHEMA_D_TS.read_text(encoding="utf-8")
        missing = [
            path
            for path in (
                "/auth/status",
                "/auth/graph/start",
                "/auth/graph/health",
                "/auth/github",
                "/auth/jira",
            )
            if path not in generated
        ]
        assert not missing, (
            f"schema.d.ts is missing {missing}, so `npm run gen` was not run "
            f"after the last openapi.json refresh: {REFRESH}"
        )


def api_routes(app) -> list[APIRoute]:
    """Every APIRoute, including those inside included routers.

    This FastAPI version does not flatten `include_router` into `app.routes`:
    it stores a `_IncludedRouter` wrapper whose real routes hang off
    `original_router`. A naive `[r for r in app.routes if isinstance(r,
    APIRoute)]` therefore returns an empty list -- and an emptiness that makes
    the guard below pass while checking nothing at all, which is how it was
    first written here.
    """
    found: list[APIRoute] = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            found.append(route)
        inner = getattr(route, "original_router", None)
        if inner is not None:
            found.extend(api_routes(inner))
    return found


class TestEveryEndpointIsDocumented:
    @staticmethod
    def _routes(app):
        return api_routes(app)

    def test_the_collector_finds_routes_at_all(self, tmp_path):
        """Guards the guard. Every assertion below is satisfied by an empty
        list, so the collector silently returning nothing would turn this
        whole class into decoration."""
        app = create_app(Settings(data_dir=tmp_path), with_scheduler=False)
        assert len(self._routes(app)) >= 20

    def test_every_route_declares_a_response_model(self, tmp_path):
        app = create_app(Settings(data_dir=tmp_path), with_scheduler=False)
        undocumented = [
            r.path
            for r in self._routes(app)
            if r.response_model is None and r.status_code != 204 and r.path not in NO_RESPONSE_MODEL
        ]
        assert not undocumented, (
            f"These routes return an undocumented shape: {undocumented}. "
            "Add a model in api/schemas.py and pass response_model=, or add the "
            "path to NO_RESPONSE_MODEL if it is genuinely not JSON."
        )

    def test_no_response_is_a_bare_object(self, spec):
        """A schema of `{"type": "object"}` with no properties documents
        nothing. It is what every route said before this work, and it is what
        a route silently annotated `dict[str, Any]` would say again."""
        vague = []
        for path, item in spec["paths"].items():
            for method, op in item.items():
                if method not in ("get", "post", "put", "delete", "patch"):
                    continue
                content = op.get("responses", {}).get("200", {}).get("content", {})
                schema = content.get("application/json", {}).get("schema", {})
                if schema.get("additionalProperties") is True:
                    vague.append(f"{method.upper()} {path}")
        assert not vague, f"Responses documented only as 'an object': {vague}"

    def test_the_exemptions_are_real_routes(self, tmp_path):
        """A stale exemption would silently excuse a route that no longer
        exists, and stop excusing the one it was written for."""
        app = create_app(Settings(data_dir=tmp_path), with_scheduler=False)
        paths = {r.path for r in self._routes(app)}
        assert NO_RESPONSE_MODEL <= paths


class TestSchemaShape:
    def test_task_rows_are_narrower_than_the_table(self, spec):
        """`GET /tasks` used to send all 27 columns of `tasks`, so a migration
        changed the wire format. The contract is the fields the UI consumes;
        the rest are storage details.

        Pin the field count so widening the response requires a contract change.
        The review body and project association basis stay outside this response."""
        properties = spec["components"]["schemas"]["TaskRow"]["properties"]
        assert len(properties) == 25
        assert {"rank_baseline", "rank_penalty"} <= properties.keys()
        assert "agent_excluded" not in properties
        assert "handle" in properties
        assert "first_seen_at" in properties
        for leaked in (
            "evidence_hash", "created_run", "revision", "staleness_days", "project_basis",
        ):
            assert leaked not in properties

    def test_shared_shapes_are_referenced_not_inlined(self, spec):
        """ProposalPreview appears in three responses. Inlining it would let
        the copies drift, and would generate three TypeScript types where the
        UI expects one."""
        preview = spec["components"]["schemas"]["ProposalPreview"]
        assert preview["properties"].keys() >= {"action", "headline", "lines"}
        for model in ("Proposal", "ChatProposal", "ProposalCreated"):
            ref = spec["components"]["schemas"][model]["properties"]["preview"]
            assert "$ref" in json.dumps(ref)


class TestChatBodyCarriesTheSelectedTask:
    """``focus_task_key`` has to be optional on the wire, not merely optional
    in Python.

    FastAPI names the embedded-body model after the handler, so the chat body
    is ``Body_ask_chat_post``. If the field ever landed as required, every
    existing client -- `cos chat`, the CLI, any desktop build older than this
    change -- would start getting a 422 on a body that worked yesterday, and
    the only place that is visible before it ships is this document.
    """

    CHAT_BODY = "Body_ask_chat_post"

    def test_the_field_defaults_to_empty(self, spec):
        body = spec["components"]["schemas"][self.CHAT_BODY]
        assert body["properties"]["focus_task_key"]["default"] == ""

    def test_the_field_is_not_required(self, spec):
        body = spec["components"]["schemas"][self.CHAT_BODY]
        # Asserted present first: "not in required" is satisfied by a field
        # that does not exist, which would make this a test of nothing.
        assert "focus_task_key" in body["properties"]
        assert "focus_task_key" not in body.get("required", [])

    def test_the_typescript_types_know_about_it(self):
        """Same rot ``test_the_typescript_types_were_regenerated_alongside``
        guards, for the one field the desktop has to send."""
        generated = SCHEMA_D_TS.read_text(encoding="utf-8")
        assert "focus_task_key" in generated, (
            "schema.d.ts has no focus_task_key, so `npm run gen` was not run "
            f"after the last openapi.json refresh: {REFRESH}"
        )
