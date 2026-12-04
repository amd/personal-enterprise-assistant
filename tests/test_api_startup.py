# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Saved data must be available without initializing the model SDK."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_saved_data_does_not_import_chat_sdk(tmp_path: Path) -> None:
    # A fresh interpreter matters: the main test suite imports OpenAI for
    # chat fixtures, which would conceal an eager startup import here.
    result = subprocess.run(
        [sys.executable, "-c", """
import sys
from fastapi.testclient import TestClient
from chief_of_staff.api.app import create_app
from chief_of_staff.api.security import require_token
from chief_of_staff.config import get_settings
from chief_of_staff.storage.db import get_connection
from chief_of_staff.storage.migrate import migrate

assert 'openai' not in sys.modules, 'Chat SDK loaded before any chat was requested'
settings = get_settings()
settings.ensure_dirs()
migrate(get_connection(settings.db_path))
app = create_app(settings, with_scheduler=False)
app.dependency_overrides[require_token] = lambda: None
with TestClient(app, base_url='http://127.0.0.1:8765') as client:
    for path in ('/health', '/tasks', '/chat/sessions', '/voice/config'):
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code)
assert 'openai' not in sys.modules, 'Chat SDK loaded before any chat was requested'
"""],
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("OTEL_")},
            "COS_DATA_DIR": str(tmp_path),
        },
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
