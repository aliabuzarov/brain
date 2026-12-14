"""PPTX: one segment per slide (title as heading, all shape/table text + speaker notes)."""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from . import Segment


def _shape_text(shape) -> list[str]:
    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        return [t for s in shape.shapes for t in _shape_text(s)]
    if shape.has_text_frame:
        return [shape.text_frame.text]
    if getattr(shape, "has_table", False) and shape.has_table:
        return [" | ".join(c.text for c in row.cells) for row in shape.table.rows]
    return []


def extract(path: Path) -> list[Segment]:
    segs = []
    for i, slide in enumerate(Presentation(path).slides, start=1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None else None
        parts = [t for shape in slide.shapes for t in _shape_text(shape)]
        if slide.has_notes_slide and (notes := slide.notes_slide.notes_text_frame.text.strip()):
            parts.append("Notes: " + notes)
        segs.append(Segment("\n".join(parts), "slide", i, i, title or None))
    return segs
