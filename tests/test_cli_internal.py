# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The one command allowed to print a secret.

``cos internal api-token`` exists so Tauri's Rust process can hand the API
token to the desktop shell without reimplementing Python's keyring on-disk
format in a second language. That only holds up if stdout is exactly the
token, byte for byte -- no trailing newline, no Rich styling codes, nothing a
naive ``String::trim`` on the Rust side might not catch.
"""

from __future__ import annotations

from typer.testing import CliRunner

from chief_of_staff.cli import app

runner = CliRunner()


class TestApiTokenCommand:
    def test_stdout_is_exactly_the_token(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "chief_of_staff.api.security.SecretStore",
            lambda: type(
                "FakeStore", (), {"ensure_random": staticmethod(lambda key, **kw: "x" * 43)}
            )(),
        )
        result = runner.invoke(app, ["internal", "api-token"])
        assert result.exit_code == 0
        assert result.output == "x" * 43

    def test_no_trailing_newline(self, monkeypatch):
        monkeypatch.setattr(
            "chief_of_staff.api.security.SecretStore",
            lambda: type(
                "FakeStore", (), {"ensure_random": staticmethod(lambda key, **kw: "token-value")}
            )(),
        )
        result = runner.invoke(app, ["internal", "api-token"])
        assert not result.output.endswith("\n")

    def test_a_second_call_returns_the_same_token(self, monkeypatch):
        """The command must be idempotent: Tauri may call it on every launch."""
        calls: list[str] = []

        def fake_store():
            def ensure_random(key, **kw):
                calls.append(key)
                return "stable-token"

            return type("FakeStore", (), {"ensure_random": staticmethod(ensure_random)})()

        monkeypatch.setattr("chief_of_staff.api.security.SecretStore", fake_store)
        first = runner.invoke(app, ["internal", "api-token"])
        second = runner.invoke(app, ["internal", "api-token"])
        assert first.output == second.output == "stable-token"


class TestWatchedFoldersCommand:
    """The allowlist the desktop shell checks a citation against.

    A link in an answer is composed by a model from text it read, so the path
    in it is untrusted. `reveal_document` refuses anything outside these
    folders -- which means a folder missing from this output is a document the
    user cannot open, and a folder wrongly present is a window onto somewhere
    they never pointed us.
    """

    def folders(self, tmp_path, monkeypatch, scopes):
        from chief_of_staff.storage.db import connect
        from chief_of_staff.storage.migrate import migrate
        from chief_of_staff.storage.scopes_repo import Scope, ScopesRepo

        conn = connect(tmp_path / "cos.db")
        migrate(conn)
        repo = ScopesRepo(conn)
        for kind, value, enabled in scopes:
            repo.add(Scope(source="files", kind=kind, value=value, enabled=enabled))
        monkeypatch.setattr("chief_of_staff.cli.get_connection", lambda path: conn, raising=False)
        monkeypatch.setattr("chief_of_staff.storage.db.get_connection", lambda path: conn)
        monkeypatch.setenv("COS_DATA_DIR", str(tmp_path))
        return runner.invoke(app, ["internal", "watched-folders"])

    def test_one_absolute_path_per_line(self, tmp_path, monkeypatch):
        result = self.folders(
            tmp_path,
            monkeypatch,
            [("folder", "C:\\A\\Projects", True), ("folder", "C:\\B\\Notes", True)],
        )
        assert result.exit_code == 0
        assert sorted(result.output.split()) == ["C:\\A\\Projects", "C:\\B\\Notes"]

    def test_a_disabled_folder_is_not_revealable(self, tmp_path, monkeypatch):
        """Turning a folder off in Settings has to stop its documents opening,
        not merely stop them being re-crawled. Otherwise "off" means something
        different in two places."""
        result = self.folders(
            tmp_path,
            monkeypatch,
            [("folder", "C:\\On", True), ("folder", "C:\\Off", False)],
        )
        assert result.output.split() == ["C:\\On"]

    def test_no_folders_prints_nothing(self, tmp_path, monkeypatch):
        """The safe default: nothing configured means nothing revealable,
        which must not come out as an error the shell might ignore."""
        result = self.folders(tmp_path, monkeypatch, [])
        assert result.exit_code == 0
        assert result.output.strip() == ""


class TestEveryCommandResolvesAtRuntime:
    """`--help` has to build, for every command, before anything is run.

    `cli.py` uses `from __future__ import annotations`, so every annotation is
    a string -- and Typer resolves a parameter's annotation at *runtime*, with
    `eval_str=True`, to decide how to parse the option. A type that is only
    imported under `TYPE_CHECKING` therefore passes mypy and then raises
    `NameError: name 'Path' is not defined` the moment the CLI is invoked.

    That is exactly what `cos lemonade bootstrap --from` did when it was
    added: strict mypy clean, every unit test green, and the command dead on
    first use. The unit tests exercised the `Bundle` method underneath it and
    never built the Typer app, so nothing noticed.
    """

    def test_the_whole_command_tree_builds(self):
        import typer.main

        # Resolves every parameter on every command and subcommand. Raises
        # whatever the CLI would raise on a real invocation.
        assert typer.main.get_command(app) is not None

    def test_help_works_for_commands_taking_a_path(self):
        """The specific shape that broke: an option annotated `Path | None`."""
        result = runner.invoke(app, ["lemonade", "bootstrap", "--help"])
        assert result.exit_code == 0, result.output
        assert "--from" in result.output
