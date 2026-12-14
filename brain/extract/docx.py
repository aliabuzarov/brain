"""DOCX: one segment per paragraph/table (¶ index), heading from "Heading N"/"Title" styles."""

from __future__ import annotations

from pathlib import Path

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

from . import Segment


def extract(path: Path) -> list[Segment]:
    d = docx.Document(str(path))
    segs: list[Segment] = []
    heading = None
    for i, block in enumerate(d.iter_inner_content(), start=1):
        if isinstance(block, Paragraph):
            text = block.text
            style = (block.style.name or "") if block.style is not None else ""
            if style.startswith("Heading") or style == "Title":
                heading = text.strip() or heading
        elif isinstance(block, Table):
            text = "\n".join(" | ".join(c.text for c in row.cells) for row in block.rows)
        else:
            continue
        segs.append(Segment(text, "para", i, i, heading))
    return segs
