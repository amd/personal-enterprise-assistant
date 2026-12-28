# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Command line surface.

Milestone 1 is the backend + CLI, so this is the primary way to drive the
application until the Tauri UI exists.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import __version__
from .config import get_settings


def _force_utf8() -> None:
    """Make the console speak UTF-8 before anything prints.

    Python picks cp1252 on a default Windows console, and a model writing
    ordinary prose emits curly quotes and em dashes constantly -- so a briefing
    arrives full of replacement characters, or raises UnicodeEncodeError
    mid-sentence. errors="replace" is the floor: mojibake is bad, a traceback
    where the answer should be is worse.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):  # a redirected or closed stream
                pass


_force_utf8()

# Heavy modules stay lazily imported inside the commands that need them -- `cos
# --help` should not pay for pywin32 or httpx. These names exist only so the
# return annotations above resolve for a type checker.
#
# `Path` is deliberately *not* among them, despite being only an annotation in
# most places. `from __future__ import annotations` makes every annotation a
# string, and Typer resolves a parameter's annotation at runtime with
# `eval_str=True` to decide how to parse the option -- so a `Path` option
# declared here fails at import with `NameError: name 'Path' is not defined`,
# long after mypy has said the file is fine. It is stdlib and already imported
# transitively, so hoisting it costs nothing of what this block is protecting.
if TYPE_CHECKING:
    import sqlite3

    from .agent.conversation import Conversation, Reply
    from .calendar.gate import CalendarGate
    from .calendar.proposals import Proposal
    from .config import Tag
    from .evals import Report, SeedSet
    from .models.lemonade import Bundle, LemonadeSupervisor
    from .models.router import ModelRouter
    from .readiness import Readiness
    from .storage.scopes_repo import ScopesRepo
    from .storage.tasks_repo import TasksRepo

app = typer.Typer(
    name="cos",
    help="Chief of Staff -- prepares your workday from email, calendar, Jira, GitHub and HN.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


@app.callback()
def _load_user_settings() -> None:
    """Apply the stored model assignments before any command reads them.

    One place rather than twenty-five ``get_settings()`` call sites, and it
    has to be all of them. ``cos lemonade policy --install`` generating a
    policy from the build's defaults would silently revert a model the user
    picked in the UI, and ``cos sync`` would then run the 7am pipeline on it
    -- both while reporting success, which is the same class of failure as
    not installing the policy at all.

    Free when there is nothing stored: one indexed lookup on a database that
    is skipped entirely if it does not exist yet.
    """
    from .models.assignments import hydrate_from_disk

    hydrate_from_disk(get_settings())


internal_app = typer.Typer(
    help="Machine-only commands for the desktop shell. Not for interactive use.",
    no_args_is_help=True,
)
app.add_typer(internal_app, name="internal")


@internal_app.command("install-backup")
def internal_install_backup() -> None:
    """Create a full pre-migration SQLite snapshot; failure stops setup."""
    from .installation import backup_database

    saved = backup_database(get_settings().db_path)
    message = f"Database backup: {saved}" if saved else "Fresh install; no database to back up."
    console.print(message)


@internal_app.command("api-token")
def internal_api_token() -> None:
    """Print the API token to stdout, for the desktop shell to capture at startup.

    This is the one place in the application that deliberately prints a
    secret -- the `never print one, not even a prefix` rule elsewhere is about
    a human reading a terminal. Nothing here is meant for a human: the Tauri
    process spawns this command, reads stdout directly, and holds the result
    only in memory, the same pattern `git credential fill` uses to hand a
    password to git itself rather than to the person typing the command.

    Reusing the CLI here rather than having Tauri's Rust side read Windows
    Credential Manager directly means there is exactly one place that knows
    keyring's on-disk format, in this application's own language, tested
    against the running build -- not a second implementation in Rust that has
    to keep guessing at a Python library's undocumented internal key naming.
    """
    from .api.security import ensure_token

    # No console.print: that goes through Rich, which may add styling bytes
    # or wrap the line. This is a raw stdout write, meant to be read back
    # byte-for-byte.
    print(ensure_token(), end="")


@internal_app.command("shutdown-backend")
def internal_shutdown_backend() -> None:
    """Request graceful shutdown of the local service on the configured port."""
    import httpx

    from .api.security import current_token

    token = current_token()
    port = get_settings().api_port
    try:
        response = httpx.post(
            f"http://127.0.0.1:{port}/internal/shutdown",
            headers={"Authorization": f"Bearer {token}"},
            timeout=3,
            trust_env=False,
        )
    except httpx.HTTPError:
        typer.echo("Could not reach the Chief of Staff backend.", err=True)
        raise typer.Exit(1) from None
    if response.status_code != 202:
        typer.echo(
            f"The Chief of Staff backend refused to stop (HTTP {response.status_code}).",
            err=True,
        )
        raise typer.Exit(1)


@internal_app.command("watched-folders")
def internal_watched_folders() -> None:
    """Print the enabled document folders, one absolute path per line.

    The allowlist the desktop shell checks a citation against before revealing
    it in the file manager. Answers can cite a deck now, and the link in an
    answer is composed by a *model* from text it read -- a mail body, a Jira
    description, a document somebody else wrote. So the path in a citation is
    not trusted input, and the shell must be able to tell a real indexed
    document from a hallucinated or injected path before acting on it.

    Printed rather than served over HTTP for the same reason as
    ``api-token``: one implementation, in the language that owns the schema,
    rather than a second reading of the scopes table in Rust. The shell caches
    the result for the life of the process -- a folder added in Settings is
    revealable after the next restart, which is the right trade for a list
    that changes about once a year.

    Nothing secret here: these are paths the user typed into Settings
    themselves. Empty output is the correct answer when no folder is
    configured, and it means nothing is revealable, which is the safe default.
    """
    from .storage.db import get_connection
    from .storage.scopes_repo import ScopesRepo

    settings = get_settings()
    settings.ensure_dirs()
    repo = ScopesRepo(get_connection(settings.db_path))
    for scope in repo.list("files", enabled_only=True):
        if scope.kind == "folder" and scope.value.strip():
            print(scope.value.strip())


@internal_app.command("openapi")
def internal_openapi() -> None:
    """Print the OpenAPI schema to stdout.

    The schema is the contract between this service and the desktop app, and
    it is committed at the repo root so that changing it is a reviewable diff
    rather than a silent event in someone else's branch.

        cos internal openapi > openapi.json
        cd desktop && npm run gen

    Built with the scheduler disabled: generating a document must not start
    background jobs, and `create_app` would otherwise begin a 7am timer and a
    wake check inside a command that only prints text.
    """
    import json

    from .api.app import create_app

    spec = create_app(get_settings(), with_scheduler=False).openapi()
    # sort_keys so the committed file has a stable byte order and a real
    # change shows up as a small diff rather than a reshuffle.
    print(json.dumps(spec, indent=2, sort_keys=True))


db_app = typer.Typer(help="Database maintenance.", no_args_is_help=True)
app.add_typer(db_app, name="db")

backup_app = typer.Typer(
    help="Back up and restore what you wrote: projects and tasks you moved by hand.",
    no_args_is_help=True,
)
app.add_typer(backup_app, name="backup")

lemonade_app = typer.Typer(help="Embedded Lemonade sidecar.", no_args_is_help=True)
app.add_typer(lemonade_app, name="lemonade")

auth_app = typer.Typer(help="Connect accounts.", no_args_is_help=True)
app.add_typer(auth_app, name="auth")

scopes_app = typer.Typer(
    help="Choose what each source watches: repos, projects, chats, topics.",
    no_args_is_help=True,
)
app.add_typer(scopes_app, name="scopes")


def _bundle_root() -> Path:
    """Delegated, not recomputed.

    This used to compute the same path from `cli.__file__` with a different
    parent depth. The two agreed in a checkout and agreed in a wheel, which is
    why it survived -- but `api/paths.py` exists precisely so there is one
    answer, and keeping a second one here meant a change to the packaged
    location would have moved the API's bundle and not the CLI's.
    """
    from .api.paths import bundle_root

    return bundle_root()


def _bundle() -> Bundle:
    """The staged bundle, pointed at whatever distribution config names.

    One helper rather than `Bundle(_bundle_root())` at each call site: the
    source is the part that is easy to omit, and omitting it silently falls
    back to the public release -- which is the exact failure this is for.
    """
    from .models.lemonade import Bundle, BundleSource

    settings = get_settings()
    return Bundle(_bundle_root(), BundleSource.from_settings(settings.lemonade))


def _supervisor() -> LemonadeSupervisor:
    from .auth.secrets import SecretStore
    from .models.lemonade import LemonadeSupervisor

    settings = get_settings()
    api_key = SecretStore().ensure_random("lemonade.api_key")
    return LemonadeSupervisor(
        _bundle(),
        api_key=api_key,
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
        startup_timeout_s=settings.lemonade.startup_timeout_s,
    )


def _lemonade_cli(bundle: Bundle, port: int | None) -> list[str]:
    """The bundled CLI's argv prefix, carrying the key the server requires.

    ``lemonade.exe`` is an HTTP client for the server, so it is subject to the
    server's authentication like any other client -- and ``cos serve`` spawns
    ``lemond`` *with* a key (``sidecar.build_supervisor``). Without
    ``--api-key`` every one of these calls comes back ``Forbidden by the
    server. Did you set the API key?``, which reads like a gateway problem and
    is not one.

    This went unnoticed because nothing ever ran these against a live
    Lemonade: the installer ran them before anything started one, so they
    failed earlier and more loudly with "No reachable Lemonade". Starting the
    service first is what exposed it.

    The key is the same ``SecretStore`` entry ``_supervisor`` passes to the
    server, so the two cannot disagree. ``ensure_random`` rather than ``get``
    for that reason -- it is the one call that defines the value.

    ``port`` is ``int | None`` because ``LemonadeStatus`` declares it so. It is
    never ``None`` for a status ``find_existing`` returned, which is the only
    kind any caller here has -- but the previous code spelled this
    ``str(existing.port)``, which would have sent the literal string ``None``
    as a port rather than failing. Omitting the flag is the honest version of
    "we do not know the port".
    """
    from .auth.secrets import SecretStore

    argv = [str(bundle.cli)]
    if port is not None:
        argv += ["--port", str(port)]
    argv += ["--api-key", SecretStore().ensure_random("lemonade.api_key")]
    return argv


@app.command()
def version() -> None:
    """Print the version."""
    console.print(f"chief-of-staff {__version__}")


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply pending schema migrations."""
    from .storage.db import get_connection
    from .storage.migrate import migrate

    settings = get_settings()
    settings.ensure_dirs()
    conn = get_connection(settings.db_path)
    applied = migrate(conn)
    if not applied:
        console.print("[green]Schema is up to date.[/green]")
        return
    for m in applied:
        console.print(f"  applied [cyan]{m.version:03d}[/cyan] {m.name}")
    console.print(f"[green]Applied {len(applied)} migration(s).[/green]")


@db_app.command("status")
def db_status() -> None:
    """Show applied and pending migrations."""
    from .storage.db import get_connection
    from .storage.migrate import applied_versions, discover

    settings = get_settings()
    conn = get_connection(settings.db_path)
    done = applied_versions(conn)

    table = Table("version", "name", "state", title=str(settings.db_path))
    for m in discover():
        state = "[green]applied[/green]" if m.version in done else "[yellow]pending[/yellow]"
        table.add_row(f"{m.version:03d}", m.name, state)
    console.print(table)


@backup_app.command("create")
def backup_create(
    from_version: str = typer.Option(
        "", "--from-version", help="The version being replaced, recorded in the file."
    ),
    reason: str = typer.Option("manual", "--reason", help="Why, recorded in the file."),
) -> None:
    """Write projects and manual moves to <data dir>/backup, without changing the database.

    Run by install.ps1 on every update, before migrations. A missing database,
    or one with nothing you wrote in it yet, is not an error.
    """
    from .storage.db import connect
    from .storage.user_backup import (
        backup_dir,
        is_empty,
        take_snapshot,
        user_project_count,
        write_snapshot,
    )

    settings = get_settings()
    path = settings.db_path
    if not path.exists():
        console.print(f"No database at {path} yet; nothing to back up.")
        return
    conn = connect(path)
    try:
        snapshot = take_snapshot(conn, db_path=path, from_version=from_version, reason=reason)
    finally:
        conn.close()
    if is_empty(snapshot):
        console.print("Nothing to back up: no projects of your own and no tasks moved by hand.")
        return
    out = write_snapshot(snapshot, backup_dir(settings.data_dir))
    console.print(
        f"[green]Backed up {user_project_count(snapshot)} project(s) and "
        f"{len(snapshot['moves'])} manual move(s)[/green] to {out}"
    )


@backup_app.command("list")
def backup_list() -> None:
    """List backups in <data dir>/backup, oldest first."""
    from .storage.user_backup import backup_dir, list_backups, read_snapshot, user_project_count

    directory = backup_dir(get_settings().data_dir)
    found = list_backups(directory)
    if not found:
        console.print(f"No backups in {directory}.")
        return
    table = Table("file", "projects", "moves", "from", title=str(directory))
    for path in found:
        try:
            data = read_snapshot(path)
        except (OSError, ValueError):
            table.add_row(path.name, "?", "?", "unreadable")
            continue
        table.add_row(
            path.name,
            str(user_project_count(data)),
            str(len(data.get("moves", []))),
            str(data.get("from_version") or "-"),
        )
    console.print(table)


@backup_app.command("restore")
def backup_restore(
    file: Path | None = typer.Argument(None, help="Backup to restore (default: the newest)."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report what would change; change nothing."
    ),
) -> None:
    """Put projects and manual moves back from a backup. Safe to repeat.

    Close the app first. Right after a fresh database there are no tasks yet:
    restore, run a sync, then restore again to put manual moves back.
    """
    from .storage.db import connect
    from .storage.migrate import migrate
    from .storage.user_backup import backup_dir, list_backups, read_snapshot, restore_snapshot

    settings = get_settings()
    source = file
    if source is None:
        found = list_backups(backup_dir(settings.data_dir))
        source = found[-1] if found else None
    if source is None or not source.exists():
        console.print(f"[red]No backup found[/red] (looked in {backup_dir(settings.data_dir)}).")
        raise typer.Exit(1)
    snapshot = read_snapshot(source)
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    try:
        # Restore writes columns the newest schema has; an older or brand-new
        # database is brought up to date first, exactly as the app would.
        migrate(conn)
        report = restore_snapshot(conn, snapshot, dry_run=dry_run)
    finally:
        conn.close()

    console.print(f"{'Would restore' if dry_run else 'Restored'} from {source}")
    console.print(f"  projects created: {', '.join(report.created) or 'none'}")
    console.print(f"  projects updated: {', '.join(report.updated) or 'none'}")
    for skipped in report.skipped:
        console.print(f"  [yellow]project skipped:[/yellow] {skipped}")
    console.print(
        f"  manual moves: {report.moves_restored} restored, {report.moves_unchanged} already "
        f"in place, {report.moves_missing_task} task(s) not found"
    )
    if report.moves_missing_task:
        console.print("  Tasks not found yet: run a sync, then restore again.")


@lemonade_app.command("bootstrap")
def lemonade_bootstrap(
    force: bool = typer.Option(False, "--force", help="Re-download even if already staged."),
    from_archive: Path | None = typer.Option(
        None,
        "--from",
        help="Stage this local zip instead of downloading. Used by the packaged install.",
    ),
) -> None:
    """Download and stage the embeddable Lemonade bundle."""
    from .errors import ConfigError

    bundle = _bundle()
    if bundle.is_staged() and not force:
        console.print(f"[green]Already staged[/green] at {bundle.root} -- use --force to refresh.")
        return

    try:
        if from_archive is not None:
            console.print(f"Staging Lemonade into {bundle.root} ...")
            console.print(f"  from {from_archive}")
            bundle.stage_from(from_archive, force=force)
        else:
            # Say where it is coming from, not just which version. A patched
            # build and the public release of the same version are different
            # artifacts, and which one is staged decides whether `/usage` has
            # per-model telemetry.
            console.print(f"Staging Lemonade {bundle.source.version} into {bundle.root} ...")
            console.print(f"  from {bundle.source.url}")
            bundle.stage(force=force)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    size = sum(f.stat().st_size for f in bundle.root.rglob("*") if f.is_file())
    console.print(f"[green]Staged.[/green] lemond at {bundle.lemond} ({size / 1e6:.1f} MB total)")


@lemonade_app.command("status")
def lemonade_status(
    wait: int = typer.Option(
        0,
        "--wait",
        help="Seconds to wait for a usable Lemonade. Exits non-zero if none appears.",
    ),
) -> None:
    """Show whether a Lemonade is reachable, and whether it is ours.

    ``--wait`` exists for ``install.ps1``. The installer starts the service and
    then runs the steps that register things *with* Lemonade -- and the service
    brings Lemonade up on a background thread that can take two minutes
    (``sidecar.py``), so without a wait every one of those steps runs against
    nothing and warns. There was no primitive to wait on: this command printed a
    table and exited 0 whatever it found, so a caller could only have parsed
    Rich's output. The exit code is the whole point, which is why the default of
    ``0`` keeps today's behaviour -- and today's exit code -- exactly.
    """
    bundle = _bundle()
    supervisor = _supervisor()

    if wait > 0:
        import time

        deadline = time.monotonic() + wait
        while True:
            found = supervisor.find_existing()
            # `base_url` rather than the status being non-None: an instance
            # that answered "unauthorized" is ATTACHED with no base_url, and
            # nothing can be registered against an address we do not have.
            if found is not None and found.base_url:
                break
            if time.monotonic() >= deadline:
                console.print(
                    f"[yellow]No usable Lemonade after {wait}s.[/yellow] "
                    "Start one with `cos serve`."
                )
                raise typer.Exit(1)
            time.sleep(2)

    table = Table("field", "value", title="lemonade")
    table.add_row("bundle", str(bundle.root))
    table.add_row("staged", "[green]yes[/green]" if bundle.is_staged() else "[red]no[/red]")
    table.add_row("source", bundle.source.url)

    existing = supervisor.find_existing()
    if existing is None:
        table.add_row("running", "[yellow]none found[/yellow]")
    else:
        table.add_row("running", f"{existing.mode.value} on port {existing.port}")
        table.add_row("version", existing.version or "unknown")
        table.add_row("note", existing.detail)
    console.print(table)


@lemonade_app.command("embed-setup")
def lemonade_embed_setup() -> None:
    """Let the embedding model accept a full-size chunk.

    llama-server's *physical batch* is 512 tokens by default and the limit is
    per input, not per request (hard constraint #22), so one long mail fails a
    batch of one exactly as it fails a batch of thirty-two. `nomic-embed-text`
    itself reports `context_length: 8192` -- the model was never the wall, and
    swapping it for a longer-context one from HuggingFace would change nothing.

    Raising the batch per model moves the wall to the 2048-token context
    window, which fits the 4,000-character chunks the indexer sends. Per model
    rather than the global `llamacpp.args`, which would also apply to the chat
    and extraction models, where a larger batch buys nothing and costs memory.

    Run once: `--save-options` persists in Lemonade's own config, so unlike
    `cos lemonade provider` this survives a restart. Without it, indexing still
    *succeeds* -- it halves every over-long input and quietly rebuilds the
    index at a third of the coverage -- which is why `cos doctor` checks it.
    """
    import subprocess

    from .search import embedder_for
    from .search.indexer import EMBED_BATCH, EMBED_CHARS, capacity_error

    settings = get_settings()
    bundle = _bundle()
    existing = _supervisor().find_existing()
    if existing is None or not existing.base_url:
        console.print("[red]No reachable Lemonade.[/red] Start one first.")
        raise typer.Exit(1)
    if not bundle.cli.exists():
        console.print(f"[red]No Lemonade CLI at {bundle.cli}.[/red] Run `cos lemonade bootstrap`.")
        raise typer.Exit(1)

    model = settings.models.embedding_model
    args = [
        *_lemonade_cli(bundle, existing.port),
        "load",
        model,
        "--llamacpp-args",
        f"-b {EMBED_BATCH} -ub {EMBED_BATCH}",
        "--save-options",
    ]
    console.print(f"Loading [cyan]{model}[/cyan] with a {EMBED_BATCH}-token batch...")
    # The CLI is an HTTP client for the server, not a second server, so this
    # works against a Lemonade we merely attached to (constraint #21) as well
    # as one we spawned.
    result = subprocess.run(  # noqa: S603 -- fixed argv from config, no shell
        args, capture_output=True, text=True, timeout=300
    )
    if result.returncode != 0:
        console.print(f"[red]lemonade load failed:[/red] {(result.stderr or result.stdout)[:400]}")
        raise typer.Exit(1)

    # Evidence, not optimism: a successful load says the options were accepted,
    # not that a real chunk fits. Only an actual embedding call says that.
    embed, _ = embedder_for(settings, existing.base_url)
    reason = capacity_error(embed)
    if reason:
        console.print(f"[red]Still cannot embed a {EMBED_CHARS}-char chunk:[/red] {reason[:300]}")
        raise typer.Exit(1)
    console.print(f"[green]OK[/green] -- {model} embeds a full {EMBED_CHARS}-char chunk.")
    console.print("[dim]Re-run `cos index build` to pick up the extra coverage.[/dim]")


@lemonade_app.command("provider")
def lemonade_provider() -> None:
    """Register the cloud gateway with Lemonade and hand every provider its stored key.

    Needed more than once. The registration persists in Lemonade's config, but
    the API key lives in `lemond` process memory and is cleared when it
    restarts -- so a Lemonade we attached to rather than spawned needs this run
    again before any cloud tag can be served.

    Covers every provider `onboarding_providers` lists, not just the default --
    this used to stop after the first, which left a tag assigned to a second
    provider (`summarize` -> `amdonprem`) permanently unreachable on any
    machine that was not the one that provider was first installed on by
    hand.
    """
    from .auth.secrets import SecretStore
    from .models.provider import assert_providers, key_store_name, migrate_key_names

    settings = get_settings()
    existing = _supervisor().find_existing()
    if existing is None or not existing.base_url:
        console.print("[red]No reachable Lemonade.[/red] Start one first.")
        raise typer.Exit(1)

    store = SecretStore()
    for moved in migrate_key_names(store, settings):
        console.print(f"[dim]Moved the stored key to {moved}.[/dim]")

    failed = False
    outcomes = assert_providers(
        existing.base_url, settings, store, lemonade_key=store.get("lemonade.api_key")
    )

    for outcome in outcomes:
        provider, resolved = outcome.provider, outcome.resolved
        if not outcome.attempted:
            # Genuinely nothing configured -- no variable and no stored key.
            # It used to also fire for a provider that simply had no entry of
            # its own while sharing one with the default, which is what sent
            # people to re-paste a key that was already there.
            console.print(
                f"[yellow]No key for {provider}.[/yellow] Run "
                "[cyan]cos auth gateway[/cyan] to store one at "
                f"[cyan]{key_store_name(provider)}[/cyan], or set "
                f"[cyan]{resolved.env_var}[/cyan] in the environment Lemonade "
                "runs in."
            )
            failed = True
            continue

        if outcome.error:
            console.print(f"[red]{outcome.error}[/red]")
            failed = True
            continue

        result = outcome.registration
        if result is None:  # pragma: no cover - attempted and no error
            continue
        if result.warning:
            console.print(f"[yellow]{result.warning}[/yellow]")
        if result.usable:
            console.print(f"[green]{result.describe()}[/green]")
            if not result.survives_restart:
                # Working now, gone on the next `lemond` restart, and we would
                # have nothing to re-send. Worth saying while it still works.
                console.print(
                    f"[yellow]That key for {provider!r} is only in Lemonade's "
                    "memory and will be lost when it restarts.[/yellow] Store "
                    "one with [cyan]cos auth gateway[/cyan] so this command "
                    "can re-assert it."
                )
            continue
        # Registered but serving nothing is the failure that looks like success.
        console.print(f"[red]{result.describe()}[/red]")
        failed = True

    if failed:
        raise typer.Exit(1)


@lemonade_app.command("policy")
def lemonade_policy() -> None:
    """Show the task->model table and confirm each tag is actually callable.

    There used to be `--write`/`--install`/`--validate` here, because a
    model's assignment lived in config and a separate Lemonade *policy* that
    had to be generated, installed and read back before it took effect (hard
    constraint #16) -- and the install step routinely took over a minute for
    a large model, well past what anyone had thought to time it out at.

    Every call now names its model directly (`models/router.py`), so there is
    nothing to write, install or validate: config *is* the dispatch target.
    What is still worth doing is confirming the catalogue agrees -- the same
    check `cos doctor`'s `model assignments` row runs.
    """
    from .config import Tag
    from .models.catalogue import available_models, target_for

    settings = get_settings()
    supervisor = _supervisor()
    existing = supervisor.find_existing()

    table = Table("tag", "model", "host", title="task assignments")
    for tag in Tag:
        host = settings.models.assignments[tag].host
        table.add_row(tag.value, target_for(settings.models, tag), host or "local")
    if settings.models.embedding_host:
        table.add_row(
            "(embedding)", settings.models.embedding_model, settings.models.embedding_host
        )
    console.print(table)

    if existing is None or not existing.base_url:
        console.print("[yellow]No reachable Lemonade -- cannot confirm dispatchability.[/yellow]")
        raise typer.Exit(1)

    from .auth.secrets import SecretStore

    catalogue = {
        entry.name
        for entry in available_models(
            existing.base_url, api_key=SecretStore().get("lemonade.api_key")
        )
    }
    # A tag with a host override is served by a Lemonade whose catalogue this
    # machine cannot see -- the local catalogue above has no way to confirm or
    # deny it, so checking it here would just be a wrong answer with high
    # confidence. Skipped rather than guessed.
    local_tags = [tag for tag in Tag if not settings.models.assignments[tag].host]
    missing = [
        tag.value for tag in local_tags if target_for(settings.models, tag) not in catalogue
    ]
    if missing:
        console.print(f"[red]Not in the catalogue: {', '.join(missing)}.[/red]")
        raise typer.Exit(1)
    remoted = [tag.value for tag in Tag if tag not in local_tags]
    if remoted:
        console.print(
            f"[green]Every local tag's model is in the catalogue and dispatchable.[/green] "
            f"[yellow]Not checked (remoted): {', '.join(remoted)}.[/yellow]"
        )
    else:
        console.print("[green]Every tag's model is in the catalogue and dispatchable.[/green]")


@lemonade_app.command("capacity-setup")
def lemonade_capacity_setup(
    loaded_models: int = typer.Option(
        3, "--loaded-models", help="How many local models Lemonade keeps resident at once."
    ),
) -> None:
    """Let more than one local model stay loaded at the same time.

    `max_loaded_models` bounds concurrently loaded models *per type* (hard
    constraint #23) and the shipped server default is 1. That is invisible
    until a second local tag is assigned a model different from the first --
    classify and extract share one today, so nothing has needed this yet, but
    assigning a local model to chat alongside them would evict and reload on
    every switch between a sync stage and a chat turn.

    Global, not per-model like `cos lemonade embed-setup` -- and unlike that
    command, this takes effect immediately on the running server (verified:
    `lemonade status` reported the new ceiling with no restart), and persists
    in Lemonade's own config, so it survives one.
    """
    import subprocess

    bundle = _bundle()
    existing = _supervisor().find_existing()
    if existing is None or not existing.base_url:
        console.print("[red]No reachable Lemonade.[/red] Start one first.")
        raise typer.Exit(1)
    if not bundle.cli.exists():
        console.print(f"[red]No Lemonade CLI at {bundle.cli}.[/red] Run `cos lemonade bootstrap`.")
        raise typer.Exit(1)

    args = [
        *_lemonade_cli(bundle, existing.port),
        "config",
        "set",
        f"max_loaded_models={loaded_models}",
    ]
    result = subprocess.run(  # noqa: S603 -- fixed argv from config, no shell
        args, capture_output=True, text=True, timeout=60
    )
    if result.returncode != 0:
        console.print(f"[red]Could not set it:[/red] {(result.stderr or result.stdout)[:300]}")
        raise typer.Exit(1)
    console.print(f"[green]OK[/green] -- max_loaded_models is now {loaded_models}.")


@lemonade_app.command("context-setup")
def lemonade_context_setup(
    ctx_size: int = typer.Option(
        0, "--ctx-size", help="Context window to load with. Defaults to config.chat_context_size."
    ),
) -> None:
    """Load the chat tag's local model with a real context window.

    llama.cpp's shipped default is 4096, and a multi-round tool-calling
    conversation blows past it fast -- a 5,616-token prompt is nothing unusual
    once a couple of tool results are in the transcript. The failure is a
    loud `400` naming the overflow (`request (N tokens) exceeds the available
    context size`), which is at least honest, but it means every local chat
    assignment needs this run once before a real conversation can survive
    more than a turn or two.

    Unlike `cos lemonade embed-setup`'s 2048-token ceiling, this is not a
    model limit -- local chat models report a much larger `max_context_window`
    (262144 measured on Qwen3.6-35B-A3B-MTP-GGUF) -- it is just the
    conservative default nothing had asked to raise. `--ctx-size` genuinely
    takes effect here, confirmed by `lemonade status` reporting the new size
    and a 5,616-token request succeeding afterward where it 400'd before.

    Only touches the model currently on `chat`, and only if it is local:
    a cloud tag's context is the gateway's problem, and this command has
    nothing to do when there is no local model loaded for it to size.
    """
    from .config import Provider, Tag

    settings = get_settings()
    spec = settings.models.assignments[Tag.CHAT]
    if spec.provider is not Provider.LEMONADE:
        console.print(
            f"[dim]chat is on {spec.model!r} (cloud) -- nothing to size here.[/dim]"
        )
        return

    import subprocess

    size = ctx_size or settings.lemonade.chat_context_size
    bundle = _bundle()
    existing = _supervisor().find_existing()
    if existing is None or not existing.base_url:
        console.print("[red]No reachable Lemonade.[/red] Start one first.")
        raise typer.Exit(1)
    if not bundle.cli.exists():
        console.print(f"[red]No Lemonade CLI at {bundle.cli}.[/red] Run `cos lemonade bootstrap`.")
        raise typer.Exit(1)

    args = [
        *_lemonade_cli(bundle, existing.port),
        "load",
        spec.model,
        "--ctx-size",
        str(size),
        "--save-options",
    ]
    console.print(f"Loading [cyan]{spec.model}[/cyan] with a {size}-token context...")
    result = subprocess.run(  # noqa: S603 -- fixed argv from config, no shell
        args, capture_output=True, text=True, timeout=300
    )
    if result.returncode != 0:
        console.print(f"[red]Could not set it:[/red] {(result.stderr or result.stdout)[:300]}")
        raise typer.Exit(1)
    console.print(f"[green]OK[/green] -- {spec.model} is loaded with a {size}-token context.")


@auth_app.command("graph")
def auth_graph(
    finish: bool = typer.Option(
        False, "--finish", help="Resume a sign-in you have already completed in the browser."
    ),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Block until sign-in completes."),
) -> None:
    """Sign in to Microsoft Graph (mail, calendar, people) by device code."""
    from .auth.graph_auth import GraphAuth
    from .errors import AuthError

    auth = GraphAuth()

    if not finish:
        if auth.is_authenticated():
            console.print("[green]Already signed in.[/green] Use `cos auth signout` to replace it.")
            return
        code = auth.start()
        console.print()
        console.print(f"  1. Open:  [bold cyan]{code.verification_url}[/bold cyan]")
        console.print(f"  2. Enter: [bold]{code.user_code}[/bold]")
        console.print()
        console.print(
            "[dim]Sign in on your own device. Never paste the code, a password, or a\n"
            "2FA code into a chat or a terminal transcript.[/dim]"
        )
        if not wait:
            console.print("\nThen run: [bold]cos auth graph --finish[/bold]")
            return
        console.print()

    try:
        identity = auth.finish()
    except AuthError as exc:
        console.print(f"[red]{exc}[/red]")
        if exc.remedy:
            console.print(f"  {exc.remedy}")
        raise typer.Exit(1) from exc

    console.print(f"[green]Signed in[/green] as {identity.upn or 'unknown'}")
    console.print(f"[dim]{len(identity.scopes)} scopes granted; token in Credential Manager.[/dim]")


@auth_app.command("status")
def auth_status() -> None:
    """Show per-source authentication status."""
    from . import connectors  # noqa: F401  (registers connectors)
    from .connectors.registry import build_all, safe_auth

    table = Table("source", "state", "account", "detail", title="auth status")
    for connector in build_all():
        status = safe_auth(connector)
        colour = {"ok": "green", "not_configured": "dim"}.get(status.state.value, "yellow")
        table.add_row(
            status.source,
            f"[{colour}]{status.state.value}[/{colour}]",
            status.account or "-",
            status.remedy or status.detail or "",
        )
    console.print(table)


def _read_secret(prompt: str) -> str:
    """Read a credential without echoing it to the terminal.

    ``getpass`` only when stdin is a terminal: when the value is piped in
    (scripted onboarding, tests) getpass would try to open the console
    directly and fail, and there is nothing to echo anyway.

    Worth being precise about, because an earlier version of this prompt
    promised "input is not echoed back" while using a plain readline, which
    echoed it -- a false assurance is worse than no assurance.
    """
    import getpass
    import sys

    if sys.stdin.isatty():
        return getpass.getpass(f"{prompt}: ").strip()
    console.print(
        f"[dim]{prompt} (reading from a pipe; visible to whatever wrote it).[/dim]"
    )
    return sys.stdin.readline().strip()


@auth_app.command("github")
def auth_github(
    remove: bool = typer.Option(False, "--remove", help="Forget the stored token."),
) -> None:
    """Store a GitHub token, read from stdin.

    Read from stdin rather than an argument on purpose: a token passed as argv
    lands in shell history and in the process list.

    Not optional in practice on a corporate network. The anonymous quota is 60
    requests/hour *per IP*, and everyone behind the same egress NAT shares it --
    observed already exhausted on first use here. Any fine-grained PAT with no
    scopes at all raises it to 5000/hour for public reads.
    """
    from .auth.connect import store_github
    from .auth.secrets import SecretStore
    from .integrations.github.client import CREDENTIAL_NAME

    if remove:
        SecretStore().delete(CREDENTIAL_NAME)
        console.print("Removed the stored GitHub token.")
        return

    token = _read_secret("Paste a GitHub token, then press Enter")
    if not token:
        console.print("[red]No token read from stdin.[/red]")
        raise typer.Exit(1)

    # The same call `POST /auth/github` makes. Checking and saving a
    # credential is one operation reached two ways, and two implementations of
    # it would be free to disagree about what "stored" means.
    #
    # Two user-visible changes come with that. Nothing is written until the
    # check passes, so this no longer deletes on a rejection -- there is
    # nothing to delete, and a prior working token is untouched. And a 403
    # carrying `Retry-After` is now "could not check" rather than "rejected":
    # GitHub's secondary rate limits look exactly like a refusal, and this
    # machine shares an egress NAT, so the old mapping would have deleted a
    # perfectly good PAT the first time the network was throttled.
    result = store_github(token)
    console.print(result.describe())
    if not result.stored:
        console.print(f"[red]{result.detail}[/red]")
        if result.remedy:
            console.print(f"  {result.remedy}")
        raise typer.Exit(1)
    if result.detail:
        console.print(f"[yellow]{result.detail}[/yellow]")


@auth_app.command("jira")
def auth_jira(
    email: str = typer.Option(
        "", "--email", help="Atlassian Cloud account email; reads an API token from stdin."
    ),
    url: str = typer.Option("", "--url", help="MCP endpoint (defaults to AMD's)."),
    remove: bool = typer.Option(False, "--remove", help="Forget the stored credential."),
) -> None:
    """Store the Jira credential, reading the secret half from stdin.

    With ``--email``, stdin is an Atlassian Cloud API token and the Basic
    header is built here -- that is what the default endpoint
    MCP endpoint wants. Without it, stdin is a whole Authorization
    header value, scheme included, for an on-prem server named by ``--url``.

    The secret comes from stdin either way so it stays out of shell history
    and the process list. The email is an option because it is not a secret
    and prompting for it would make the piped form unusable.
    """
    from .auth.connect import store_jira
    from .auth.secrets import SecretStore
    from .integrations.jira.mcp_client import CREDENTIAL_NAME

    if remove:
        SecretStore().delete(CREDENTIAL_NAME)
        console.print("Removed the stored Jira credential.")
        return

    prompt = (
        "Paste the Atlassian API token, then press Enter"
        if email
        else "Paste the Authorization header value, then press Enter"
    )
    value = _read_secret(prompt)
    if not value:
        console.print("[red]Nothing read from stdin.[/red]")
        raise typer.Exit(1)

    # The same call `POST /auth/jira` makes -- see `cos auth github`. This
    # gains a rejection path it has never had: a refused credential used to be
    # reported as "stored, but the check call failed", which is how a typo sat
    # in the credential store looking configured. It also stops putting the
    # upstream exception's text on screen, because for a malformed header
    # value that text *is* the credential.
    result = (
        store_jira("", url, email=email, token=value) if email else store_jira(value, url)
    )
    console.print(result.describe())
    if not result.stored:
        console.print(f"[red]{result.detail}[/red]")
        if result.remedy:
            console.print(f"  {result.remedy}")
        raise typer.Exit(1)
    if result.detail:
        console.print(f"[yellow]{result.detail}[/yellow]")


@auth_app.command("gateway")
def auth_gateway(
    remove: bool = typer.Option(False, "--remove", help="Forget the stored key."),
    key_name: str = typer.Option(
        "",
        "--key",
        help="Which key (default: this install's first, amd-gateway).",
    ),
) -> None:
    """Store a gateway key, read from stdin, and register every provider on it.

    The counterpart to ``scripts/import_gateway_key.py``, which lifts the key
    out of Claude Code's ``~/.claude.json``. That script assumes Claude Code is
    installed and configured -- true on the machine this was built on and on
    no other, which made the one credential with no interactive path the one
    every new machine needs first. Every other credential here has had a
    stdin command since M2; this closes the gap.

    ``--key`` names a **key**, not a provider -- it was ``--provider``, which
    asserted one credential per provider and is exactly how the single AMD
    subscription key came to be stored against ``amdoai`` while ``amdonprem``
    registered with nothing. Left empty, this install's first
    (``models.provider.key_names``), which today is the only one.

    Read from stdin rather than argv for the usual reason: an argument lands in
    shell history and in the process list.
    """
    from .auth.connect import forget_gateway_key, store_gateway_key
    from .auth.secrets import SecretStore

    settings = get_settings()
    store = SecretStore()

    if remove:
        # Through the same function `POST /auth/gateway/forget` calls -- see
        # its docstring for why this is not the same thing as un-registering
        # the provider with Lemonade. `result.describe()` is a *store*
        # operation's sentence ("Stored N chars...") and does not fit a
        # delete, so this prints `detail` instead -- which already says both
        # "removed" and "nothing was stored" on their own.
        result = forget_gateway_key(key_name, store, settings=settings)
        console.print(result.detail)
        return

    key = _read_secret("Paste the subscription key, then press Enter")
    if not key:
        console.print("[red]Nothing read from stdin.[/red]")
        raise typer.Exit(1)

    # The same call `POST /auth/gateway` makes -- see `cos auth github`. The
    # store-register-rollback reasoning that used to live here moved into
    # `store_gateway_key`'s docstring.
    result = store_gateway_key(key, store, name=key_name, settings=settings)
    console.print(result.describe())
    if not result.stored:
        console.print(f"[red]{result.detail}[/red]")
        if result.remedy:
            console.print(f"  {result.remedy}")
        raise typer.Exit(1)
    if result.detail:
        console.print(f"[yellow]{result.detail}[/yellow]")


@auth_app.command("signout")
def auth_signout(
    all_sources: bool = typer.Option(
        False, "--all", help="Forget every stored credential, not just Graph."
    ),
) -> None:
    """Forget the stored Microsoft Graph token, or with --all, everything.

    ``--all`` exists for handing a machine on. Signing out of Graph leaves the
    Jira header, the GitHub PAT, the Lemonade key, the gateway key and the
    local API token exactly where they were, which is not what anyone means by
    "sign out" when they are about to give someone else the laptop.

    The database is deliberately untouched: it holds mail bodies and is a
    separate decision.
    """
    from .auth.graph_auth import GraphAuth

    GraphAuth().sign_out()
    if not all_sources:
        console.print(
            "Signed out of Microsoft Graph. Other credentials are still stored "
            "-- use [cyan]--all[/cyan] to clear them too."
        )
        return

    from .auth.secrets import SecretStore

    settings = get_settings()
    store = SecretStore()
    # Named rather than enumerated: the store has no listing API, and one that
    # deleted by prefix would be one typo away from clearing something it was
    # never asked to.
    from .models.provider import key_names

    names = [
        "graph.token",
        "graph.devicecode",
        "teams.skypetoken",
        "jira.mcp_authorization",
        "jira.mcp_url",
        "github.token",
        "lemonade.api_key",
        "api.token",
        f"cloud.{settings.models.cloud_provider_name}.base_url",
        # Every gateway key, by name rather than by provider. Naming the
        # default provider's entry cleared `cloud.amdoai.key` and left a
        # second provider's key standing, which is precisely the per-provider
        # storage this build removed -- so this now covers whatever
        # `KEY_NAME` says exists, including a future provider on its own key.
        *(f"cloud.{name}.key" for name in key_names(settings)),
    ]
    # `delete` is idempotent and returns nothing, so existence is checked
    # first -- purely so the report names what was actually there rather than
    # claiming to have cleared ten things on a machine that had two.
    cleared = [name for name in names if store.has(name)]
    for name in names:
        store.delete(name)
    console.print(f"[green]Cleared {len(cleared)} stored credential(s).[/green]")
    for name in cleared:
        console.print(f"  [dim]{name}[/dim]")
    console.print(
        "\n[yellow]The database still holds fetched mail and Teams content.[/yellow] "
        f"Delete [cyan]{settings.db_path}[/cyan] as well before handing this machine on."
    )


def _scopes_repo() -> ScopesRepo:
    from .storage.db import get_connection
    from .storage.scopes_repo import ScopesRepo

    settings = get_settings()
    settings.ensure_dirs()
    return ScopesRepo(get_connection(settings.db_path))


@scopes_app.command("list")
def scopes_list(
    source: str = typer.Option("", "--source", help="Only this source."),
) -> None:
    """Show what each source is configured to watch."""
    scopes = _scopes_repo().list(source or None)
    if not scopes:
        console.print(
            "[yellow]No scopes configured.[/yellow] "
            "Add one, e.g. `cos scopes add github repo ggml-org/llama.cpp`."
        )
        return
    table = Table("source", "kind", "value", "label", "enabled", "weight", title="scopes")
    for scope in scopes:
        table.add_row(
            scope.source,
            scope.kind,
            scope.value,
            scope.label or "-",
            "[green]yes[/green]" if scope.enabled else "[dim]no[/dim]",
            f"{scope.weight:g}",
        )
    console.print(table)


@scopes_app.command("add")
def scopes_add(
    source: str = typer.Argument(..., help="Connector name, e.g. github."),
    kind: str = typer.Argument(..., help="repo | project | chat | topic | folder."),
    value: str = typer.Argument(..., help="Identifier, e.g. owner/repo."),
    label: str = typer.Option("", "--label", help="Human-facing name."),
    weight: float = typer.Option(1.0, "--weight", help="Relative importance."),
    prompt: str = typer.Option("", "--prompt", help="Per-scope guidance (used in M4)."),
) -> None:
    """Add (or update) something for a source to watch."""
    from .storage.scopes_repo import Scope

    repo = _scopes_repo()
    scope = repo.add(
        Scope(source=source, kind=kind, value=value, label=label, prompt=prompt, weight=weight)
    )
    console.print(f"[green]Watching[/green] {scope.id}")


@scopes_app.command("remove")
def scopes_remove(
    source: str = typer.Argument(...),
    kind: str = typer.Argument(...),
    value: str = typer.Argument(...),
) -> None:
    """Stop watching something."""
    repo = _scopes_repo()
    removed = repo.remove(source, kind, value)
    if not removed:
        console.print(f"[yellow]No such scope:[/yellow] {source}:{kind}:{value}")
        raise typer.Exit(1)
    console.print(f"Removed {source}:{kind}:{value}")


@scopes_app.command("disable")
def scopes_disable(
    source: str = typer.Argument(...),
    kind: str = typer.Argument(...),
    value: str = typer.Argument(...),
    enable: bool = typer.Option(False, "--enable", help="Re-enable instead."),
) -> None:
    """Pause a scope without losing its prompt and weight."""
    repo = _scopes_repo()
    changed = repo.set_enabled(source, kind, value, enable)
    if not changed:
        console.print(f"[yellow]No such scope:[/yellow] {source}:{kind}:{value}")
        raise typer.Exit(1)
    console.print(f"{'Enabled' if enable else 'Disabled'} {source}:{kind}:{value}")


@app.command("chain")
def show_chain() -> None:
    """Show the reporting chain used to rank items."""
    from .integrations.graph.client import GraphClient
    from .signals.org_chain import build_chain

    people = build_chain(GraphClient())
    if not people:
        console.print("[yellow]No chain resolved.[/yellow] Ranking will lose that signal.")
        raise typer.Exit(1)
    table = Table("distance", "relation", "name", "address", title="reporting chain")
    for person in people:
        table.add_row(str(person.distance), person.relation, person.display_name, person.address)
    console.print(table)


@app.command("sync")
def sync(
    hours: int = typer.Option(0, "--hours", help="Override the lookback window."),
    chain: bool = typer.Option(True, "--chain/--no-chain", help="Resolve the reporting chain."),
    max_items: int = typer.Option(200, "--max-items", help="Per-source item cap."),
    extract: bool = typer.Option(
        True, "--extract/--no-extract", help="Run extraction and persist tasks."
    ),
    narrate: bool = typer.Option(
        True,
        "--narrate/--no-narrate",
        help="Write a new morning narrative. --no-narrate still ranks and "
        "extracts, for testing the task-refresh cadence by hand.",
    ),
    review: bool = typer.Option(
        True,
        "--review/--no-review",
        help="Read the diff of each pull request awaiting review and write a "
        "review of it. Only pull requests whose code changed cost a model call.",
    ),
) -> None:
    """Fetch every configured source, persist it, and extract tasks."""
    from datetime import timedelta

    from . import connectors  # noqa: F401  (registers connectors)
    from .briefing.collect import NO_SOURCES_MESSAGE, collect, new_run_id
    from .connectors.account_collection import for_collection
    from .errors import CosError
    from .storage.db import get_connection
    from .storage.items_repo import ItemsRepo
    from .storage.org_chain_repo import OrgChainRepo
    from .storage.reviews_repo import ReviewsRepo
    from .storage.runs_repo import RunsRepo
    from .storage.scopes_repo import ScopesRepo
    from .storage.stages_repo import StagesRepo
    from .storage.tasks_repo import TasksRepo
    from .storage.token_usage_repo import TokenUsageRepo
    from .time_utils import Window, compute_window, utc_now

    settings = get_settings()
    settings.ensure_dirs()
    conn = get_connection(settings.db_path)
    # A sync the user ran by hand is what lets the scheduler start syncing on
    # its own (see `scheduler.jobs.first_sync_started`).
    from .scheduler.jobs import mark_first_sync_started

    mark_first_sync_started(conn)

    window = compute_window(settings.timezone)
    if hours:
        window = Window(
            start=utc_now() - timedelta(hours=hours),
            end=utc_now(),
            lookback_hours=hours,
            reason="manual",
        )

    # Minted up front so the router can attribute every completion to this
    # pass. Before this, `cos sync` built a router with no callback at all, so
    # a CLI sync left no route trace and no token record -- the two things the
    # scheduler's identical pass does record.
    run_id = new_run_id()
    selected_connectors = for_collection(conn)
    router = None
    if extract and selected_connectors:
        try:
            router = _router(conn, run_id)
        except CosError as exc:
            console.print(f"[yellow]No model available, skipping extraction:[/yellow] {exc}")

    # No pass-wide transaction, deliberately -- see `briefing.persist`. The
    # invariant that justified one (items clustered against keys whose aliases
    # never landed) is now held exactly where it applies, instead of across
    # six minutes of model calls with the write lock held.
    result = collect(
        window,
        items_repo=ItemsRepo(conn),
        scopes_repo=ScopesRepo(conn),
        runs_repo=RunsRepo(conn),
        tasks_repo=TasksRepo(conn),
        chain_repo=OrgChainRepo(conn),
        stages_repo=StagesRepo(conn),
        reviews_repo=ReviewsRepo(conn),
        router=router,
        run_id=run_id,
        max_items=max_items,
        with_chain=chain,
        narrate=narrate,
        review=review,
        connectors=selected_connectors,
        initial_lookback_days=settings.initial_lookback_days,
        initial_max_items=settings.initial_max_items,
    )
    if not selected_connectors:
        console.print(f"[yellow]{NO_SOURCES_MESSAGE}[/yellow]")
        return
    TokenUsageRepo(conn).roll_up_into_run(run_id)

    # Last, because embedding is seconds to minutes of model time. It was
    # already kept out of the pass-wide transaction for that reason; that
    # transaction is now gone for the same one.
    from .scheduler.jobs import index_pass

    embedded = index_pass(settings, conn)

    table = Table(
        "source", "outcome", "items", "window", "ms", "detail",
        title=f"sync {result.run_id} [{result.outcome}]",
    )
    for source_result in sorted(result.results, key=lambda r: r.source):
        colour = "green" if source_result.ok else "red"
        source_window = result.windows.get(source_result.source, result.window)
        # Only worth showing when it differs -- a source catching up after a
        # failure reaches further back than the rest of the run.
        span = f"{source_window.lookback_hours}h"
        if source_window.reason == "catch_up":
            span = f"[yellow]{span} catch-up[/yellow]"
        table.add_row(
            source_result.source,
            f"[{colour}]{source_result.outcome.value}[/{colour}]",
            str(len(source_result.items)),
            span,
            str(source_result.duration_ms),
            (source_result.error or "")[:50],
        )
    console.print(table)

    write = result.write
    console.print(
        f"[green]{write.inserted} new[/green], {write.updated} changed, "
        f"{write.unchanged} unchanged -> {result.clusters} cluster(s)"
        + (f", {result.merges} merge(s)" if result.merges else "")
    )
    if write.revisions:
        console.print(f"[dim]{write.revisions} revision(s) archived.[/dim]")

    if embedded:
        console.print(f"[dim]{embedded} item(s) embedded for semantic search.[/dim]")

    reviews = result.reviews
    if reviews.considered:
        # `unchanged` is the designed common case, not a shortfall -- it means
        # the pull request has not moved since the last pass and so did not
        # cost a model call. Reported rather than hidden, or a run that
        # correctly did almost nothing looks like a run that failed.
        console.print(
            f"[dim]{reviews.reviewed} review(s) written, {reviews.unchanged} "
            f"unchanged, {reviews.failed} failed "
            f"(of {reviews.considered} pull request(s)).[/dim]"
        )

    if result.briefing:
        source = "model" if result.briefing_by_model else "[yellow]fallback[/yellow]"
        console.print(f"[dim]Briefing composed ({source}), {result.ranked} task(s) ranked.[/dim]")

    if router is not None:
        console.print(
            f"[green]{result.tasks.created} new task(s)[/green], "
            f"{result.tasks.refreshed} refreshed "
            f"[dim](skipped {result.skipped_impersonal} impersonal, "
            f"{result.skipped_digest} digest, {result.gated} gated)[/dim]"
        )
    if result.identity.error:
        console.print(f"[yellow]Identity/chain degraded:[/yellow] {result.identity.error}")
    if result.failed:
        console.print(f"[red]Failed sources:[/red] {', '.join(result.failed)}")


models_app = typer.Typer(help="Model routing.", no_args_is_help=True)
app.add_typer(models_app, name="models")


def _router(conn: sqlite3.Connection | None = None, run_id: str = "") -> ModelRouter:
    """A ModelRouter pointed at whichever Lemonade is reachable.

    Pass a connection to have it record what it did. ``cos models ping`` does
    not: it deliberately spends real tokens against every tag to prove where
    they land, and filing that under a tag's "last used" would make a
    diagnostic look like work the application performed.
    """
    from .auth.secrets import SecretStore
    from .errors import ConfigError
    from .models.provenance import completion_recorder
    from .models.router import ModelRouter

    settings = get_settings()
    existing = _supervisor().find_existing()
    if existing is None or not existing.base_url:
        raise ConfigError("No reachable Lemonade. Try `cos lemonade status`.")
    return ModelRouter(
        existing.base_url,
        settings.models,
        prepare_models=True,
        api_key=SecretStore().get("lemonade.api_key"),
        on_complete=(
            completion_recorder(conn, settings.models, run_id=run_id)
            if conn is not None
            else None
        ),
    )


@models_app.command("ping")
def models_ping(
    tag: str = typer.Option("", "--tag", help="Only this tag."),
    prompt: str = typer.Option("Reply with exactly: pong", "--prompt"),
) -> None:
    """Send a real completion through each tag and report where it landed.

    Distinct from `cos doctor`'s `model assignments` row, which only confirms
    the catalogue still has what config promises. This actually spends
    tokens, which is the only way to see an empty-content result -- a
    misnamed or unreachable model is caught at the HTTP layer and shows as
    `error` below, not a quiet default.
    """
    from .config import Tag
    from .errors import CosError
    from .models.catalogue import target_for

    settings = get_settings()
    try:
        router = _router()
    except CosError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    tags = [Tag(tag)] if tag else list(Tag)
    table = Table("tag", "expected", "routed to", "rule", "out", "reply", title="models ping")
    failures = 0

    for one in tags:
        expected = target_for(settings.models, one)
        try:
            done = router.complete(one, prompt, max_tokens=256)
        except CosError as exc:
            failures += 1
            table.add_row(one.value, expected, "[red]error[/red]", "-", "-", str(exc)[:40])
            continue

        landed = done.route_to or "[dim]unreported[/dim]"
        colour = "green" if done.routed_correctly else "red"
        if not done.routed_correctly:
            failures += 1
        table.add_row(
            one.value,
            expected,
            f"[{colour}]{landed}[/{colour}]",
            done.matched_rule or "[red]default[/red]",
            str(done.output_tokens),
            " ".join(done.text.split())[:28],
        )

    console.print(table)
    if failures:
        console.print(f"[red]{failures} tag(s) did not route as assigned.[/red]")
        raise typer.Exit(1)
    console.print("[green]Every tag ran on its assigned model.[/green]")


def _tag_or_embedding(value: str) -> Tag | None:
    """``value`` as a ``Tag``, or ``None`` meaning the literal ``"embedding"``.

    Raises ``typer.Exit`` with a message naming every valid value, so a typo
    reads as a typo rather than a traceback.
    """
    from .config import Tag

    if value == "embedding":
        return None
    try:
        return Tag(value)
    except ValueError as exc:
        valid = ", ".join([*(t.value for t in Tag), "embedding"])
        console.print(f"[red]Unknown tag {value!r}. Expected one of: {valid}.[/red]")
        raise typer.Exit(1) from exc


@models_app.command("set-host")
def models_set_host(
    tag: str = typer.Argument(..., help="A Tag value (classify, extract, ...) or 'embedding'."),
    url: str = typer.Argument(
        ..., help="Base URL of the remote Lemonade, e.g. http://192.0.2.29:13305."
    ),
) -> None:
    """Point one tag's calls -- or embeddings -- at a different Lemonade.

    No catalogue check: the model named in config has to actually exist on
    that host, and this machine cannot see its catalogue to confirm it. Use
    `cos models ping --tag <tag>` afterward to prove it for real.
    """
    from .models.assignments import set_embedding_host, set_host
    from .storage.db import get_connection

    settings = get_settings()
    conn = get_connection(settings.db_path)
    target = _tag_or_embedding(tag)
    if target is None:
        set_embedding_host(settings.models, conn, url)
    else:
        set_host(settings.models, conn, target, url)
    console.print(f"[green]{tag}[/green] -> {url}")


@models_app.command("clear-host")
def models_clear_host(
    tag: str = typer.Argument(..., help="A Tag value (classify, extract, ...) or 'embedding'."),
) -> None:
    """Hand a tag's calls -- or embeddings -- back to the local Lemonade."""
    from .models.assignments import set_embedding_host, set_host
    from .storage.db import get_connection

    settings = get_settings()
    conn = get_connection(settings.db_path)
    target = _tag_or_embedding(tag)
    if target is None:
        set_embedding_host(settings.models, conn, "")
    else:
        set_host(settings.models, conn, target, "")
    console.print(f"[green]{tag}[/green] -> local")


@models_app.command("reset")
def models_reset(
    tag: str = typer.Argument(..., help="A Tag value (classify, extract, chat, ...)."),
) -> None:
    """Hand a tag back to the build's default model, clearing any stored choice.

    The way out of a stored assignment that no longer dispatches. Needs no
    Lemonade: the default is the model this build ships with.
    """
    from .models.assignments import reset
    from .models.catalogue import target_for
    from .storage.db import get_connection

    settings = get_settings()
    target = _tag_or_embedding(tag)
    if target is None:
        console.print("[red]Use `cos models clear-host embedding` for embeddings.[/red]")
        raise typer.Exit(1)
    reset(settings.models, get_connection(settings.db_path), target)
    console.print(f"[green]{tag}[/green] -> {target_for(settings.models, target)} (build default)")


@models_app.command("extract")
def models_extract(
    limit: int = typer.Option(8, "--limit", help="How many clusters to try."),
    awaiting: bool = typer.Option(
        True, "--awaiting/--all", help="Only clusters with an item addressed to the user."
    ),
    gate: bool = typer.Option(
        True, "--gate/--no-gate", help="Run the cheap classify gate before extracting."
    ),
    source: str = typer.Option("", "--source", help="Only clusters containing this source."),
) -> None:
    """Run extraction over stored items and show what comes back.

    An experiment, not a pipeline stage: nothing is written. It exists to
    answer whether the assigned model can actually do this job on real data,
    before the briefing graph depends on the answer.
    """
    import json

    from .briefing.extract import (
        build_classify_prompt,
        build_prompt,
        is_actionable,
        is_digest_only,
        is_task_candidate,
        parse_candidates,
    )
    from .config import Tag
    from .connectors.base import Item, Signals
    from .errors import CosError
    from .storage.db import get_connection

    settings = get_settings()
    conn = get_connection(settings.db_path)
    try:
        router = _router()
    except CosError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    having = "AND MAX(json_extract(signals_json, '$.awaiting_me')) = 1" if awaiting else ""
    where = "AND source = ?" if source else ""
    params: list[object] = ([source] if source else []) + [limit]
    clusters = conn.execute(
        f"""
        SELECT cluster_key, COUNT(*) n FROM items
        WHERE 1=1 {where} GROUP BY cluster_key
        HAVING 1=1 {having}
        ORDER BY n DESC, MAX(last_seen_at) DESC LIMIT ?
        """,  # noqa: S608 - both fragments are literals chosen above
        params,
    ).fetchall()

    if not clusters:
        console.print("[yellow]No matching clusters. Run `cos sync` first.[/yellow]")
        raise typer.Exit(1)

    total_in = total_out = 0
    produced = rejected = gated = 0
    skipped_digest = skipped_impersonal = 0

    for cluster in clusters:
        rows = conn.execute(
            "SELECT * FROM items WHERE cluster_key = ? ORDER BY last_seen_at",
            (cluster["cluster_key"],),
        ).fetchall()
        items = [
            Item(
                source=r["source"], kind=r["kind"], external_id=r["external_id"],
                title=r["title"], body=r["body"] or "", author=r["author"] or "",
                signals=Signals(**json.loads(r["signals_json"])),
                # raw carries is_cancelled, which candidacy checks.
                raw=json.loads(r["raw_json"] or "{}"),
            )
            for r in rows
        ]
        prompt = build_prompt(cluster["cluster_key"], items, me=settings.timezone and "")

        console.print()
        console.print(
            f"[bold cyan]{cluster['cluster_key'][:64]}[/bold cyan] ({len(items)} item(s))"
        )
        console.print(f"  [dim]{items[0].title[:70]}[/dim]")

        # Deterministic and free, in front of both model calls.
        if not is_task_candidate(items):
            if is_digest_only(items):
                skipped_digest += 1
                console.print("  [blue]digest[/blue] [dim]news, not a task[/dim]")
            else:
                skipped_impersonal += 1
                console.print("  [dim]skipped: nothing connects this to the user[/dim]")
            continue

        if gate:
            try:
                verdict = router.complete(
                    Tag.CLASSIFY, build_classify_prompt(items), max_tokens=512
                )
                total_in += verdict.input_tokens
                total_out += verdict.output_tokens
                if not is_actionable(verdict.text):
                    gated += 1
                    console.print("  [yellow]gated[/yellow] [dim]classify: IGNORE[/dim]")
                    continue
            except CosError as exc:
                # A broken gate must not cost the item its extraction.
                console.print(f"  [dim]gate unavailable: {str(exc)[:60]}[/dim]")

        try:
            done = router.complete(Tag.EXTRACT, prompt)
        except CosError as exc:
            console.print(f"  [red]failed:[/red] {str(exc)[:110]}")
            continue

        total_in += done.input_tokens
        total_out += done.output_tokens
        try:
            from .models.router import extract_json

            payload = extract_json(done.text)
        except ValueError:
            rejected += 1
            console.print(f"  [red]unparseable:[/red] {' '.join(done.text.split())[:110]}")
            continue

        candidates = parse_candidates(
            payload, cluster["cluster_key"], tuple(i.item_key for i in items)
        )
        if not candidates:
            console.print("  [dim]no task[/dim]")
            continue
        produced += len(candidates)
        for candidate in candidates:
            console.print(f"  [green]{candidate.intent.value}[/green]  {candidate.title}")
            if candidate.why:
                console.print(f"      [dim]{candidate.why[:100]}[/dim]")

    console.print()
    console.print(
        f"{produced} candidate(s) from {len(clusters)} cluster(s), "
        f"{gated} gated, {skipped_impersonal} impersonal, "
        f"{skipped_digest} digest, {rejected} unparseable. "
        f"Tokens: {total_in} in / {total_out} out."
    )


tasks_app = typer.Typer(help="The to-do list.", no_args_is_help=True)
app.add_typer(tasks_app, name="tasks")


def _tasks_repo() -> TasksRepo:
    from .storage.db import get_connection
    from .storage.migrate import repair_missing_handles
    from .storage.tasks_repo import TasksRepo

    settings = get_settings()
    settings.ensure_dirs()
    conn = get_connection(settings.db_path)
    repair_missing_handles(conn)
    return TasksRepo(conn)


@tasks_app.command("list")
def tasks_list(
    limit: int = typer.Option(20, "--limit"),
    all_statuses: bool = typer.Option(False, "--all", help="Include done and dismissed."),
) -> None:
    """What the briefing would show."""
    repo = _tasks_repo()
    rows = (
        list(
            repo._conn.execute(
                "SELECT * FROM tasks ORDER BY status, priority DESC LIMIT ?", (limit,)
            )
        )
        if all_statuses
        else repo.open_tasks(limit)
    )
    if not rows:
        console.print("[yellow]No tasks.[/yellow] Run `cos sync`.")
        return

    table = Table("key", "intent", "status", "title", title="tasks")
    for row in rows:
        colour = {"done": "green", "dismissed": "dim"}.get(row["status"], "")
        marker = f"[{colour}]{row['status']}[/{colour}]" if colour else row["status"]
        locked = " [dim](edited)[/dim]" if row["title_locked"] else ""
        table.add_row(row["task_key"][:8], row["intent"], marker, row["title"][:52] + locked)
    console.print(table)


def _act(key: str, verb: str, fn) -> None:  # type: ignore[no-untyped-def]
    repo = _tasks_repo()
    # Prefix match, so a user can type the 8 characters `cos tasks list` shows.
    rows = list(
        repo._conn.execute("SELECT task_key FROM tasks WHERE task_key LIKE ?", (key + "%",))
    )
    if not rows:
        console.print(f"[red]No task starting with {key!r}.[/red]")
        raise typer.Exit(1)
    if len(rows) > 1:
        console.print(f"[red]{key!r} matches {len(rows)} tasks.[/red] Use more characters.")
        raise typer.Exit(1)
    fn(repo, rows[0]["task_key"])
    console.print(f"{verb} {rows[0]['task_key'][:8]}")


@tasks_app.command("done")
def tasks_done(key: str = typer.Argument(...)) -> None:
    """Mark a task complete. Resync will never reopen it."""
    from .storage.tasks_repo import DONE

    _act(key, "Completed", lambda r, k: r.set_status(k, DONE))


@tasks_app.command("dismiss")
def tasks_dismiss(key: str = typer.Argument(...)) -> None:
    """Dismiss a task. It never comes back."""
    from .storage.tasks_repo import DISMISSED

    _act(key, "Dismissed", lambda r, k: r.set_status(k, DISMISSED))


@tasks_app.command("edit")
def tasks_edit(
    key: str = typer.Argument(...),
    field: str = typer.Option("title", "--field", help="title | detail | priority | due_at"),
    value: str = typer.Option(..., "--value"),
) -> None:
    """Edit a field and lock it, so resync stops proposing its own wording."""
    _act(key, "Edited", lambda r, k: r.edit(k, field, value))


@tasks_app.command("history")
def tasks_history(key: str = typer.Argument(...)) -> None:
    """Every change to a task, with who made it."""
    repo = _tasks_repo()
    rows = list(
        repo._conn.execute("SELECT task_key FROM tasks WHERE task_key LIKE ?", (key + "%",))
    )
    if len(rows) != 1:
        console.print(f"[red]{key!r} matches {len(rows)} tasks.[/red]")
        raise typer.Exit(1)
    table = Table("when", "actor", "field", "old", "new", title="history")
    for entry in repo.history_for(rows[0]["task_key"]):
        table.add_row(
            (entry["at"] or "")[:19], entry["actor"], entry["field"],
            (entry["old_value"] or "-")[:24], (entry["new_value"] or "-")[:24],
        )
    console.print(table)


@app.command("review")
def review(
    show: str = typer.Option(
        "",
        "--show",
        help="Print one stored review and stop. Takes a task key, a key prefix "
        "as this command's own table prints it, or `owner/repo#412`.",
    ),
    # Zero rather than the constant itself: every other import in this module
    # is lazy so the CLI starts fast, and a default evaluated at import time
    # would drag the storage layer in for `cos --help`.
    limit: int = typer.Option(
        0, "--limit", help="Pull requests to look at. 0 uses the pipeline's own default."
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-review even when the diff has not changed since last time.",
    ),
) -> None:
    """Review the pull requests waiting on you, without a full sync.

    The same stage `cos sync` runs, by itself. Useful for seeing what the
    reviewer actually says without waiting twenty minutes for a fetch, and for
    proving the cost model: run it twice and the second pass should write
    nothing and call no model, because no diff changed.
    """
    from .briefing.collect import new_run_id
    from .briefing.review import review_pull_requests
    from .errors import CosError
    from .storage.db import get_connection, transaction
    from .storage.reviews_repo import REVIEW_LIMIT, ReviewsRepo
    from .storage.stage_log import StageLog
    from .storage.stages_repo import StagesRepo
    from .storage.token_usage_repo import TokenUsageRepo

    settings = get_settings()
    conn = get_connection(settings.db_path)
    reviews = ReviewsRepo(conn)
    limit = limit or REVIEW_LIMIT

    if show:
        stored = reviews.find(show)
        if stored is None:
            console.print(f"[yellow]No review stored for[/yellow] {show}")
            raise typer.Exit(1)
        console.print(
            f"[bold]{stored.pr}[/bold]  {stored.files} file(s) "
            f"[green]+{stored.additions}[/green] [red]-{stored.deletions}[/red]"
            + (f"  [yellow]{stored.files_omitted} omitted[/yellow]" if stored.files_omitted else "")
        )
        console.print(f"[dim]{stored.model} - reviewed {stored.updated_at[:19]}[/dim]\n")
        console.print(stored.review_md)
        return

    targets = reviews.targets(limit=limit)
    if not targets:
        console.print(
            "[yellow]No pull requests are waiting on you.[/yellow] "
            "A review task needs GitHub evidence -- check `cos scopes list github` "
            "has a `login` scope, which is what makes a review request yours."
        )
        return

    if force:
        # The stored hash is the only thing standing between a target and a
        # fresh review, so clearing it is the whole of --force. Deliberately
        # not a flag threaded into the stage: the skip is the behaviour the
        # 30-minute cadence depends on, and a parameter that turns it off
        # would eventually be passed by something scheduled.
        with transaction(conn):
            for target in targets:
                conn.execute(
                    "UPDATE task_reviews SET diff_hash = '' WHERE task_key = ?",
                    (target.task_key,),
                )

    run_id = new_run_id()
    try:
        router = _router(conn, run_id)
    except CosError as exc:
        console.print(f"[red]No model available:[/red] {exc}")
        raise typer.Exit(1) from exc

    # Recorded like any other pass, not treated as a diagnostic. It spends
    # real cloud tokens over real minutes, and `GET /activity` builds its list
    # from `run_stages` alone -- so without the flush this shows up in the
    # Activity view as time that went nowhere, which is the exact question
    # that view exists to answer.
    stages = StageLog()
    with transaction(conn):
        outcome = review_pull_requests(
            reviews, router, run_id=run_id, limit=limit, stages=stages
        )
        TokenUsageRepo(conn).roll_up_into_run(run_id)
        stages.flush(StagesRepo(conn), run_id=run_id)

    table = Table("pull request", "task", "state", title=f"review {run_id}")
    for target in targets:
        stored = reviews.get(target.task_key)
        state = "[dim]no review[/dim]"
        if stored is not None:
            state = (
                f"[green]{stored.updated_at[:19]}[/green]"
                if stored.run_id == run_id
                else f"[dim]unchanged since {stored.updated_at[:19]}[/dim]"
            )
        table.add_row(target.pr, target.task_key[:12], state)
    console.print(table)
    console.print(
        f"[green]{outcome.reviewed} written[/green], {outcome.unchanged} unchanged, "
        f"{outcome.failed} failed."
    )


@app.command("brief")
def brief(
    limit: int = typer.Option(10, "--limit", help="Tasks to list under the narrative."),
) -> None:
    """Show the most recent briefing."""
    import json

    from .storage.db import get_connection
    from .storage.runs_repo import RunsRepo
    from .storage.tasks_repo import TasksRepo

    settings = get_settings()
    conn = get_connection(settings.db_path)
    latest = RunsRepo(conn).latest_briefing()
    if latest is None:
        console.print("[yellow]No briefing yet.[/yellow] Run `cos sync`.")
        raise typer.Exit(1)

    console.print()
    console.print(f"[bold]Briefing[/bold] [dim]{latest['local_date']}[/dim]")
    console.print()
    console.print(latest["narrative_md"])
    console.print()

    rows = TasksRepo(conn).open_tasks(limit)
    if rows:
        table = Table("pri", "key", "intent", "title", "why", title="open tasks")
        for row in rows:
            table.add_row(
                str(row["priority"]),
                row["task_key"][:8],
                row["intent"],
                row["title"][:40],
                (row["rank_rationale"] or "")[:44],
            )
        console.print(table)

    status = json.loads(latest["status_json"] or "{}")
    failed = [name for name, outcome in status.items() if outcome not in ("ok", "skipped")]
    if failed:
        console.print(f"[red]Sources that failed:[/red] {', '.join(failed)}")


@app.command("runs")
def runs(
    limit: int = typer.Option(10, "--limit", help="How many runs to show."),
    sources: bool = typer.Option(False, "--sources", help="Show per-source state instead."),
    stages: str = typer.Option(
        "", "--stages", metavar="RUN_ID", help="Break one run down by stage."
    ),
) -> None:
    """Recent sync history, or the current state of each source."""
    from .storage.db import get_connection
    from .storage.runs_repo import RunsRepo

    settings = get_settings()
    conn = get_connection(settings.db_path)
    repo = RunsRepo(conn)

    if stages:
        _print_stages(conn, stages)
        return

    if sources:
        rows = repo.states()
        if not rows:
            console.print("[yellow]No sync has run yet.[/yellow] Try `cos sync`.")
            return
        table = Table("source", "last success", "fails", "last error", title="source state")
        for row in rows:
            streak = int(row["consecutive_failures"])
            table.add_row(
                row["source"],
                (row["last_successful_run_at"] or "[dim]never[/dim]")[:19],
                f"[red]{streak}[/red]" if streak else "0",
                (row["last_error"] or "")[:44],
            )
        console.print(table)
        return

    rows = repo.recent(limit)
    if not rows:
        console.print("[yellow]No sync has run yet.[/yellow] Try `cos sync`.")
        return

    table = Table("run", "started", "trigger", "outcome", "window", "ms", title="runs")
    for row in rows:
        outcome = row["outcome"] or "running"
        colour = {"ok": "green", "degraded": "yellow"}.get(outcome, "red")
        table.add_row(
            row["run_id"],
            (row["started_at"] or "")[:19],
            row["trigger"],
            f"[{colour}]{outcome}[/{colour}]",
            f"{row['lookback_hours']}h {row['window_reason']}",
            str(row["latency_ms"] or "-"),
        )
    console.print(table)
    console.print(
        "[dim]`cos runs --stages <run>` breaks one run down by stage.[/dim]"
    )


def _print_stages(conn: sqlite3.Connection, run_id: str) -> None:
    """One run's stage breakdown."""
    from .storage.stages_repo import StagesRepo, totals

    rows = StagesRepo(conn).for_run(run_id)
    if not rows:
        run = conn.execute("SELECT run_id FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            console.print(f"[red]No run {run_id}.[/red] Try `cos runs`.")
            return
        # Not the same as "it was instant": nothing wrote stages before
        # migration 009, and a run still in flight has not flushed them yet.
        console.print(
            f"[yellow]No stages recorded for {run_id}.[/yellow] "
            "It predates stage timing, or is still running."
        )
        return

    # No in/out columns, though `StageRow` carries the counts. They are
    # meaningful per stage and meaningless as a column: each row counts a
    # different noun -- `fetch` sources then items, `cluster` items then
    # clusters, `narrate` tasks then one briefing -- so they share a heading
    # while measuring nothing in common, and `100 -> 1` reads as a 99% loss
    # rather than a change of unit. Every column below is comparable down the
    # table. See the same note in `desktop/src/components/views/ActivityView.tsx`.
    table = Table(
        "stage", "ms", "model", "calls", "tokens (in/out)", "outcome",
        title=f"stages {run_id}",
    )
    for row in rows:
        colour = {"ok": "green", "degraded": "yellow", "skipped": "dim"}.get(
            row.outcome, "red"
        )
        detail = row.error or str(row.detail.get("reason", ""))
        table.add_row(
            row.stage,
            f"{row.duration_ms:,}",
            # An empty model is informative here: this stage called none.
            row.model or "[dim]--[/dim]",
            str(row.calls or "-"),
            f"{row.input_tokens:,}/{row.output_tokens:,}" if row.calls else "-",
            f"[{colour}]{row.outcome}[/{colour}]"
            + (f" [dim]{detail[:40]}[/dim]" if detail else ""),
        )
    console.print(table)

    rolled = totals(rows)
    latency = conn.execute(
        "SELECT latency_ms FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    line = f"[dim]{rolled['duration_ms']:,} ms in stages"
    if latency is not None and latency["latency_ms"]:
        # They do not match exactly, and should not: stage time is time spent
        # inside the instrumented stages, and the rest is the deterministic
        # work between them.
        line += f" of {int(latency['latency_ms']):,} ms total"
    console.print(line + f", {rolled['calls']:,} model call(s).[/dim]")


@app.command("fetch")
def fetch(
    source: str = typer.Argument(..., help="Connector name, e.g. outlook_mail."),
    hours: int = typer.Option(0, "--hours", help="Override the lookback window."),
    limit: int = typer.Option(25, "--limit", help="Max items to show."),
    chain: bool = typer.Option(True, "--chain/--no-chain", help="Resolve the reporting chain."),
) -> None:
    """Fetch raw items from one source. No LLM involved."""
    from datetime import timedelta

    from . import connectors  # noqa: F401
    from .connectors.base import FetchContext
    from .connectors.registry import build, safe_fetch
    from .integrations.graph.client import GraphClient
    from .signals.org_chain import as_distance_map, as_id_map, build_chain
    from .time_utils import compute_window, utc_now

    settings = get_settings()
    try:
        connector = build(source)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    window = compute_window(settings.timezone)
    if hours:
        window = type(window)(
            start=utc_now() - timedelta(hours=hours),
            end=utc_now(),
            lookback_hours=hours,
            reason="manual",
        )

    # Identity and the org chain come from Graph, which GitHub and Hacker News
    # neither have nor need. Skipping the call when there is no token keeps a
    # public-source fetch from reporting a Graph failure it does not care about.
    client = GraphClient()
    me = ""
    distances: dict[str, int] = {}
    distance_ids: dict[str, int] = {}
    if client.auth.is_authenticated():
        try:
            profile = client.me()
            me = (profile.get("mail") or profile.get("userPrincipalName") or "").lower()
            if chain:
                people = build_chain(client)
                distances = as_distance_map(people)
                distance_ids = as_id_map(people)
        except Exception as exc:
            console.print(f"[yellow]Could not resolve identity/chain: {exc}[/yellow]")

    scopes = _scopes_repo().refs_for(source)

    ctx = FetchContext(
        window=window,
        me=me,
        chain=distances,
        chain_ids=distance_ids,
        scopes=scopes,
        max_items=max(limit, 50),
    )
    result = safe_fetch(connector, ctx)

    console.print(
        f"[bold]{result.source}[/bold]  outcome=[{'green' if result.ok else 'red'}]"
        f"{result.outcome.value}[/]  items={len(result.items)}  {result.duration_ms} ms"
    )
    if result.error:
        console.print(f"  [red]{result.error}[/red]")
    if result.stats:
        console.print(f"  [dim]{result.stats}[/dim]")

    table = Table("when", "from", "title", "signals")
    for item in result.items[:limit]:
        flags = []
        if item.signals.awaiting_me:
            flags.append("[yellow]awaiting-me[/yellow]")
        if item.signals.is_unread:
            flags.append("unread")
        if item.signals.from_chain:
            flags.append(f"chain-{item.signals.chain_distance}")
        if item.signals.has_deadline:
            flags.append("[magenta]deadline[/magenta]")
        if item.signals.i_authored:
            flags.append("[dim]mine[/dim]")
        # When it happens, if that is known; otherwise when it last changed.
        # For a meeting the scheduled slot is the useful column.
        when = item.occurs_at or item.updated_at
        # An all-day event starts at local midnight, so rendering a clock time
        # turns "all day Friday" into what looks like a Thursday evening slot.
        fmt = "%m-%d" if item.raw.get("is_all_day") else "%m-%d %H:%M"
        table.add_row(
            (when.astimezone().strftime(fmt) if when else "-"),
            item.author[:28],
            item.title[:52],
            " ".join(flags),
        )
    console.print(table)


# ---------------------------------------------------------------------------
# chat and calendar approvals
# ---------------------------------------------------------------------------

approvals_app = typer.Typer(help="Calendar changes awaiting your decision.", no_args_is_help=True)
app.add_typer(approvals_app, name="approvals")


def _gate() -> CalendarGate:
    from .calendar.gate import CalendarGate
    from .storage.db import get_connection

    settings = get_settings()
    settings.ensure_dirs()
    return CalendarGate(get_connection(settings.db_path), settings=settings)


def _find_proposal(gate: CalendarGate, prefix: str) -> Proposal:
    """Resolve the short id `cos approvals list` prints."""
    from .errors import ConfigError

    matches = [p for p in gate.proposals.recent(200) if p.proposal_id.startswith(prefix)]
    if not matches:
        raise ConfigError(f"No proposal starting with {prefix!r}.")
    if len(matches) > 1:
        raise ConfigError(f"{prefix!r} matches {len(matches)} proposals; use more characters.")
    return matches[0]


def _show_proposal(proposal: Proposal) -> None:
    from .calendar.gate import describe

    settings = get_settings()
    console.print(
        Panel(
            describe(
                proposal,
                ttl_hours=settings.approval_ttl_hours,
                tz=settings.timezone,
            ),
            border_style="yellow",
        )
    )


@approvals_app.command("list")
def approvals_list(
    all_statuses: bool = typer.Option(False, "--all", help="Include decided ones."),
) -> None:
    """Calendar changes the agent has proposed."""
    gate = _gate()
    rows = gate.proposals.recent(50) if all_statuses else gate.proposals.pending()
    if not rows:
        console.print("[green]Nothing waiting for you.[/green]")
        return
    table = Table("id", "status", "action", "summary", title="calendar proposals")
    for proposal in rows:
        colour = {
            "pending": "yellow", "applied": "green", "rejected": "dim",
            "failed": "red", "expired": "dim",
        }.get(proposal.status, "")
        status = f"[{colour}]{proposal.status}[/{colour}]" if colour else proposal.status
        table.add_row(
            proposal.proposal_id[:13],
            status,
            proposal.tool_name.removeprefix("propose_"),
            str(proposal.preview.get("headline", ""))[:46],
        )
    console.print(table)


@approvals_app.command("show")
def approvals_show(prefix: str = typer.Argument(..., help="Proposal id or prefix.")) -> None:
    """The full preview: exactly what will happen, and who gets told."""
    _show_proposal(_find_proposal(_gate(), prefix))


@approvals_app.command("approve")
def approvals_approve(
    prefix: str = typer.Argument(...),
    apply_now: bool = typer.Option(True, "--apply/--no-apply", help="Write it immediately."),
) -> None:
    """Approve a proposal, and by default apply it."""
    gate = _gate()
    proposal = _find_proposal(gate, prefix)
    _show_proposal(proposal)
    # The preview is printed before the confirm, not after: approving is the
    # point at which the user is accepting what is on screen.
    if not typer.confirm("Approve this?", default=False):
        console.print("[dim]Left pending.[/dim]")
        return

    approved = gate.approve(proposal.proposal_id)
    console.print(f"[green]Approved[/green] {approved.proposal_id}")
    if not apply_now:
        console.print("[dim]Not applied. Run `cos approvals apply` when ready.[/dim]")
        return

    applied = gate.apply(approved.proposal_id)
    console.print(
        f"[green]Applied.[/green] Outlook event: {applied.graph_event_id or '(cancelled)'}"
    )


@approvals_app.command("reject")
def approvals_reject(prefix: str = typer.Argument(...)) -> None:
    """Decline a proposal. It cannot be revived; the agent must propose again."""
    gate = _gate()
    proposal = gate.reject(_find_proposal(gate, prefix).proposal_id)
    console.print(f"[dim]Rejected[/dim] {proposal.proposal_id}")


@approvals_app.command("apply")
def approvals_apply(prefix: str = typer.Argument(...)) -> None:
    """Apply a proposal that was approved but not yet written."""
    gate = _gate()
    applied = gate.apply(_find_proposal(gate, prefix).proposal_id)
    console.print(f"[green]Applied.[/green] {applied.graph_event_id or '(cancelled)'}")


def _conversation(thread_id: str = "") -> Conversation:
    from .agent.conversation import Conversation
    from .auth.secrets import SecretStore
    from .errors import ConfigError
    from .models.chat_model import build_chat_model
    from .storage.checkpointer import build_checkpointer

    settings = get_settings()
    settings.ensure_dirs()
    existing = _supervisor().find_existing()
    if existing is None or not existing.base_url:
        raise ConfigError("No reachable Lemonade. Try `cos lemonade status`.")

    secrets = SecretStore()
    model = build_chat_model(
        existing.base_url, settings.models, api_key=secrets.get("lemonade.api_key"),
        prepare_models=True,
    )
    conn = _tasks_repo().conn
    checkpointer, _ = build_checkpointer(settings.data_dir / "chat.db")
    return Conversation(
        conn,
        model,
        gate=_gate(),
        checkpointer=checkpointer,
        settings=settings,
        thread_id=thread_id,
        base_url=existing.base_url,
    )


def _render_reply(reply: Reply) -> None:
    if reply.text:
        console.print(Panel(reply.text, border_style="cyan"))
    if reply.tools_used:
        console.print(f"[dim]used: {', '.join(dict.fromkeys(reply.tools_used))}[/dim]")
    if not reply.routed_correctly:
        # A chat that quietly fell through to the local default still answers
        # fluently, so it has to be said rather than inferred.
        console.print("[red]warning:[/red] this turn did not run on the assigned model.")
    for proposal in reply.proposals:
        _show_proposal(proposal)
        console.print(
            f"[yellow]Nothing has changed yet.[/yellow] "
            f"`cos approvals approve {proposal.proposal_id[:13]}`"
        )


@app.command()
def chat(
    message: str = typer.Argument("", help="Ask one question, or omit for a conversation."),
    thread: str = typer.Option("", "--thread", help="Continue an earlier conversation."),
) -> None:
    """Ask about your day. Reads the stored briefing; never re-fetches."""
    conversation = _conversation(thread)
    if message:
        _render_reply(conversation.ask(message))
        return

    console.print(
        f"[dim]thread {conversation.thread_id} -- blank line or Ctrl-C to leave[/dim]"
    )
    while True:
        try:
            line = typer.prompt("you", prompt_suffix=" > ", default="", show_default=False)
        except (EOFError, KeyboardInterrupt):
            break
        if not line.strip():
            break
        _render_reply(conversation.ask(line))
    console.print(f"[dim]thread {conversation.thread_id}[/dim]")


@app.command()
def serve(
    port: int = typer.Option(0, "--port", help="Override the configured port."),
    scheduler: bool = typer.Option(
        True, "--scheduler/--no-scheduler", help="Run the 7am job and wake checks."
    ),
    reload_on_change: bool = typer.Option(False, "--reload", help="Development only."),
    verbose: bool = typer.Option(
        False, "--verbose", help="DEBUG logging to the log file and, if there is one, stderr."
    ),
) -> None:
    """Run the local service: API, SSE and the morning schedule."""
    import hashlib
    import logging
    import platform
    import sys

    from . import first_launch
    from .api.app import create_app
    from .api.security import ensure_token
    from .logs import FORMAT as LOG_FORMAT
    from .logs import setup_file_logging
    from .storage.db import get_connection
    from .storage.migrate import migrate

    settings = get_settings()
    settings.ensure_dirs()
    if port:
        settings = settings.model_copy(update={"api_port": port})

    # Before anything that can fail. Under `cosw.exe` there is no stdout and no
    # stderr (see the uvicorn note below), so without this every traceback --
    # including the one `api/unhandled.py` tells the user to go and read -- is
    # written to nowhere.
    level = logging.DEBUG if verbose else logging.INFO
    log_file = setup_file_logging(settings.log_dir, level=level)
    # stderr is None under cosw.exe, so there is no console to echo to there.
    if verbose and sys.stderr is not None:
        echo = logging.StreamHandler(sys.stderr)
        echo.setFormatter(logging.Formatter(LOG_FORMAT))
        logging.getLogger().addHandler(echo)
    # One line at startup, so the file is never ambiguously empty and so the
    # moment the service came up is on the record. That timestamp is not
    # decoration: the logon task starts the service and the app together, and
    # "which came up first" is exactly the question a cold-start failure
    # raises. uvicorn runs at `log_level="warning"` and would otherwise say
    # nothing at all on a healthy boot.
    logging.getLogger(__name__).info(
        "Chief of Staff %s starting on %s:%s (scheduler %s) os=%s build=%s arch=%s python=%s",
        __version__,
        settings.api_host, settings.api_port, "on" if scheduler else "off",
        sys.platform, platform.version(), platform.machine(), platform.python_version(),
    )

    # Migrations here as well as in `cos setup`, because the two are reached by
    # different routes and only one of them is the installer's. The logon task
    # runs a bare `cosw.exe serve` (`service.py`), so a data directory deleted
    # after install -- or restored from a backup predating a migration --
    # reaches this with no schema at all. `connect()` then creates an empty file
    # rather than failing, and the result is a server that binds, answers
    # `/health` 200, and 500s on every route that touches a table. Measured on
    # exactly that shape: `/status`, `/tasks` and `/sources` all 500 while
    # `/health` went on reporting the service fine.
    #
    # Free when there is nothing to do -- `pending()` is empty and no table is
    # touched -- so this is not gated on a "first run" guess. After the log
    # handler on purpose: under `cosw.exe` there is no console, and "what did
    # the service change about my database" belongs on the record.
    #
    # Deliberately not inside `api.create_app`: every other caller of that is a
    # test with its own fixture control over the database, and a factory that
    # silently migrated would take that away.
    first_launch.back_up_database(settings)
    applied = migrate(get_connection(settings.db_path))
    if applied:
        logging.getLogger(__name__).info(
            "applied %d migration(s): %s",
            len(applied), ", ".join(f"{m.version:03d} {m.name}" for m in applied),
        )

    token = ensure_token()
    # Never printed, not even a prefix. The UI reads it from the credential
    # store; a human never needs to see it, and a terminal is a place secrets
    # go to be scrolled back to later.
    digest = hashlib.sha256(token.encode()).hexdigest()[:12]

    console.print(
        f"[green]Chief of Staff[/green] on http://{settings.api_host}:{settings.api_port}"
    )
    console.print(
        f"[dim]token sha256[:12]={digest} len={len(token)} "
        f"(read from Credential Manager)[/dim]"
    )
    console.print(
        f"[dim]briefing at {settings.briefing_hour:02d}:00 {settings.timezone}"
        f"{'' if scheduler else ' (scheduler disabled)'}[/dim]"
    )
    # Named here so the path is discoverable from a terminal run too, where it
    # is otherwise the one configuration nobody needs it in.
    console.print(
        f"[dim]log: {log_file}[/dim]" if log_file
        else "[yellow]no log file -- could not write to "
             f"{settings.log_dir}[/yellow]"
    )
    # Only when something changed. A line on every start would train the reader
    # to skip it, and this is worth noticing: it means the schema was behind.
    if applied:
        console.print(f"[dim]schema: applied {len(applied)} migration(s)[/dim]")

    import uvicorn

    first_launch.register_login_agent(settings)
    api = create_app(settings, with_scheduler=scheduler)
    config = uvicorn.Config(
        api,
        host=settings.api_host,
        port=settings.api_port,
        log_level="debug" if verbose else "warning",
        # The *absence* of a config, not a quiet one. uvicorn's default
        # DEFAULT_LOGGING_CONFIG builds a `DefaultFormatter`, whose `__init__`
        # calls `sys.stdout.isatty()` to decide about colour -- and under
        # `cosw.exe` (a `gui-scripts` entry point, i.e. pythonw) `sys.stdout`
        # is `None`. The result is
        # `AttributeError: 'NoneType' object has no attribute 'isatty'`,
        # raised before the port is ever bound and written to a stderr that
        # does not exist either -- a service that is simply never there, with
        # no message anywhere saying why. `Config.configure_logging` guards on
        # `if self.log_config is not None`, so `None` skips `dictConfig`
        # entirely and the formatter is never constructed.
        #
        # The rule for `None` stdio is narrower than "the task gets no
        # handles", and the difference matters to anyone writing a test for
        # this: measured, pythonw gets `None` *unless the parent explicitly
        # hands it a pipe or a file* -- it is `None` even under
        # CREATE_NEW_CONSOLE, where valid handles demonstrably exist. So
        # launching it from a shell (which supplies a pipe) hides the bug
        # completely, which is how this shipped. See `tests/test_logs.py`.
        #
        # Do not "improve" this into a dict: a logging config that is merely
        # quiet still constructs the formatter and still crashes. Issue #27
        # owns giving this a real config, and must keep it handle-safe.
        log_config=None,
        reload=reload_on_change,
        timeout_graceful_shutdown=10,
    )
    server = uvicorn.Server(config)

    def request_shutdown() -> None:
        server.should_exit = True

    api.state.request_shutdown = request_shutdown
    server.run()


_MARK = {
    "ok": "[green]ok[/green]",
    "warn": "[yellow]warn[/yellow]",
    "missing": "[red]missing[/red]",
    "failed": "[red]FAIL[/red]",
}


def _readiness_table(report: Readiness, title: str) -> Table:
    table = Table("check", "status", "detail", title=title)
    for step in report.steps:
        detail = step.detail
        if step.remedy and step.state.value != "ok":
            detail = f"{detail} -- [cyan]{step.remedy}[/cyan]"
        table.add_row(step.name, _MARK[step.state.value], detail)
    return table


@app.command()
def doctor(
    offline: bool = typer.Option(
        False, "--offline", help="Skip checks that contact Lemonade or a source."
    ),
) -> None:
    """Check whether this machine is actually set up, and say what is missing.

    Not just paths and TLS. Those pass on a machine with no credentials, no
    Lemonade and no scopes -- which is exactly the machine most likely to run
    this command, and exactly the one it used to report green on.
    """
    from . import readiness

    settings = get_settings()
    report = readiness.check(settings, with_network=not offline)

    table = _readiness_table(report, "cos doctor")
    # Context, not checks: these cannot fail, and a row that never fails is
    # noise in a list whose job is to show what has.
    table.add_row("timezone", "", settings.timezone)
    console.print(table)

    try:
        from .net.tls import ssl_context

        ssl_context()
    except Exception as exc:  # pragma: no cover -- environment-specific
        console.print(f"[red]tls: {exc}[/red]")

    if report.ready:
        warnings = [s for s in report.outstanding]
        if warnings:
            console.print(
                f"[yellow]Usable, with {len(warnings)} warning(s) above.[/yellow]"
            )
        else:
            console.print("[green]Ready.[/green]")
        return

    blocked = [s for s in report.steps if s.blocking]
    console.print(
        f"[red]Not ready: {len(blocked)} step(s) incomplete.[/red] "
        "Run [cyan]cos setup[/cyan] to work through them."
    )
    raise typer.Exit(1)


@app.command()
def setup() -> None:
    """Work through first-run setup, doing what can be done unattended.

    Idempotent: safe to re-run, and designed to be. Signing in is interactive
    by nature, so this fixes what it can, then names the exact command for
    each thing it cannot -- rather than opening a browser nobody asked for.
    """
    from . import readiness
    from .storage.db import get_connection
    from .storage.migrate import migrate

    settings = get_settings()
    settings.ensure_dirs()

    # Migrations first and unconditionally: every later check reads the
    # database, and a pending migration makes their failures meaningless.
    applied = migrate(get_connection(settings.db_path))
    if applied:
        console.print(f"[green]Applied {len(applied)} migration(s).[/green]")

    report = readiness.check(settings)
    console.print(_readiness_table(report, "cos setup"))

    if report.ready and not report.outstanding:
        console.print("[green]Ready. Try `cos sync`, then `cos serve`.[/green]")
        return

    console.print("\n[bold]What is left[/bold]")
    for step in report.outstanding:
        colour = "yellow" if step.state.value == "warn" else "red"
        console.print(f"  [{colour}]{step.name}[/{colour}]: {step.detail}")
        if step.remedy:
            console.print(f"      [cyan]{step.remedy}[/cyan]")

    if report.ready:
        console.print(
            "\n[yellow]Usable now -- the items above reduce what the app sees "
            "rather than stopping it.[/yellow]"
        )
        return
    console.print("\nRe-run [cyan]cos setup[/cyan] once those are done.")
    raise typer.Exit(1)


service_app = typer.Typer(
    help="Run the service at logon, so the 7am briefing does not need a terminal.",
    no_args_is_help=True,
)
app.add_typer(service_app, name="service")


@service_app.command("install")
def service_install() -> None:
    """Register a Windows logon task that runs `cos serve`.

    Replaces an existing registration rather than failing on one, so this is
    safe to re-run -- `install.ps1` does, and so does anyone who has moved the
    virtualenv and needs the task to point somewhere new.
    """
    from . import service
    from .errors import ConfigError
    from .platforms import MACOS

    try:
        command = service.install()
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    console.print(
        f"[green]Registered[/green] the {service.TASK_NAME} task "
        f"for {service.current_user()}."
    )
    console.print(f"  runs {command} serve at logon, with no console window")
    if MACOS:
        console.print("It is running now, and starts again at each login.")
        return
    console.print(
        "It is not running yet -- it starts at the next logon, or now with "
        f"[cyan]schtasks /Run /TN {service.TASK_NAME}[/cyan]."
    )


@service_app.command("remove")
def service_remove() -> None:
    """Delete the logon task. The service keeps running until it is stopped."""
    from . import service

    if service.remove():
        console.print(f"Removed the {service.TASK_NAME} task.")
        return
    console.print(f"[yellow]No {service.TASK_NAME} task was registered.[/yellow]")


@service_app.command("status")
def service_status() -> None:
    """Whether the logon task exists, and what it runs."""
    from . import service

    current = service.state()
    table = Table("field", "value", title=f"{service.TASK_NAME} task")
    table.add_row("registered", "[green]yes[/green]" if current.registered else "[red]no[/red]")
    if current.registered:
        table.add_row("status", current.status or "unknown")
        table.add_row("runs", current.command or "unknown")
    elif current.detail:
        table.add_row("detail", current.detail)
    console.print(table)
    if not current.registered:
        console.print("Register it with [cyan]cos service install[/cyan].")


index_app = typer.Typer(help="The retrieval index.", no_args_is_help=True)
app.add_typer(index_app, name="index")

docs_app = typer.Typer(help="Local documents in watched folders.", no_args_is_help=True)
app.add_typer(docs_app, name="docs")

eval_app = typer.Typer(help="Measure retrieval quality.", no_args_is_help=True)
app.add_typer(eval_app, name="eval")


def _embedder() -> tuple[ModelRouter, str]:
    """(embed callable, model name) from a live Lemonade, or exit saying why.

    ``get`` rather than ``ensure_random``, unlike ``_supervisor`` and
    ``_lemonade_cli``. Those two *start* a server and so define the key; this
    only attaches to one somebody else started, and minting here is actively
    destructive: a running Lemonade authenticates against the key it was given
    at launch, so writing a new one makes that instance permanently unreachable
    to every part of the app -- the index build, the desktop backend, voice --
    until it is restarted by hand. Nothing says so; calls just start coming
    back 401, which surfaces as "Lemonade is not running".

    That is not hypothetical. The stored key was observed replaced by a fresh
    ``token_urlsafe(32)`` four times in one session, each time stranding a
    healthy server, and each time inside a command that only wanted to *read*
    it. The underlying empty read is not reproducible -- 200 sequential reads,
    a backgrounded read and a read under concurrent load all returned the
    value -- so this does not claim to fix the cause. It makes the cause
    survivable, and it makes the next occurrence diagnosable: with no mint on
    this path, "Lemonade is not running" plus an intact stored key means the
    server really is down, and an intact key with a 401 means the read failed.
    """
    from .api.paths import bundle_root
    from .auth.secrets import SecretStore
    from .models.lemonade import Bundle, LemonadeSupervisor
    from .models.router import ModelRouter

    settings = get_settings()
    api_key = SecretStore().get("lemonade.api_key")
    supervisor = LemonadeSupervisor(
        Bundle(bundle_root()),
        api_key=api_key or "",
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
    )
    existing = supervisor.find_existing()
    if existing is None or not existing.base_url:
        if not api_key:
            console.print(
                "[red]No Lemonade API key is stored.[/red] Run `cos lemonade start` "
                "to start one and mint a key."
            )
            raise typer.Exit(1)
        console.print("[red]Lemonade is not running.[/red] Start it, or use --backend fts5.")
        raise typer.Exit(1)

    router = ModelRouter(
        existing.base_url, settings.models, api_key=api_key, prepare_models=True
    )
    return router, settings.models.embedding_model


@index_app.command("status")
def index_status() -> None:
    """How much of the item store has a current embedding."""
    from .storage.db import get_connection
    from .storage.vectors_repo import ItemVectorsRepo

    settings = get_settings()
    settings.ensure_dirs()
    conn = get_connection(settings.db_path)
    model = settings.models.embedding_model
    current, total = ItemVectorsRepo(conn).coverage(model)

    table = Table("field", "value", title="retrieval index")
    table.add_row("embedding model", model)
    table.add_row("dimensions", str(settings.models.embedding_dim))
    table.add_row("items", str(total))
    colour = "green" if current == total else "yellow"
    table.add_row("embedded and current", f"[{colour}]{current}[/{colour}]")
    if current < total:
        table.add_row("stale or missing", f"{total - current}  (run `cos index build`)")
    console.print(table)


@index_app.command("build")
def index_build(
    limit: int = typer.Option(0, "--limit", help="Stop after this many items. 0 = all."),
) -> None:
    """Embed every item that has no current vector.

    Incremental: an item whose content has not changed since it was embedded is
    skipped, so running this twice costs one query the second time.
    """
    from .connectors.files_images import pictures_for_item
    from .search.indexer import index_vectors
    from .storage.db import get_connection

    settings = get_settings()
    settings.ensure_dirs()
    conn = get_connection(settings.db_path)
    router, model = _embedder()

    console.print(f"Embedding with [cyan]{model}[/cyan]...")
    # The picture source is supplied here rather than imported by the indexer:
    # knowing that a `files` item key names a document on disk is this layer's
    # business, not the indexer's. A model that cannot see simply fails every
    # image batch and the text is indexed exactly as before.
    outcome = index_vectors(
        conn,
        router.embed,
        model,
        limit=limit,
        pictures=pictures_for_item,
        embed_images=router.embed_images,
    )

    if outcome.embedded:
        console.print(f"[green]Embedded {outcome.embedded}[/green] in {outcome.batches} batches.")
    if outcome.shortened:
        console.print(
            f"[yellow]{outcome.shortened} were truncated further[/yellow] to fit the "
            f"server's per-input token limit."
        )
    if outcome.failed:
        # The reason travels on the outcome, not only the event bus: `emit` is
        # a no-op with no subscriber, so a CLI run would otherwise report a
        # count and no cause.
        console.print(f"[red]{outcome.failed} failed.[/red] {outcome.error}")
        raise typer.Exit(1)
    if not outcome.embedded:
        console.print("Nothing to do -- every item already has a current vector.")


@docs_app.command("crawl")
def docs_crawl(
    folder: str = typer.Option("", help="Crawl this folder instead of the configured ones."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report what would be indexed."),
) -> None:
    """Walk the watched folders and index documents that changed."""
    from .connectors.base import FetchContext, ScopeRef
    from .connectors.files import FilesConnector
    from .time_utils import Window, utc_now

    connector = FilesConnector()
    scopes: tuple[ScopeRef, ...] = ()
    if folder:
        scopes = (ScopeRef(kind="folder", value=folder),)
    else:
        from .storage.db import get_connection
        from .storage.scopes_repo import ScopesRepo

        scopes_repo = ScopesRepo(get_connection(get_settings().db_path))
        scopes = tuple(
            ScopeRef(kind=s.kind, value=s.value, weight=s.weight)
            for s in scopes_repo.list("files", enabled_only=True)
            if s.kind == "folder"
        )
    if not scopes:
        console.print(
            "[yellow]No folders configured.[/yellow] Add one with\n"
            '  [cyan]cos scopes add files folder "C:\\Users\\you\\OneDrive\\Projects"[/cyan]'
        )
        raise typer.Exit(1)

    now = utc_now()
    # The window is irrelevant to a filesystem -- a file is current or it is
    # not, and `files` ignores it -- but FetchContext requires one.
    window = Window(start=now, end=now, lookback_hours=0, reason="manual")
    result = connector.fetch(FetchContext(window=window, me="", scopes=scopes))

    stats = result.stats
    console.print(
        f"Found [cyan]{stats.get('found', 0)}[/cyan] documents: "
        f"[green]{stats.get('changed', 0)} new or changed[/green], "
        f"{stats.get('unchanged', 0)} unchanged."
    )
    for reason, count in sorted(stats.get("skipped", {}).items(), key=lambda kv: -kv[1]):
        console.print(f"  skipped {count:>6} - {reason}")
    for reason, count in sorted(stats.get("reasons", {}).items(), key=lambda kv: -kv[1]):
        console.print(f"  [yellow]unreadable {count:>3}[/yellow] - {reason}")
    if result.error:
        console.print(f"[red]{result.error}[/red]")

    if dry_run:
        console.print("\n[dim]--dry-run: nothing written.[/dim]")
        return
    if not result.items:
        console.print("Nothing to store.")
        return

    from .briefing.collect import persist
    from .storage.db import get_connection
    from .storage.items_repo import ItemsRepo

    items_repo = ItemsRepo(get_connection(get_settings().db_path))
    write, _, _ = persist(result.items, items_repo, run_id=f"docs-{now:%Y%m%dT%H%M%S}")
    console.print(
        f"Stored: [green]{write.inserted} new[/green], {write.updated} updated, "
        f"{write.unchanged} unchanged. "
        f"Embed them with [cyan]cos index build[/cyan]."
    )


@docs_app.command("status")
def docs_status() -> None:
    """What the document index holds, and what it could not read."""
    from .storage.db import get_connection

    conn = get_connection(get_settings().db_path)
    rows = conn.execute(
        "SELECT kind, COUNT(*) n, SUM(body != '') readable FROM items "
        "WHERE source = 'files' GROUP BY kind ORDER BY n DESC"
    ).fetchall()
    if not rows:
        console.print("No documents indexed. Run [cyan]cos docs crawl[/cyan].")
        return

    table = Table(title="Local documents")
    table.add_column("Kind")
    table.add_column("Indexed", justify="right")
    table.add_column("With text", justify="right")
    for row in rows:
        table.add_row(row["kind"], str(row["n"]), str(row["readable"]))
    console.print(table)

    unreadable = conn.execute(
        "SELECT json_extract(raw_json, '$.unextractable') reason, COUNT(*) n FROM items "
        "WHERE source = 'files' AND reason != '' GROUP BY reason ORDER BY n DESC"
    ).fetchall()
    if unreadable:
        console.print("\nCould not read:")
        for row in unreadable:
            console.print(f"  {row['n']:>4}  {row['reason']}")


@eval_app.command("retrieval")
def eval_retrieval(
    backend: str = typer.Option("all", "--backend", help="like, fts5, vector, hybrid, or all."),
    k: int = typer.Option(5, "--k", help="Depth to score at."),
    # str, not Path: pathlib is only imported under TYPE_CHECKING here, and
    # typer resolves annotations at runtime.
    seed: str = typer.Option("", "--seed", help="Seed file. Defaults to the synthetic set."),
    live: bool = typer.Option(False, "--live", help="Score against cos.db, not the fixture."),
    show: bool = typer.Option(False, "--show", help="Print what each query returned."),
) -> None:
    """Score retrieval backends against queries whose answers are known.

    By default this is entirely self-contained: a fixture corpus, a fixture
    seed set, no Lemonade and no live data, so the numbers are the same on
    every machine. `--live` scores the real index instead, using a seed file
    whose expected keys name real items.
    """
    import tempfile
    from pathlib import Path

    from . import evals, search

    seeds = evals.load(Path(seed) if seed else None)
    if live or not seeds.self_contained:
        from .storage.db import get_connection

        settings = get_settings()
        settings.ensure_dirs()
        conn = get_connection(settings.db_path)
        missing = evals.check_against(conn, seeds)
        if missing:
            # Every backend scores zero on a query whose answers were never
            # indexed, which reads as "retrieval is broken" rather than "this
            # seed file is stale". Say which it is.
            console.print(
                f"[red]{len(missing)} expected item(s) are not in the database.[/red] "
                f"The seed file is stale, or `cos sync` has not run: {', '.join(missing[:5])}"
            )
            raise typer.Exit(1)
    else:
        # A throwaway database per run: the fixture corpus is rebuilt from the
        # seed file every time, so a stale eval.db can never quietly score.
        conn = evals.materialise(seeds, Path(tempfile.mkdtemp()))

    names = list(search.NAMES) if backend == "all" else [backend]
    embed: object | None = None
    model = ""
    if any(n in ("vector", "hybrid") for n in names):
        try:
            router, model = _embedder()
        except typer.Exit:
            if backend != "all":
                raise
            console.print("[yellow]Skipping vector backends: Lemonade unreachable.[/yellow]")
            names = [n for n in names if n not in ("vector", "hybrid")]

    using_live = live or not seeds.self_contained
    console.print(
        f"\n[bold]{seeds.name}[/bold] -- {len(seeds.queries)} queries, k={k}, "
        f"{'live index' if using_live else f'{len(seeds.corpus)} fixture items'}"
    )

    # A vector backend with nothing embedded returns no hits, which would land
    # in the table as 0.00 and read as "semantic search is bad" rather than
    # "semantic search never ran". Build the fixture's vectors here -- it is a
    # throwaway database, so there is nothing else that could have built them.
    if embed is not None and names != [n for n in names if n not in ("vector", "hybrid")]:
        from .storage.vectors_repo import ItemVectorsRepo

        current, total = ItemVectorsRepo(conn).coverage(model)
        if current < total and not using_live:
            console.print(f"Embedding {total - current} fixture items with [cyan]{model}[/cyan]...")
            from .search.indexer import index_vectors

            outcome = index_vectors(conn, router.embed, model)
            if outcome.failed:
                console.print(f"[red]{outcome.failed} items failed to embed.[/red]")
        elif current < total:
            console.print(
                f"[yellow]Only {current} of {total} items are embedded.[/yellow] "
                f"Run `cos index build` first, or the vector scores below mean nothing."
            )

    table = Table("backend", "coverage", "mrr", "hit rate", "misses", title="retrieval")
    reports = []
    for name in names:
        built = search.build(name, embed=embed, model=model)  # type: ignore[arg-type]
        report = evals.run(conn, built, seeds.queries, k=k)
        reports.append(report)
        if report.error:
            table.add_row(name, "[red]error[/red]", "-", "-", report.error[:40])
            continue
        table.add_row(
            name,
            f"{report.coverage:.2f}",
            f"{report.mrr:.2f}",
            f"{report.hit_rate:.2f}",
            ", ".join(s.query_id for s in report.misses) or "-",
        )
    console.print(table)

    # Ranked by hit rate, not coverage. Coverage is `found / expected`, which
    # is a recall measure and only means something when every expected item
    # has to be found. A query like "how do I join the Lemonade standup" has
    # ~15 equally correct answers -- the same recurring invite -- and finding
    # one of them is a complete success, yet coverage would cap at k/15 and
    # report a working backend as failing. Hit rate asks "did it find an
    # answer", which is right in both cases and identical to coverage when
    # each query expects exactly one item.
    #
    # Ties are reported as ties. `max` returns the first of equal values, and
    # silently calling that "best" is how `fts5` was the default for months on
    # the strength of a three-way tie nobody looked at.
    usable = [r for r in reports if not r.error]
    if usable:
        top = max(r.hit_rate for r in usable)
        winners = [r.backend for r in usable if r.hit_rate == top]
        if len(winners) == 1:
            console.print(f"Best hit rate: [green]{winners[0]}[/green] at {top:.2f}")
        else:
            console.print(
                f"[yellow]Tied[/yellow] at {top:.2f} hit rate: {', '.join(winners)} "
                "-- not a result; widen the seed set before choosing."
            )

    if show:
        _show_answers(conn, seeds, [r for r in reports if not r.error])


def _show_answers(
    conn: sqlite3.Connection, seeds: SeedSet, reports: list[Report]
) -> None:
    """Per query, what each backend actually returned.

    The scores say which backend is better; only this says why. A miss is
    rarely interesting on its own -- what beat the right answer is.
    """
    titles = {
        str(row["item_key"]): str(row["title"])
        for row in conn.execute("SELECT item_key, title FROM items")
    }

    # Explicit width and no soft wrapping: a ranked list that reflows mid-row
    # is unreadable, and the whole point of this output is to be scanned.
    for seed in seeds.queries:
        console.print(f'\n[bold]{seed.id}[/bold]  "{seed.query}"', no_wrap=True)
        wanted = ", ".join(seed.expected) or "(nothing)"
        console.print(f"  [dim]want:[/dim] {wanted}", no_wrap=True)

        for report in reports:
            score = next((s for s in report.scores if s.query_id == seed.id), None)
            if score is None:
                continue
            mark = "[green]hit [/green]" if score.hit else "[red]MISS[/red]"
            console.print(
                f"  {report.backend:7}{mark} cov={score.coverage:.2f}", no_wrap=True
            )
            if not score.top:
                console.print("          [dim](nothing returned)[/dim]", no_wrap=True)
            for rank, key in enumerate(score.top, 1):
                right = key in seed.expected
                colour = "green" if right else "dim"
                title = titles.get(key, "")[:44]
                console.print(
                    f"          [{colour}]{rank}. {title:<44}{'<-' if right else ''}[/{colour}]",
                    no_wrap=True,
                )


if __name__ == "__main__":  # pragma: no cover
    app()
