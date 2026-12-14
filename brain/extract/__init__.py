"""Text extraction with location metadata. All extractors open files read-only."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class Segment:
    """A piece of a file's text with where it lives.

    kind: "page" (PDF), "slide" (PPTX), "line" (text/code), "para" (DOCX), "cell" (ipynb).
    start/end: 1-based, inclusive (equal unless kind == "line").
    """

    text: str
    kind: str
    start: int
    end: int
    heading: str | None = None


CODE_SUFFIXES = {".py", ".cpp", ".cc", ".hpp", ".h", ".c", ".js", ".ts", ".sql", ".java", ".go", ".rs"}
TEXT_SUFFIXES = {".md", ".markdown", ".txt"}
SUPPORTED = {".pdf", ".pptx", ".docx", ".ipynb"} | CODE_SUFFIXES | TEXT_SUFFIXES


def file_type(path: Path) -> str | None:
    s = path.suffix.lower()
    if s not in SUPPORTED:
        return None
    if s in CODE_SUFFIXES:
        return "code"
    if s in TEXT_SUFFIXES:
        return "md" if s != ".txt" else "txt"
    return s[1:]


def extract(path: Path) -> list[Segment]:
    ftype = file_type(path)
    if ftype == "pdf":
        from .pdf import extract as fn
    elif ftype == "pptx":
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


def format_location(kind: str, start: int, end: int) -> str:
    label = {"page": ("p.", "pp."), "slide": ("slide", "slides"), "line": ("line", "lines"),
             "para": ("¶", "¶"), "cell": ("cell", "cells")}[kind]
    return f"{label[0]} {start}" if start == end else f"{label[1]} {start}–{end}"
