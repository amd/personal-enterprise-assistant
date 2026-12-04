# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The reviewer's install, reproduced and then repaired, on real documents.

PR #151 was tested by somebody whose virtualenv predated the four extraction
packages. Five documents -- `.docx`, `.pptx`, `.pdf` and a `.txt` -- produced
five answers of the form *"I found Linux.docx, but the synced record has no
document text"*, while the `.txt` answered correctly. Every source reported
green throughout.

This reproduces that machine rather than describing it. The packages are
hidden from a *subprocess* by shadowing them on ``PYTHONPATH`` with stubs that
raise the genuine ``ModuleNotFoundError``, so the real CLI, the real connector
and the real storage path all run unmodified against real files out of the
corpus. Then the stubs are removed and the same crawl is run again.

What it has to show, in order:

1. the symptom -- documents stored with a title and no text;
2. that the run now *says so*, instead of reporting success;
3. that the second crawl re-reads them, which is the fix that matters: before
   it, installing the packages repaired nothing, because the first crawl had
   already recorded every file as current;
4. that a document which cannot be read now reaches the model with a reason.

    python -I .dev-docs/reviewer_repro.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sqlite3
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
VENV = ROOT / ".venv" / "Scripts"
SCRATCH = Path(os.environ["LOCALAPPDATA"]) / "ChiefOfStaff-repro"
DOCUMENTS = SCRATCH / "Team Docs"
STUBS = SCRATCH / "stubs"

# The reviewer's own set: one of each binary format, plus the plain-text file
# that was the only thing that worked.
WANTED = ("docx", "pptx", "pdf", "txt")


def env(*, hide_packages: bool) -> dict[str, str]:
    base = dict(os.environ)
    base["COS_DATA_DIR"] = str(SCRATCH)
    # fts5 needs no embedder, so nothing here depends on Lemonade being up.
    base["COS_MODELS__SEARCH_BACKEND"] = "fts5"
    base.pop("PYTHONPATH", None)
    if hide_packages:
        base["PYTHONPATH"] = str(STUBS)
    return base


def cos(*args: str, hide_packages: bool = False) -> str:
    done = subprocess.run(
        [str(VENV / "cos.exe"), *args],
        env=env(hide_packages=hide_packages),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode != 0:
        print(done.stdout[-2000:])
        print(done.stderr[-2000:], file=sys.stderr)
        raise SystemExit(f"`cos {' '.join(args)}` exited {done.returncode}")
    return done.stdout


def build_stubs() -> None:
    """A virtualenv that never installed them, as Python actually behaves.

    `PYTHONPATH` precedes site-packages, so these shadow the real packages for
    the child process only -- and they raise the identical exception the real
    absence would, which is what makes the failure path under test the real
    one rather than a mock of it.
    """
    STUBS.mkdir(parents=True, exist_ok=True)
    for module in ("docx", "pptx", "pypdf", "openpyxl"):
        (STUBS / f"{module}.py").write_text(
            f"raise ModuleNotFoundError({module!r}.join(('No module named \\'', '\\'')),"
            f" name={module!r})\n",
            encoding="utf-8",
        )


def real_documents() -> list[Path]:
    """Four documents out of the live index, by extension.

    Real files, because the bug is in what a reader does with one: a stub
    document would be read by code that is not the code that failed.
    """
    live = Path(os.environ["LOCALAPPDATA"]) / "ChiefOfStaff-docs" / "cos-v2.db"
    conn = sqlite3.connect(f"file:{live}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    picked: list[Path] = []
    for kind in WANTED:
        for row in conn.execute(
            "SELECT json_extract(raw_json, '$.path') AS p FROM items "
            "WHERE source='files' AND kind=? AND LENGTH(COALESCE(body,'')) > 400 "
            "LIMIT 20",
            (kind,),
        ):
            path = Path(str(row["p"]))
            if path.is_file() and path.stat().st_size < 8_000_000:
                picked.append(path)
                break
    conn.close()
    return picked


def report(label: str) -> list[sqlite3.Row]:
    conn = sqlite3.connect(SCRATCH / "cos-v2.db")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT title, kind, LENGTH(COALESCE(body,'')) AS chars, "
        "       COALESCE(json_extract(raw_json,'$.unextractable'),'') AS why, "
        "       COALESCE(json_extract(raw_json,'$.fingerprint'),'') AS fp "
        "  FROM items WHERE source='files' ORDER BY kind"
    ).fetchall()
    conn.close()
    print(f"\n{label}")
    print(f"  {'title':28} {'kind':5} {'chars':>7}  {'cached?':8} reason")
    for row in rows:
        cached = "yes" if row["fp"] else "NO"
        print(
            f"  {row['title'][:28]:28} {row['kind']:5} {row['chars']:>7}  "
            f"{cached:8} {row['why']}"
        )
    return rows


def what_the_model_sees(query: str) -> None:
    """The tool call, built exactly as the agent builds it."""
    sys.path.insert(0, str(ROOT / "src"))
    os.environ["COS_DATA_DIR"] = str(SCRATCH)
    os.environ["COS_MODELS__SEARCH_BACKEND"] = "fts5"
    from chief_of_staff.agent.tools.read import build_read_tools
    from chief_of_staff.storage.db import connect

    tools = {t.name: t for t in build_read_tools(connect(SCRATCH / "cos-v2.db"))}
    rows = json.loads(tools["search_items"].invoke({"query": query, "limit": 3}))
    for row in rows:
        kept = {k: v for k, v in row.items() if k in ("title", "not_readable", "where")}
        kept["text"] = (row.get("text") or "")[:60]
        print(f"  {json.dumps(kept, ensure_ascii=False)}")


def main() -> None:
    if SCRATCH.exists():
        shutil.rmtree(SCRATCH)
    DOCUMENTS.mkdir(parents=True)
    build_stubs()

    picked = real_documents()
    if len(picked) < len(WANTED):
        raise SystemExit(f"only found {[p.suffix for p in picked]} in the live index")
    for path in picked:
        shutil.copy2(path, DOCUMENTS / path.name)
    print("documents under test:")
    for path in picked:
        print(f"  {path.name}  ({path.stat().st_size:,} bytes)")

    cos("db", "migrate")

    print("\n" + "=" * 72)
    print("PASS 1 -- the reviewer's machine: four packages absent")
    print("=" * 72)
    print(cos("docs", "crawl", "--folder", str(DOCUMENTS), hide_packages=True).strip())
    report("after pass 1")

    print("\nwhat the model is handed:")
    what_the_model_sees(picked[0].stem)

    print("\n" + "=" * 72)
    print("PASS 2 -- the packages arrive; nothing else changes")
    print("=" * 72)
    print(cos("docs", "crawl", "--folder", str(DOCUMENTS)).strip())
    rows = report("after pass 2")

    print("\nwhat the model is handed:")
    what_the_model_sees(picked[0].stem)

    empty = [r["title"] for r in rows if r["chars"] == 0]
    print("\n" + "=" * 72)
    print("still empty after the repair:", empty or "nothing")
    print("=" * 72)


if __name__ == "__main__":
    main()
