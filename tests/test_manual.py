# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise the same revision, content, and offline boundaries used by GET /manual."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from chief_of_staff import manual
from chief_of_staff.api.app import create_app
from chief_of_staff.config import Settings

PNG = b"\x89PNG\r\n\x1a\nexample image"
INDEX = b"- [Second](manual/b.md)\n- [First](manual/a.md)"
FILES = {
    manual.INDEX: INDEX,
    "docs/manual/b.md": b"# Second\n![Settings](../images/settings.png)",
    "docs/manual/a.md": b"# First\n![Screenshot](../images/settings.png)",
    "docs/images/settings.png": PNG,
}


def test_refresh_reads_one_revision_and_keeps_complete_previous_snapshot(tmp_path, respx_mock):
    revision = "a" * 40
    head = respx_mock.get(f"{manual.REPO_API}/git/ref/heads/main")
    head.respond(json={"object": {"sha": revision}})

    for path, data in FILES.items():
        respx_mock.get(
            f"{manual.REPO_API}/contents/{path}", params={"ref": revision}
        ).respond(content=data)
    fresh = manual.load_manual(tmp_path)
    assert not fresh.cached
    assert [s.title for s in fresh.sections] == ["Second", "First"]
    assert fresh.images == {"docs/images/settings.png": manual._image_url(PNG)}
    assert len(respx_mock.calls) == 1 + len(FILES)
    assert manual.load_manual(tmp_path) == fresh
    assert len(respx_mock.calls) == 2 + len(FILES)

    new_revision = "b" * 40
    head.respond(json={"object": {"sha": new_revision}})
    for path, data in FILES.items():
        route = respx_mock.get(
            f"{manual.REPO_API}/contents/{path}", params={"ref": new_revision}
        )
        if path.endswith(".png"):
            route.respond(503)
        elif path.endswith("b.md"):
            route.respond(content=data + b"\nUpdated.")
        else:
            route.respond(content=data)
    fallback = manual.load_manual(tmp_path)
    assert fallback == fresh.model_copy(update={"cached": True})
    head.mock(side_effect=httpx.ConnectError("offline"))
    assert manual.load_manual(tmp_path) == fallback


@pytest.mark.parametrize(
    ("index", "section", "image"),
    [
        (b"- [Secret](manual/../../credentials.md)", b"", PNG),
        (b"- [External](https://other.example/read.md)", b"", PNG),
        (INDEX, b"![](../images/../../secret.png)", PNG),
        (INDEX, b"![](https://other.example/file.png)", PNG),
        (INDEX, b"![](../images/settings.png)", b"<svg></svg>"),
    ],
)
def test_untrusted_file_reference_or_image_is_rejected(index, section, image):
    files = {**FILES, manual.INDEX: index, "docs/manual/b.md": section,
             "docs/images/settings.png": image}
    with pytest.raises(manual.ManualUnavailable):
        manual._assemble(files.__getitem__)


def test_manual_route_uses_packaged_docs_offline_and_handles_missing_bundle(
    tmp_path, monkeypatch, respx_mock
):
    settings = Settings(data_dir=tmp_path, api_port=8765)
    monkeypatch.setattr("chief_of_staff.api.security.current_token", lambda: "secret")
    monkeypatch.setattr(manual.sys, "_MEIPASS", str(tmp_path), raising=False)
    for path, data in FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(data)
    respx_mock.get(f"{manual.REPO_API}/git/ref/heads/main").mock(
        side_effect=httpx.ConnectError("private transport details")
    )
    app = create_app(settings, with_scheduler=False)
    assert len(respx_mock.calls) == 0
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/manual").status_code == 401
        assert len(respx_mock.calls) == 0
        headers = {"Authorization": "Bearer secret"}
        response = client.get("/manual", headers=headers)
        assert response.status_code == 200
        assert response.json()["cached"] is True
        assert response.json()["sections"][0]["path"] == "docs/manual/b.md"
        (tmp_path / manual.INDEX).unlink()
        failure = client.get("/manual", headers=headers)
        assert failure.status_code == 503
        assert "private transport details" not in failure.text


def test_development_preview_uses_the_checkout_manual(monkeypatch, tmp_path):
    monkeypatch.setenv("COS_DEV_MANUAL", "1")

    def remote_must_not_run(previous):
        raise AssertionError("The development preview should use the checkout manual")

    monkeypatch.setattr(manual, "_remote", remote_must_not_run)
    result = manual.load_manual(tmp_path)
    settings = next(
        section for section in result.sections if section.path == "docs/manual/settings.md"
    )
    assert "Stop backend when the app closes" in settings.markdown
