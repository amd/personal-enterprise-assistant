# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Build both launchers against one collected dependency directory.
# ruff: noqa: F821 -- these names are supplied by PyInstaller's spec interpreter.
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata
from chief_of_staff.manual import INDEX, _assemble

root = Path(SPECPATH).parent
datas, binaries, hiddenimports = [], [], []
for package in (
    "chief_of_staff", "deepagents", "langchain", "langchain_core",
    "langchain_openai", "langchain_anthropic", "langchain_mcp_adapters",
    "langgraph", "mcp", "keyring.backends", "uvicorn", "truststore",
):
    data, binary, hidden = collect_all(package)
    datas += data
    binaries += binary
    hiddenimports += hidden
# Ship exactly the files the offline manual reads. The wider docs tree also
# contains distribution-specific screenshots that do not belong in the generic MSI.
manual = _assemble(lambda name: (root / name).read_bytes())
for name in [INDEX, *(section.path for section in manual.sections), *manual.images]:
    datas.append((str(root / name), str(Path(name).parent)))
datas += copy_metadata("chief-of-staff", recursive=True)
if sys.platform == "win32":
    hiddenimports += collect_submodules("win32ctypes")
    hiddenimports += ["win32timezone", "win32cred", "win32crypt", "win32job", "win32process"]
a = Analysis(
    [str(root / "packaging" / "backend_entry.py")],
    pathex=[str(root / "src")], datas=datas, binaries=binaries,
    hiddenimports=hiddenimports, excludes=["pytest", "tkinter", "IPython"],
)
# PEP 610 records the build environment's installation URL, including local
# checkout paths for editable installs. Runtime package discovery uses METADATA.
a.datas = [
    entry for entry in a.datas
    if not Path(entry[0]).as_posix().lower().endswith(".dist-info/direct_url.json")
]
sys.path.insert(0, str(root / "scripts"))
from backend_notices import write_backend_notices

notice = Path(a.tocfilename).with_name("PYTHON-NOTICES.txt")
write_backend_notices(a.scripts + a.pure + a.binaries + a.datas, notice)
a.datas.append((notice.name, str(notice), "DATA"))
pyz = PYZ(a.pure)
console = EXE(pyz, a.scripts, [], exclude_binaries=True, name="cos", console=True)
launchers = [console]
if sys.platform == "win32":
    # macOS opens no console window for a background process.
    launchers.append(EXE(pyz, a.scripts, [], exclude_binaries=True, name="cosw", console=False))
coll = COLLECT(*launchers, a.binaries, a.datas, name="backend")
