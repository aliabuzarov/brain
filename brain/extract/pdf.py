"""PDF: one segment per page; heading = nearest table-of-contents entry at or before the page."""

from __future__ import annotations

import bisect
from pathlib import Path

import pymupdf

from . import Segment

pymupdf.TOOLS.mupdf_display_errors(False)  # malformed PDFs are common; don't spam stderr


MIN_TEXT = 20  # chars; below this a page is treated as scanned


def extract(path: Path, ocr: bool = False) -> list[Segment]:
    segs: list[Segment] = []
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            return []
        toc = [(page, title.strip()) for _lvl, title, page, *_ in doc.get_toc(simple=True) if page > 0]
        toc.sort(key=lambda t: t[0])
        toc_pages = [p for p, _ in toc]
        for i, page in enumerate(doc, start=1):
            text = page.get_text("text", flags=pymupdf.TEXT_DEHYPHENATE | pymupdf.TEXT_PRESERVE_WHITESPACE)
            if ocr and len(text.strip()) < MIN_TEXT:
                from .ocr import ocr_png

                text = ocr_png(page.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY).tobytes("png"))
            k = bisect.bisect_right(toc_pages, i) - 1
            segs.append(Segment(text, "page", i, i, toc[k][1] if k >= 0 else None, page.get_label() or None))
    return segs
