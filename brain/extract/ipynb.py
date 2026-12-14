"""Jupyter notebooks: one segment per markdown/code cell; markdown `#` lines set the heading."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import Segment

_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.M)


def extract(path: Path) -> list[Segment]:
    nb = json.loads(path.read_text(encoding="utf-8"))
    segs: list[Segment] = []
    heading = None
    for i, cell in enumerate(nb.get("cells", []), start=1):
        if cell.get("cell_type") not in ("markdown", "code"):
            continue
        src = cell.get("source", "")
        text = "".join(src) if isinstance(src, list) else src
        if cell["cell_type"] == "markdown" and (hs := _HEADING.findall(text)):
            heading = hs[-1].strip()
        segs.append(Segment(text, "cell", i, i, heading))
    return segs
