# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""MSI resources need stable ownership and per-user registry key paths."""

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def authoring():
    spec = importlib.util.spec_from_file_location("msi_package", ROOT / "scripts/msi_package.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_payload(root: Path):
    (root / "backend/_internal").mkdir(parents=True)
    (root / "setup").mkdir()
    (root / "backend/cos.exe").write_bytes(b"runtime")
    (root / "backend/_internal/quoted & file.dll").write_bytes(b"dependency")
    (root / "setup/install.ps1").write_text("exit 0")


def test_every_payload_file_is_owned_and_uses_a_user_registry_key(tmp_path: Path):
    make_payload(tmp_path)
    directories, references = authoring().harvest_resources(tmp_path)
    tree = ET.fromstring("<Root>" + directories + "</Root>")
    files = tree.findall(".//File")
    assert {Path(f.attrib["Source"]).name for f in files} == {
        "cos.exe",
        "quoted & file.dll",
        "install.ps1",
    }
    components = tree.findall(".//Component")
    assert len({c.attrib["Guid"] for c in components}) == len(components)
    for component in components:
        key = component.find("RegistryValue[@KeyPath='yes']")
        assert key is not None and key.attrib["Root"] == "HKCU"
        assert component.attrib["Id"] in references


def test_component_identity_survives_another_checkout_or_version(tmp_path: Path):
    first, second = tmp_path / "build one", tmp_path / "build two"
    make_payload(first)
    make_payload(second)
    a, a_refs = authoring().harvest_resources(first)
    b, b_refs = authoring().harvest_resources(second)

    def identities(xml):
        return [
            (c.attrib["Id"], c.attrib["Guid"])
            for c in ET.fromstring("<Root>" + xml + "</Root>").iter("Component")
        ]

    assert identities(a) == identities(b)
    assert a_refs == b_refs


def test_migrated_payload_has_disjoint_component_and_registry_ownership(tmp_path: Path):
    make_payload(tmp_path)
    legacy, _ = authoring().harvest_resources(tmp_path)
    canonical, _ = authoring().harvest_resources(tmp_path, canonical=True)
    old = ET.fromstring("<Root>" + legacy + "</Root>")
    new = ET.fromstring("<Root>" + canonical + "</Root>")
    assert {c.attrib["Guid"] for c in old.iter("Component")}.isdisjoint(
        c.attrib["Guid"] for c in new.iter("Component")
    )

    def markers(tree):
        return {(r.attrib["Key"], r.attrib["Name"]) for r in tree.iter("RegistryValue")}

    assert markers(old).isdisjoint(markers(new))
    assert {Path(f.attrib["Source"]).name for f in old.iter("File")} == {
        Path(f.attrib["Source"]).name for f in new.iter("File")
    }
    for tree, generation in ((old, "1"), (new, "2")):
        assert all(
            c.find("Condition").text == f'COS_LAYOUT = "{generation}"'
            for c in tree.iter("Component")
        )


def test_custom_ui_is_separate_and_explicitly_linked():
    template = (ROOT / "packaging/installer.wxs").read_text(encoding="utf-8")
    fragment = (ROOT / "packaging/cos-installer-ui.wxs").read_text(encoding="utf-8")
    assert "SPDX-License-Identifier: MS-RL" in template
    assert "SPDX-License-Identifier: MIT" in fragment
    product = ET.fromstring(template)
    custom = ET.fromstring(fragment)
    assert product.find(".//{*}UI") is None
    assert custom.find(".//{*}UIRef") is None
    ui = custom.find("./{*}Fragment/{*}UI")
    assert ui is not None
    assert {dialog.attrib["Id"] for dialog in ui.findall("{*}Dialog")} >= {
        "CosMaintenanceDlg",
        "CosDataDlg",
    }
    assert {ref.attrib["Id"] for ref in product.findall(".//{*}UIRef")} >= {
        "WixUI_InstallDir",
        ui.attrib["Id"],
    }
