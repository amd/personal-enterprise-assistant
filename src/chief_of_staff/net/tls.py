# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""TLS context backed by the OS trust store.

Not optional on a corporate network. The TLS-inspecting proxy here re-signs some
external domains with an internal CA that certifi does not carry, so httpx's
bundled bundle fails verification on those hosts while git, pip and winget --
which use the Windows store -- succeed. Confirmed in practice: reddit.com failed,
github.com did not, and which hosts are intercepted is not predictable in advance.

``truststore`` routes verification through the OS store, which is the same fix
already applied to ``uv`` on this machine via UV_SYSTEM_CERTS.
"""

from __future__ import annotations

import ssl
from functools import lru_cache

import truststore


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
