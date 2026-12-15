"""Text extraction with location metadata. All extractors open files read-only."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class Segment:
    """A piece of a file's text with where it lives.

    kind: "page" (PDF), "slide" (PPTX), "line" (text/code), "para" (DOCX), "cell" (ipynb).
    start/end: 1-based, inclusive (equal unless kind == "line"). For PDFs this is the physical
    page index (1-based, as Evince's -i expects); `label` is the printed page label, if any.
    """

    text: str
    kind: str
    start: int
    end: int
    heading: str | None = None
    label: str | None = None


CODE_SUFFIXES = {".py", ".cpp", ".cc", ".hpp", ".h", ".c", ".js", ".ts", ".sql", ".java", ".go", ".rs"}
TEXT_SUFFIXES = {".md", ".markdown", ".txt"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}  # only indexed when ocr = true
SUPPORTED = {".pdf", ".pptx", ".docx", ".ipynb"} | CODE_SUFFIXES | TEXT_SUFFIXES | IMAGE_SUFFIXES


def file_type(path: Path) -> str | None:
    s = path.suffix.lower()
    if s not in SUPPORTED:
        return None
    if s in CODE_SUFFIXES:
        return "code"
    if s in TEXT_SUFFIXES:
        return "md" if s != ".txt" else "txt"
    if s in IMAGE_SUFFIXES:
        return "image"
    return s[1:]


def extract(path: Path, ocr: bool = False) -> list[Segment]:
    ftype = file_type(path)
    if ftype == "pdf":
        from .pdf import extract as pdf_extract

        return [s for s in pdf_extract(path, ocr=ocr) if s.text.strip()]
    if ftype == "image":
        from .ocr import extract_image

        return [s for s in extract_image(path) if s.text.strip()] if ocr else []
    if ftype == "pptx":
        from .pptx import extract as fn
    elif ftype == "docx":
        from .docx import extract as fn
    elif ftype == "ipynb":
        from .ipynb import extract as fn
    elif ftype == "code":
        from .code import extract as fn
    elif ftype in ("md", "txt"):
        from .text import extract as fn
    else:
        raise ValueError(f"unsupported file type: {path}")
    return [s for s in fn(path) if s.text.strip()]


def format_location(kind: str, start: int, end: int, label: str | None = None,
                    sub_start: int | None = None, sub_end: int | None = None) -> str:
    """The one location formatter (CLI, TUI, Walker, `ask` citations).

    p. 142 (PDF 160) when the printed label differs from the physical page, else p. 160;
    slide 7; lines 10–40; cell 4, lines 2–5; ¶ 3–9. Ranges only occur for line/¶ chunks and
    for chunks indexed before chunker v2.
    """
    names = {"page": ("p.", "pp."), "slide": ("slide", "slides"), "line": ("line", "lines"),
             "para": ("¶", "¶"), "cell": ("cell", "cells")}[kind]
    out = f"{names[0]} {start}" if start == end else f"{names[1]} {start}–{end}"
    if kind == "page" and start == end and label and label != str(start):
        out = f"p. {label} (PDF {start})"
    if kind == "cell" and sub_start is not None:
        out += ", " + format_location("line", sub_start, sub_end if sub_end is not None else sub_start)
    return out
