"""Source code: segments split at function/class boundaries, with line ranges.

Python uses `ast` (top-level defs and class methods). Other languages use a heuristic:
a block starts at a non-indented line that follows a blank line (or a comment above it).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from . import Segment
from .text import read_text

_COMMENT = re.compile(r"^\s*(//|#|--|/\*|\*|\*/)")


def _python_starts(src: str) -> list[tuple[int, str]] | None:
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return None
    starts: list[tuple[int, str]] = []
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    prev_def = False
    for node in tree.body:
        if not isinstance(node, defs):
            if prev_def:  # module-level code after a def shouldn't inherit its heading
                starts.append((node.lineno, None))
            prev_def = False
            continue
        prev_def = True
        if isinstance(node, defs):
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            starts.append((first, f"{kind} {node.name}"))
            if isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, defs):
                        sfirst = min([sub.lineno] + [d.lineno for d in sub.decorator_list])
                        starts.append((sfirst, f"class {node.name} › def {sub.name}"))
    return starts


def _heuristic_starts(lines: list[str]) -> list[tuple[int, str]]:
    starts: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        if not line.strip() or line[0].isspace() or line[0] in "})]" or _COMMENT.match(line):
            continue
        if i == 0 or not lines[i - 1].strip() or _COMMENT.match(lines[i - 1]):
            j = i  # include a comment block directly above
            while j > 0 and lines[j - 1].strip() and _COMMENT.match(lines[j - 1]):
                j -= 1
            starts.append((j + 1, line.strip().rstrip("{").strip()[:80]))
    return starts


def extract(path: Path) -> list[Segment]:
    src = read_text(path)
    lines = src.splitlines()
    starts = _python_starts(src) if path.suffix == ".py" else None
    if starts is None:
        starts = _heuristic_starts(lines)
    starts = sorted({s: h for s, h in starts}.items())  # dedupe by line, keep order
    if not starts or starts[0][0] != 1:
        starts.insert(0, (1, None))
    segs = []
    for k, (s, heading) in enumerate(starts):
        e = starts[k + 1][0] - 1 if k + 1 < len(starts) else len(lines)
        if e >= s:
            segs.append(Segment("\n".join(lines[s - 1:e]), "line", s, e, heading))
    return segs
