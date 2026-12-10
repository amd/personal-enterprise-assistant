# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Connectors.

Importing this package registers every connector as a side effect, so
``registry.build_all()`` sees them without the caller importing each module.
"""

from . import (  # noqa: F401
    files,
    github,
    gmail,
    hackernews,
    jira,
    onenote,
    outlook_calendar,
    outlook_mail,
    shared,
    teams,
)
from .base import (
    AuthState,
    AuthStatus,
    Connector,
    FetchContext,
    FetchResult,
    Item,
    Outcome,
    ScopeRef,
    Signals,
)
from .registry import (
    build,
    build_all,
    build_configured,
    fetch_all,
    registered_names,
    safe_auth,
    safe_fetch,
)

__all__ = [
    "AuthState",
    "AuthStatus",
    "Connector",
    "FetchContext",
    "FetchResult",
    "Item",
    "Outcome",
    "ScopeRef",
    "Signals",
    "build",
    "build_all",
    "build_configured",
    "fetch_all",
    "registered_names",
    "safe_auth",
    "safe_fetch",
]
