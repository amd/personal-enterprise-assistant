# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keep diagnostic capture ahead of CLI imports and settings hydration."""

from __future__ import annotations

import re
import sys


def _command(args: list[str] | None) -> str | None:
    # Only the subcommand name: later arguments can be search text or paths.
    argv = sys.argv[1:] if args is None else args
    first = next((a for a in argv if not a.startswith("-")), None)
    return first if first and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", first) else None


def main(args: list[str] | None = None) -> None:
    from .diagnostics import configure_from_environment, failure, record

    configure_from_environment()
    try:
        from .cli import app

        record("cli.imported", command=_command(args))
        app(args=args)
    except SystemExit as exc:
        if isinstance(exc.code, int) or exc.code is None:
            record("cli.exit", code=exc.code or 0)
        else:
            failure("cli.failed", exc)
        raise
    except BaseException as exc:
        failure("cli.failed", exc)
        raise
    finally:
        record("process.exit")
