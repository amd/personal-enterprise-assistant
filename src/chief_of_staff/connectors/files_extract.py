# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Text out of documents, and the judgement of whether that text is prose.

Every extractor returns plain text with coarse location markers (``[slide 3]``,
``[page 12]``) left inline. They are cheap to produce, they survive chunking,
and they are what lets an answer say *where* in a 200-slide deck the claim came
from -- which is most of the difference between a citation and a filename.

Two failure modes were measured on a real corporate tree and are handled here
rather than at the call site, because both look like ordinary corruption:

* **Cloud hydration races.** 19 of 205 Office files failed their first read and
  succeeded on a retry moments later. OneDrive reports the file as local, the
  open begins, and the bytes are not there yet. ``files_rules.is_dataless``
  catches placeholders that *announce* themselves; this catches the rest.
* **Rights-protected files.** 18 were encrypted by a sensitivity label. These
  are OLE compound files wrapping an ``EncryptedPackage`` stream, so every ZIP
  reader reports "not a zip file" -- indistinguishable from damage unless the
  magic bytes are checked, and retrying forever is the alternative.

A third was found by a reviewer rather than measured here, and it is the reason
``Unextractable`` now says whether it is talking about the file or about the
machine. Every import below is deliberately lazy -- four packages are a lot to
pay for at startup when most installs index no documents -- and on a checkout
whose virtualenv predated them, *every* Office and PDF file failed with
``ModuleNotFoundError``, was stored as a title with no text, and had its
fingerprint cached so that installing the packages changed nothing. A fault in
the environment had been recorded as a verdict on 500 documents.
"""

from __future__ import annotations

import importlib
import time
from pathlib import Path

# OLE compound document. A sensitivity-labelled or password-protected OOXML
# file is one of these wrapping an encrypted payload, rather than the ZIP that
# the extension promises.
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# UTF-16LE "EncryptedPackage", the stream name in the OLE directory.
_ENCRYPTED_STREAM = b"E\x00n\x00c\x00r\x00y\x00p\x00t\x00e\x00d\x00P\x00a\x00c\x00k\x00a\x00g\x00e"

# Past this a document contributes more noise than signal, and the tail of a
# very long file is the least likely part to answer a question. DigUp reaches
# the same place from the other direction with its `maxChunks` cap.
MAX_CHARS = 200_000

# openpyxl will happily walk a million-row sheet. Past a few hundred rows a
# spreadsheet is data, not prose, and embedding it buys nothing.
MAX_SHEET_ROWS = 400


class Unextractable(Exception):
    """This file yielded no text.

    ``permanent`` says whose fault that is, and it is the whole difference
    between a cache and a trap. A sensitivity label or an unknown extension is
    a property of the *file*: nothing about this machine will change it, so the
    crawler may record the fingerprint and never open it again. A missing
    package or a file open in Word is a property of the *moment*, and recording
    that as a fingerprint means the document stays empty forever -- the next
    crawl sees a file it already has and skips it, with the library now
    installed and the lock long gone.
    """

    def __init__(self, reason: str, *, permanent: bool = True) -> None:
        super().__init__(reason)
        self.permanent = permanent


# The distribution that provides each lazily-imported module, so a failure can
# name the thing to install rather than the thing that was missing. `import
# docx` failing is not a useful instruction to anybody.
PACKAGES = {
    "docx": "python-docx",
    "pptx": "python-pptx",
    "pypdf": "pypdf",
    "openpyxl": "openpyxl",
}


def missing_libraries() -> list[str]:
    """Which extraction packages this interpreter cannot import.

    Asked once, by the crawler and by ``cos doctor``, because the same fact
    discovered per-file is unreadable: it arrives as one ``ModuleNotFoundError``
    per document, in a JSON column nobody looks at, while the app reports every
    source green. Asked here it is a single sentence naming what to install.

    **A real import, not ``find_spec``.** The cheaper question -- is there a
    spec for this name? -- is answered *yes* for a package whose files are on
    disk and which raises on import, and that is not a hypothetical: it is
    precisely what an interrupted ``uv pip install`` leaves behind, which is
    the case ``install.ps1`` consults this for. A guard weaker than the bug it
    guards against is worse than none, because it reports the all-clear.

    The cost is four imports, paid once per process: by ``cos doctor``, and by
    a crawl only on a pass that already failed to read something.
    """
    absent: list[str] = []
    for module, package in PACKAGES.items():
        try:
            importlib.import_module(module)
        except ImportError:
            absent.append(package)
    return absent


def classify_failure(path: Path) -> str:
    """Why a read failed, as a reason worth storing. "" means try again."""
    try:
        head = path.open("rb").read(8192)
    except OSError:
        return ""
    if head.startswith(_OLE_MAGIC):
        if _ENCRYPTED_STREAM in head:
            return "protected by a sensitivity label"
        return "an older Office format saved with a modern extension"
    return ""


def _from_docx(path: Path) -> str:
    import docx

    document = docx.Document(str(path))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _from_pptx(path: Path) -> str:
    from pptx import Presentation

    deck = Presentation(str(path))
    parts: list[str] = []
    for number, slide in enumerate(deck.slides, start=1):
        pieces: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                pieces.append(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        pieces.append(" | ".join(cells))
        # Speaker notes carry the argument a slide only gestures at, and they
        # are prose where the slide is bullets -- often the only embeddable
        # text on a diagram-heavy page.
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None and notes.text.strip():
                pieces.append(f"(notes) {notes.text.strip()}")
        if pieces:
            parts.append(f"[slide {number}] " + "\n".join(pieces))
    return "\n\n".join(parts)


def _from_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    parts = []
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            parts.append(f"[page {number}] {text}")
    return "\n\n".join(parts)


def _from_xlsx(path: Path) -> str:
    import openpyxl

    book = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        parts = []
        for sheet in book.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if cells:
                    rows.append(" | ".join(cells))
                if len(rows) >= MAX_SHEET_ROWS:
                    break
            if rows:
                parts.append(f"[sheet {sheet.title}]\n" + "\n".join(rows))
        return "\n\n".join(parts)
    finally:
        book.close()


def _from_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


EXTRACTORS = {
    ".docx": _from_docx,
    ".pptx": _from_pptx,
    ".pptm": _from_pptx,
    ".pdf": _from_pdf,
    ".xlsx": _from_xlsx,
    ".md": _from_text,
    ".markdown": _from_text,
    ".txt": _from_text,
}


def extract(path: Path, *, retry_delay: float = 0.4) -> str:
    """Text from one document. Raises ``Unextractable`` when retrying is futile.

    The retry is not defensive padding: it was measured to recover 19 of 205
    Office files on a OneDrive tree, every one of which the first attempt
    reported as a corrupt archive.
    """
    extractor = EXTRACTORS.get(path.suffix.lower())
    if extractor is None:
        raise Unextractable(f"no extractor for {path.suffix}")

    try:
        return extractor(path)[:MAX_CHARS]
    except ModuleNotFoundError as absent:
        # Caught before the generic handler below, because that one's verdict
        # would be wrong twice over: `classify_failure` would open a perfectly
        # healthy file, find a ZIP rather than an OLE wrapper, report "" for
        # "try again", and the retry would raise the identical import error a
        # second time -- arriving as `ModuleNotFoundError: No module named
        # 'docx'` against a document that is not the problem.
        package = PACKAGES.get(str(absent.name or ""), str(absent.name or "a library"))
        raise Unextractable(f"{package} is not installed", permanent=False) from absent
    except Exception as first:
        reason = classify_failure(path)
        if reason:
            raise Unextractable(reason) from first
        time.sleep(retry_delay)
        try:
            return extractor(path)[:MAX_CHARS]
        except Exception as second:
            # Not permanent, and that is a deliberate trade. What reaches here
            # is everything we could *not* identify -- a file locked by Word, a
            # share that dropped, genuine corruption -- and only the last of
            # those is about the file. Re-reading a corrupt document once per
            # sync costs a failed open; caching a lock costs the document.
            raise Unextractable(
                f"{type(second).__name__}: {str(second)[:160]}", permanent=False
            ) from second
