# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Isolated experiment: can we index and search OneDrive documents?

Deliberately standalone. Writes to its own SQLite file under .dev-docs/ and
never opens cos.db, so a bad run here cannot disturb the real index. It does
reuse the real `chunks_for` and the real Lemonade embedder, because the point
is to find out what the shipping pipeline would do with these files -- a
reimplementation would measure the wrong thing.

  crawl   walk a folder, extract text, store rows (no model needed)
  index   embed everything pending
  search  semantic + keyword over what was indexed
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

# AGENTS.md #20: a Windows console is cp1252, and real documents are full of
# arrows and curly quotes. The shipping CLI does this in `_force_utf8`.
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from chief_of_staff.search.indexer import chunks_for  # noqa: E402
from chief_of_staff.storage.vectors_repo import pack, unpack  # noqa: E402

DB = Path(__file__).resolve().parent / "docs.db"

# Only what a person would call a document. The OneDrive tree here holds 20,787
# files and ~16,500 of them are ML build artifacts (.onnx, .npy, .xmodel,
# .turnkeybuild); an allowlist is the difference between 800 files and 20,000.
EXTENSIONS = {".pptx", ".pptm", ".docx", ".pdf", ".xlsx", ".md", ".txt"}

# Folders that are output, cache or vendored code rather than someone's work.
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode",
    "site-packages", "dist", "build", ".cache", ".pytest_cache", ".mypy_cache",
}

# A folder holding this many files of one machine-generated type is a dataset
# or a build tree, not a document folder.
DATASET_MARKERS = {".onnx", ".npy", ".bin", ".xmodel", ".turnkeybuild", ".weight", ".bias", ".pb"}
DATASET_THRESHOLD = 20

MAX_BYTES = 40 * 1024 * 1024
MAX_CHARS = 200_000


def schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS docs (
          doc_key      TEXT PRIMARY KEY,
          path         TEXT NOT NULL,
          title        TEXT NOT NULL,
          kind         TEXT NOT NULL,
          body         TEXT NOT NULL DEFAULT '',
          modified_at  REAL NOT NULL,
          size_bytes   INTEGER NOT NULL,
          content_hash TEXT NOT NULL,
          extract_ms   INTEGER NOT NULL DEFAULT 0,
          error        TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS doc_vectors (
          doc_key      TEXT NOT NULL,
          chunk_index  INTEGER NOT NULL,
          model        TEXT NOT NULL,
          dim          INTEGER NOT NULL,
          vec          BLOB NOT NULL,
          content_hash TEXT NOT NULL,
          PRIMARY KEY (doc_key, chunk_index)
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts
          USING fts5(doc_key UNINDEXED, title, body, tokenize='porter unicode61');
        """
    )
    conn.commit()


# ---------- extraction ----------

def from_docx(path: Path) -> str:
    import docx

    document = docx.Document(str(path))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def from_pptx(path: Path) -> str:
    from pptx import Presentation

    deck = Presentation(str(path))
    parts: list[str] = []
    for number, slide in enumerate(deck.slides, start=1):
        slide_parts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                slide_parts.append(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        slide_parts.append(" | ".join(cells))
        # Speaker notes carry the argument a slide only gestures at.
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None and notes.text.strip():
                slide_parts.append(f"(notes) {notes.text.strip()}")
        if slide_parts:
            parts.append(f"[slide {number}] " + "\n".join(slide_parts))
    return "\n\n".join(parts)


def from_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    parts = []
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            parts.append(f"[page {number}] {text}")
    return "\n\n".join(parts)


def from_xlsx(path: Path) -> str:
    import openpyxl

    book = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    parts = []
    for sheet in book.worksheets:
        rows = []
        for row in sheet.iter_rows(values_only=True):
            cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
            if cells:
                rows.append(" | ".join(cells))
            if len(rows) >= 400:
                break
        if rows:
            parts.append(f"[sheet {sheet.title}]\n" + "\n".join(rows))
    book.close()
    return "\n\n".join(parts)


def from_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


EXTRACTORS = {
    ".docx": from_docx,
    ".pptx": from_pptx,
    ".pptm": from_pptx,
    ".pdf": from_pdf,
    ".xlsx": from_xlsx,
    ".md": from_text,
    ".txt": from_text,
}


def looks_like_dataset(folder: Path) -> bool:
    try:
        counts: dict[str, int] = {}
        for entry in folder.iterdir():
            if entry.is_file():
                suffix = entry.suffix.lower()
                if suffix in DATASET_MARKERS:
                    counts[suffix] = counts.get(suffix, 0) + 1
                    if counts[suffix] >= DATASET_THRESHOLD:
                        return True
    except OSError:
        return False
    return False


def walk(root: Path) -> list[Path]:
    found: list[Path] = []
    skipped_dirs = 0
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        if looks_like_dataset(folder):
            skipped_dirs += 1
            continue
        for entry in entries:
            try:
                if entry.is_dir():
                    if entry.name in SKIP_DIRS or entry.name.startswith("."):
                        continue
                    stack.append(entry)
                elif entry.suffix.lower() in EXTENSIONS:
                    if entry.name.startswith("~$"):
                        continue  # Office lock file
                    found.append(entry)
            except OSError:
                continue
    print(f"  skipped {skipped_dirs} dataset-looking folders")
    return found


def crawl(root: Path, limit: int) -> None:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    schema(conn)

    print(f"walking {root}")
    started = time.time()
    files = walk(root)
    print(f"  {len(files)} candidate documents in {time.time() - started:.1f}s")
    if limit:
        files = files[:limit]
        print(f"  limited to {len(files)}")

    stats: dict[str, dict[str, int]] = {}
    for index, path in enumerate(files, start=1):
        suffix = path.suffix.lower()
        bucket = stats.setdefault(suffix, {"ok": 0, "failed": 0, "empty": 0, "chars": 0, "ms": 0})
        try:
            stat = path.stat()
        except OSError:
            bucket["failed"] += 1
            continue
        if stat.st_size > MAX_BYTES:
            bucket["failed"] += 1
            continue

        key = str(path)
        content_hash = hashlib.sha256(f"{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()[:16]
        row = conn.execute("SELECT content_hash FROM docs WHERE doc_key = ?", (key,)).fetchone()
        if row is not None and row["content_hash"] == content_hash:
            continue

        begin = time.time()
        error = ""
        text = ""
        try:
            text = EXTRACTORS[suffix](path)[:MAX_CHARS]
        except Exception as exc:  # noqa: BLE001 - cataloguing failures is the point
            error = f"{type(exc).__name__}: {exc}"[:200]
        elapsed = int((time.time() - begin) * 1000)

        if error:
            bucket["failed"] += 1
        elif not text.strip():
            bucket["empty"] += 1
        else:
            bucket["ok"] += 1
            bucket["chars"] += len(text)
        bucket["ms"] += elapsed

        conn.execute(
            """INSERT INTO docs (doc_key, path, title, kind, body, modified_at,
                                 size_bytes, content_hash, extract_ms, error)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(doc_key) DO UPDATE SET
                 body=excluded.body, modified_at=excluded.modified_at,
                 size_bytes=excluded.size_bytes, content_hash=excluded.content_hash,
                 extract_ms=excluded.extract_ms, error=excluded.error""",
            (key, str(path), path.stem, suffix.lstrip("."), text, stat.st_mtime,
             stat.st_size, content_hash, elapsed, error),
        )
        conn.execute("DELETE FROM docs_fts WHERE doc_key = ?", (key,))
        if text.strip():
            conn.execute(
                "INSERT INTO docs_fts (doc_key, title, body) VALUES (?,?,?)",
                (key, path.stem, text),
            )
        if index % 50 == 0:
            conn.commit()
            print(f"  {index}/{len(files)}")
    conn.commit()

    print("\n  type      ok  failed  empty   avg KB   avg ms")
    for suffix in sorted(stats):
        s = stats[suffix]
        total = s["ok"] + s["failed"] + s["empty"]
        avg_kb = (s["chars"] / s["ok"] / 1024) if s["ok"] else 0
        avg_ms = (s["ms"] / total) if total else 0
        print(f"  {suffix:6} {s['ok']:6} {s['failed']:7} {s['empty']:6} {avg_kb:8.1f} {avg_ms:8.0f}")
    conn.close()


# ---------- embedding ----------

def embedder():
    from chief_of_staff.auth.secrets import SecretStore
    from chief_of_staff.api.paths import bundle_root
    from chief_of_staff.config import get_settings
    from chief_of_staff.models.lemonade import Bundle, LemonadeSupervisor
    from chief_of_staff.models.router import ModelRouter

    settings = get_settings()
    supervisor = LemonadeSupervisor(
        Bundle(bundle_root()),
        api_key=SecretStore().ensure_random("lemonade.api_key"),
        preferred_port=settings.lemonade.preferred_port,
        attach_ports=tuple(settings.lemonade.attach_ports),
    )
    existing = supervisor.find_existing()
    if existing is None or not existing.base_url:
        raise SystemExit("Lemonade is not running")
    router = ModelRouter(
        existing.base_url, settings.models, api_key=SecretStore().get("lemonade.api_key")
    )
    return router.embed, settings.models.embedding_model


def index(limit: int, kinds: str = "") -> None:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    schema(conn)
    embed, model = embedder()
    print(f"model: {model}")

    sql = """SELECT d.doc_key, d.title, d.body, d.content_hash, d.kind FROM docs d
              WHERE d.body != '' AND NOT EXISTS (
                SELECT 1 FROM doc_vectors v WHERE v.doc_key = d.doc_key
                  AND v.model = ? AND v.content_hash = d.content_hash)"""
    params: list[object] = [model]
    if kinds:
        wanted = [k.strip() for k in kinds.split(",") if k.strip()]
        sql += f" AND d.kind IN ({','.join('?' * len(wanted))})"
        params.extend(wanted)
    rows = conn.execute(sql, params).fetchall()
    if limit:
        rows = rows[:limit]
    print(f"pending: {len(rows)} documents")
    if not rows:
        return

    plans = [(r, chunks_for(r["title"], r["body"])) for r in rows]
    total_chunks = sum(len(c) for _, c in plans)
    biggest = max(plans, key=lambda p: len(p[1]))
    print(f"chunks: {total_chunks} (avg {total_chunks / len(plans):.1f}/doc, "
          f"max {len(biggest[1])} in {Path(biggest[0]['doc_key']).name})")

    embedded = failed = written = shortened = 0
    started = time.time()
    BATCH = 16
    queue: list[tuple[sqlite3.Row, list[str]]] = []
    size = 0

    def flush(group: list[tuple[sqlite3.Row, list[str]]]) -> None:
        nonlocal embedded, failed, written, shortened
        if not group:
            return
        texts = [t for _, parts in group for t in parts]
        try:
            vectors = embed(texts)
        except Exception as exc:  # noqa: BLE001
            print(f"    batch of {len(texts)} failed, halving: {str(exc)[:110]}")
            try:
                vectors = embed([t[: len(t) // 2] for t in texts])
                shortened += len(group)
            except Exception as exc2:  # noqa: BLE001
                failed += len(group)
                print(f"    retry failed: {str(exc2)[:110]}")
                return
        cursor = 0
        for row, parts in group:
            conn.execute("DELETE FROM doc_vectors WHERE doc_key = ?", (row["doc_key"],))
            for position in range(len(parts)):
                values = vectors[cursor + position]
                conn.execute(
                    """INSERT INTO doc_vectors (doc_key, chunk_index, model, dim, vec, content_hash)
                       VALUES (?,?,?,?,?,?)""",
                    (row["doc_key"], position, model, len(values), pack(values), row["content_hash"]),
                )
                written += 1
            cursor += len(parts)
            embedded += 1
        conn.commit()

    for row, parts in plans:
        if queue and size + len(parts) > BATCH:
            flush(queue)
            print(f"  {embedded}/{len(plans)} docs, {written} vectors, {time.time() - started:.0f}s")
            queue, size = [], 0
        queue.append((row, parts))
        size += len(parts)
    flush(queue)

    elapsed = time.time() - started
    print(f"\nembedded {embedded} docs / {written} chunks in {elapsed:.0f}s "
          f"({written / elapsed:.1f} chunks/s), {failed} failed, {shortened} shortened")
    conn.close()


# ---------- search ----------

def search(query: str, k: int) -> None:
    import numpy as np

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    schema(conn)
    embed, model = embedder()

    rows = conn.execute(
        "SELECT doc_key, dim, vec FROM doc_vectors WHERE model = ? ORDER BY doc_key, chunk_index",
        (model,),
    ).fetchall()
    if not rows:
        raise SystemExit("nothing embedded yet")
    dim = int(rows[0]["dim"])
    matrix = np.frombuffer(b"".join(bytes(r["vec"]) for r in rows), dtype=np.float32).reshape(
        len(rows), dim
    )
    keys = [str(r["doc_key"]) for r in rows]

    began = time.time()
    vector = np.asarray(embed([query])[0], dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1)
    scores = (matrix @ vector) / (np.where(norms == 0, 1, norms) * np.linalg.norm(vector))

    best: dict[str, float] = {}
    for position in np.argsort(-scores):
        key = keys[int(position)]
        if key not in best:
            best[key] = float(scores[int(position)])
        if len(best) >= k:
            break
    elapsed = (time.time() - began) * 1000

    print(f'\nquery: "{query}"   [{len(rows)} chunks, {len(set(keys))} docs, {elapsed:.0f}ms]\n')
    print("MEANING")
    for rank, (key, score) in enumerate(best.items(), start=1):
        row = conn.execute("SELECT title, kind, body FROM docs WHERE doc_key = ?", (key,)).fetchone()
        snippet = " ".join(row["body"][:160].split())
        print(f"  {rank}. [{score:.3f}] {row['title']}  ({row['kind']})")
        print(f"     {Path(key).parent.name}/  -- {snippet[:110]}...")

    terms = " OR ".join(f'"{t}"' for t in query.split())
    print("\nWORDS (bm25)")
    try:
        hits = conn.execute(
            "SELECT doc_key, bm25(docs_fts) AS score FROM docs_fts WHERE docs_fts MATCH ? "
            "ORDER BY score LIMIT ?",
            (terms, k),
        ).fetchall()
        for rank, hit in enumerate(hits, start=1):
            row = conn.execute(
                "SELECT title, kind FROM docs WHERE doc_key = ?", (hit["doc_key"],)
            ).fetchone()
            print(f"  {rank}. [{hit['score']:.2f}] {row['title']}  ({row['kind']})")
        if not hits:
            print("  (none)")
    except sqlite3.OperationalError as exc:
        print(f"  fts error: {exc}")
    conn.close()


def status() -> None:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    schema(conn)
    total = conn.execute("SELECT COUNT(*) c FROM docs").fetchone()["c"]
    withtext = conn.execute("SELECT COUNT(*) c FROM docs WHERE body != ''").fetchone()["c"]
    errors = conn.execute("SELECT COUNT(*) c FROM docs WHERE error != ''").fetchone()["c"]
    vectors = conn.execute("SELECT COUNT(*) c FROM doc_vectors").fetchone()["c"]
    docs_embedded = conn.execute("SELECT COUNT(DISTINCT doc_key) c FROM doc_vectors").fetchone()["c"]
    print(f"docs {total}  with text {withtext}  extract errors {errors}")
    print(f"embedded {docs_embedded} docs / {vectors} chunks")
    print(f"db {DB.stat().st_size / 1024 / 1024:.1f} MB" if DB.exists() else "")
    print("\nby kind:")
    for row in conn.execute(
        "SELECT kind, COUNT(*) n, SUM(body != '') ok, SUM(error != '') bad "
        "FROM docs GROUP BY kind ORDER BY n DESC"
    ):
        print(f"  {row['kind']:6} {row['n']:5}  text {row['ok']:5}  errors {row['bad']:4}")
    rows = conn.execute(
        "SELECT kind, error, COUNT(*) n FROM docs WHERE error != '' "
        "GROUP BY kind, substr(error,1,40) ORDER BY n DESC LIMIT 10"
    ).fetchall()
    if rows:
        print("\ntop extract errors:")
        for row in rows:
            print(f"  {row['n']:4}x [{row['kind']}] {row['error'][:95]}")
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("crawl"); c.add_argument("root"); c.add_argument("--limit", type=int, default=0)
    i = sub.add_parser("index"); i.add_argument("--limit", type=int, default=0)
    i.add_argument("--kinds", default="")
    s = sub.add_parser("search"); s.add_argument("query"); s.add_argument("-k", type=int, default=5)
    sub.add_parser("status")
    args = parser.parse_args()

    if args.cmd == "crawl":
        crawl(Path(args.root), args.limit)
    elif args.cmd == "index":
        index(args.limit, args.kinds)
    elif args.cmd == "search":
        search(args.query, args.k)
    else:
        status()
