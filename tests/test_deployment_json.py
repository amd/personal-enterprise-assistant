# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
import json
from pathlib import Path

import pytest

from chief_of_staff.deployment import ProfileError, load_deployment, read_deployment

ROOT = Path(__file__).resolve().parents[1]


def test_profile_order_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr("chief_of_staff.deployment._requires_installed_profile", lambda: False)
    monkeypatch.delenv("COS_DEPLOYMENT_JSON", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("ProgramData", str(tmp_path / "machine"))
    assert [c.id for c in load_deployment().connections] == [
        "outlook",
        "gmail",
        "github",
        "jira-cloud",
        "hackernews",
    ]
    cloud = next(c for c in load_deployment().connections if c.type == "jira")
    assert cloud.auth_method == "cloud-api-token" and cloud.endpoint is None
    for name in ("machine", "local"):
        installed = tmp_path / name / "ChiefOfStaff" / "deployment.json"
        installed.parent.mkdir(parents=True)
        document = json.loads((ROOT / "docs/examples/deployment.json").read_text())
        document["connections"][0]["id"] = name
        installed.write_text(json.dumps(document))
        assert load_deployment().connections[0].id == name
    # A broken override must never quietly select a different credential destination.
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", "relative")
    with pytest.raises(ProfileError, match="absolute"):
        load_deployment()
    monkeypatch.setenv("COS_DEPLOYMENT_JSON", str(ROOT / "docs/examples/deployment.json"))
    assert [c.id for c in load_deployment().connections if c.type == "jira"] == [
        "north",
        "south",
    ]


def test_repeat_and_rename(tmp_path):
    path = ROOT / "docs/examples/deployment.json"
    original = read_deployment(path)
    northern, southern = original.connections[1:3]
    assert northern.endpoint == southern.endpoint and northern.id != southern.id
    doc = json.loads(path.read_text())
    doc["connections"].reverse()
    doc["connections"][1]["label"] = "Renamed"
    revised = tmp_path / "deployment.json"
    revised.write_text(json.dumps(doc))
    assert [c.id for c in read_deployment(revised).connections] == [
        c.id for c in reversed(original.connections)
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "http://bad.example.test"},
        {"endpoint": "https://name:DO_NOT_ECHO@bad.example.test"},
        {"endpoint": "https://safe.example.test?q=DO_NOT_ECHO"},
        {"endpoint": "https://safe.example.test:DO_NOT_ECHO"},
        {"apiKey": "DO_NOT_ECHO"},
        {"authMethod": "DO_NOT_ECHO"},
        {"signedUpdateRepository": "DO_NOT_ECHO"},
        {"tenantId": "wrong"},
    ],
)
def test_rejects_unsupported_settings_without_exposing_values(tmp_path, change):
    data = json.loads((ROOT / "docs/examples/deployment.json").read_text())
    data["connections"][1].update(change)
    path = tmp_path / "input.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ProfileError, match=r"connections\.1") as error:
        read_deployment(path)
    assert "DO_NOT_ECHO" not in str(error.value)


@pytest.mark.parametrize(
    "text,diagnostic",
    [
        ('{"schemaVersion":1,"schemaVersion":2,"connections":[]}', "duplicate"),
        ('{"schemaVersion":true,"connections":[]}', "schemaVersion"),
        ('{"schemaVersion":2,"connections":[]}', "schemaVersion"),
        (
            '{"schemaVersion":1,"connections":[{"id":"a","type":"gmail","label":"X",'
            '"authMethod":"app-password"},{"id":"a","type":"gmail","label":"Y",'
            '"authMethod":"app-password"}]}',
            "unique",
        ),
    ],
)
def test_invalid_profile_fails_closed(tmp_path, text, diagnostic):
    path = tmp_path / "deployment.json"
    path.write_text(text)
    with pytest.raises(ProfileError, match=diagnostic):
        read_deployment(path)


def test_missing_metadata_with_legacy_wrapper(tmp_path, monkeypatch):
    monkeypatch.delenv("COS_DEPLOYMENT_JSON", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramData", str(tmp_path))
    monkeypatch.setattr("chief_of_staff.deployment._requires_installed_profile", lambda: True)
    with pytest.raises(ProfileError, match="wrapper MSI"):
        load_deployment()


def test_a_mac_app_carries_its_distributor_s_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("COS_DEPLOYMENT_JSON", raising=False)
    monkeypatch.delenv("ProgramData", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr("chief_of_staff.platforms.MACOS", True)
    monkeypatch.setattr("chief_of_staff.deployment._requires_installed_profile", lambda: False)
    monkeypatch.setattr("sys.executable", str(tmp_path / "Resources/backend/cos"))
    document = json.loads((ROOT / "docs/examples/deployment.json").read_text())
    for folder, name in (("Resources", "app"), ("local/ChiefOfStaff", "user")):
        document["connections"][0]["id"] = name
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "deployment.json").write_text(json.dumps(document))
        if name == "app":  # Only a packaged app has one.
            assert load_deployment().connections[0].id == "outlook"
            monkeypatch.setattr("sys.frozen", True, raising=False)
        assert load_deployment().connections[0].id == name


def test_schema_snapshot_tracks_runtime():
    from chief_of_staff.deployment import DeploymentProfile

    assert json.loads((ROOT / "docs/examples/deployment.schema.json").read_text()) == (
        DeploymentProfile.model_json_schema()
    )
