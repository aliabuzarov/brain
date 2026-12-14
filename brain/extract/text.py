"""Markdown / plain text: one segment per paragraph with line range; tracks `#` headings."""

from __future__ import annotations

import re
from pathlib import Path

from . import Segment

_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")


def read_text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1254", errors="replace")  # Turkish/Azerbaijani-Latin legacy encoding


def extract(path: Path) -> list[Segment]:
    lines = read_text(path).splitlines()
    is_md = path.suffix.lower() != ".txt"
    segs: list[Segment] = []
    heading = None
    in_fence = False
    start = None  # 0-based index of current paragraph's first line

    def flush(end: int) -> None:
        nonlocal start
        if start is not None:
            segs.append(Segment("\n".join(lines[start:end]), "line", start + 1, end, heading))
            start = None

    for i, line in enumerate(lines):
        if is_md and line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if is_md and not in_fence and (m := _HEADING.match(line)):
            flush(i)
            heading = m.group(1)
            start = i
        elif not line.strip() and not in_fence:
            flush(i)
        elif start is None:
            start = i
    flush(len(lines))
    return segs
