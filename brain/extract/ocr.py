"""OCR via the tesseract CLI (opt-in: `ocr = true`). Used for scanned PDF pages and images."""

from __future__ import annotations

import functools
import shutil
import subprocess
from pathlib import Path

from . import Segment

WANTED_LANGS = ("eng", "aze")


@functools.cache
def langs() -> str | None:
    """'eng+aze' (whatever subset is installed), or None if tesseract is missing."""
    if not shutil.which("tesseract"):
        return None
    out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True).stdout.split()
    have = [lang for lang in WANTED_LANGS if lang in out]
    return "+".join(have) or None


def ocr_png(png: bytes) -> str:
    lang = langs()
    if lang is None:
        return ""
    r = subprocess.run(["tesseract", "stdin", "stdout", "-l", lang, "--psm", "3"],
                       input=png, capture_output=True, timeout=300)
    return r.stdout.decode("utf-8", errors="replace")


def extract_image(path: Path) -> list[Segment]:
    return [Segment(ocr_png(path.read_bytes()), "page", 1, 1, None)]
