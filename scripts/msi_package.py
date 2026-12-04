# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Author per-user MSI resources with stable component and registry identities."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

REGISTRY = r"Software\AMD\ChiefOfStaff\Installer"


def harvest_resources(payload: Path, *, canonical: bool = False) -> tuple[str, str]:
    """Own every backend/setup file, without embedding checkout-specific GUIDs."""
    references: list[str] = []

    def identity(kind: str, relative: Path) -> tuple[str, str]:
        generation = "msi-canonical" if canonical else "msi"
        key = f"com.amd.chiefofstaff/{generation}/{kind}/{relative.as_posix().casefold()}"
        name = kind + hashlib.sha256(key.encode()).hexdigest()[:32]
        return name, str(uuid5(NAMESPACE_URL, key))

    def component(parent: ET.Element, kind: str, relative: Path) -> ET.Element:
        name, guid = identity(kind, relative)
        result = ET.SubElement(parent, "Component", Id=name, Guid=guid, Win64="yes")
        ET.SubElement(result, "Condition").text = f'COS_LAYOUT = "{2 if canonical else 1}"'
        ET.SubElement(
            result,
            "RegistryValue",
            Root="HKCU",
            Key=REGISTRY + (r"\CanonicalFiles" if canonical else r"\Files"),
            Name=name,
            Type="integer",
            Value="1",
            KeyPath="yes",
        )
        references.append(name)
        return result

    def directory(relative: Path) -> ET.Element:
        identifier, _ = identity("Dir", relative)
        element = ET.Element("Directory", Id=identifier, Name=relative.name)
        owner = component(element, "Folder", relative)
        ET.SubElement(
            owner, "RemoveFolder", Id="Remove" + identifier, Directory=identifier, On="uninstall"
        )
        for path in sorted((payload / relative).iterdir(), key=lambda p: p.name.casefold()):
            child = relative / path.name
            if path.is_dir():
                element.append(directory(child))
            elif path.is_file():
                owner = component(element, "File", child)
                file_id, _ = identity("Payload", child)
                ET.SubElement(
                    owner,
                    "File",
                    Id=file_id,
                    Source=str(path.resolve()),
                    Name=path.name,
                    KeyPath="no",
                )
        return element

    elements = [directory(Path(name)) for name in ("backend", "setup")]
    resources = "\n".join(ET.tostring(e, encoding="unicode") for e in elements)
    refs = "\n".join(f'<ComponentRef Id="{name}" />' for name in references)
    return resources, refs


def write_template(payload: Path, template: Path, destination: Path) -> None:
    resources, references = harvest_resources(payload)
    canonical_resources, canonical_references = harvest_resources(payload, canonical=True)
    text = template.read_text(encoding="utf-8")
    for marker, value in (
        ("<!-- COS_RESOURCES -->", resources),
        ("<!-- COS_CANONICAL_RESOURCES -->", canonical_resources),
        ("<!-- COS_RESOURCE_REFS -->", references + "\n" + canonical_references),
    ):
        if text.count(marker) != 1:
            raise ValueError(f"MSI template needs exactly one {marker}")
        text = text.replace(marker, value)
    # The MSI action helper is embedded, not an installed application dependency.
    helper = str((payload / "CosMsiActions.exe").resolve())
    text = text.replace(
        "__COS_ACTION_HELPER__", helper.replace("&", "&amp;").replace('"', "&quot;")
    )
    preflight = str((payload / "CosMsiPreflight.dll").resolve())
    text = text.replace("__COS_PREFLIGHT__", preflight.replace("&", "&amp;").replace('"', "&quot;"))
    destination.write_text(text, encoding="utf-8")
