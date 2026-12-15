"""Turn extracted segments into ~600-token chunks with ~15% overlap.

Sizes are in characters (~4 chars/token for English, a bit less for Azerbaijani).
Segments are first cut into small *pieces* (never crossing a line/page boundary we need
to report), then pieces are packed into chunks. A heading change (new section, new
function) starts a new chunk once the current one is reasonably full.

Every chunk has one exact location: PDF pages, slides and notebook cells are never merged
(overlap stays within the unit); line chunks record every non-blank line they contain.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field

from .extract import Segment

CHUNKER_VERSION = 2  # bump when chunk boundaries/locations change; files are re-chunked incrementally
UNITS = ("page", "slide", "cell")  # a chunk never spans two of these

TARGET = 2400   # ~600 tokens
PIECE = 300     # max piece size; < OVERLAP so at least one piece always carries over
OVERLAP = 360   # ~15% of TARGET
MIN_FLUSH = int(TARGET * 0.4)  # don't start a new chunk on a heading change below this

_SPACES = re.compile(r"[ \t  -​  　]+")
_SENT = re.compile(r"(?<=[.!?;:])\s+")


@dataclass
class Piece:
    text: str
    start: int
    end: int
    heading: str | None
    label: str | None = None
    line: int | None = None  # number of the piece's first line (file line, or line within a cell)


@dataclass
class Chunk:
    text: str
    kind: str
    start: int
    end: int
    heading: str | None
    # (char offset in text, location) where each page/slide/cell or non-blank line begins, so
    # search can point at the exact line inside a chunk
    marks: list[tuple[int, int]] = field(default_factory=list)
    label: str | None = None      # printed PDF page label
    sub_start: int | None = None  # cell chunks: first/last non-blank line within the cell
    sub_end: int | None = None

    @property
    def embed_text(self) -> str:
        return f"{self.heading}\n{self.text}" if self.heading else self.text

    @property
    def hash(self) -> str:
        """Identifies identical content (incl. heading) across files for embedding reuse."""
        return hashlib.sha1(self.embed_text.encode()).hexdigest()


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def clean_prose(s: str) -> str:
    """Normalize PDF/slide text: NFC, odd unicode spaces, trailing spaces, blank-line runs."""
    s = _SPACES.sub(" ", nfc(s))
    s = "\n".join(line.strip() for line in s.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _hard_split(s: str, n: int) -> list[str]:
    out = []
    while len(s) > n:
        cut = s.rfind(" ", n // 2, n)
        cut = cut if cut > 0 else n
        out.append(s[:cut])
        s = s[cut:].lstrip()
    return out + [s] if s else out


def _line_groups(text: str, first: int) -> list[tuple[str, int, int]]:
    """Consecutive lines grouped into pieces of ≤ PIECE chars: (text, first line, last line)."""
    out: list[tuple[str, int, int]] = []
    lines = text.split("\n")
    group: list[str] = []
    gstart = first
    size = 0
    for i, line in enumerate(lines):
        ln = first + i
        if group and size + len(line) > PIECE:
            out.append(("\n".join(group), gstart, ln - 1))
            group, size = [], 0
        if not group:
            gstart = ln
        if len(line) > PIECE:  # e.g. a very long single line: split it, same line number
            if group:
                out.append(("\n".join(group), gstart, ln - 1))
            out += [(p, ln, ln) for p in _hard_split(line, PIECE)]
            group, size = [], 0
            continue
        group.append(line)
        size += len(line) + 1
    if group:
        out.append(("\n".join(group), gstart, first + len(lines) - 1))
    return out


def _pieces(seg: Segment) -> list[Piece]:
    h = nfc(seg.heading) if seg.heading else None
    out: list[Piece] = []
    if seg.kind == "line":  # code/text: keep exact line numbers and indentation
        return [Piece(t, a, b, h, line=a) for t, a, b in _line_groups(nfc(seg.text), seg.start)]
    if seg.kind == "cell":  # notebook cell: lines within the cell
        return [Piece(t, seg.start, seg.end, h, line=a) for t, a, _ in _line_groups(nfc(seg.text), 1)]
    # page / slide / para: one location for the whole segment
    for para in re.split(r"\n\s*\n", clean_prose(seg.text)):
        buf = ""
        for sent in _SENT.split(para):
            for part in _hard_split(sent, PIECE):
                if buf and len(buf) + len(part) + 1 > PIECE:
                    out.append(Piece(buf, seg.start, seg.end, h, seg.label))
                    buf = ""
                buf = f"{buf} {part}" if buf else part
        if buf.strip():
            out.append(Piece(buf, seg.start, seg.end, h, seg.label))
    return out


def chunk(segments: list[Segment]) -> list[Chunk]:
    if not segments:
        return []
    kind = segments[0].kind
    joiner = "\n" if kind in ("line", "cell") else " "
    chunks: list[Chunk] = []
    cur: list[Piece] = []
    size = 0

    def emit() -> None:
        marks: list[tuple[int, int]] = []
        lines: list[tuple[int, int]] = []  # (offset, line number) of each non-blank line
        off = 0
        for p in cur:
            if not marks or marks[-1][1] != p.start:
                marks.append((off, p.start))
            if p.line is not None:
                o = off
                for i, t in enumerate(p.text.split("\n")):
                    if t.strip() and (not lines or lines[-1][1] != p.line + i):
                        lines.append((o, p.line + i))
                    o += len(t) + 1
            off += len(p.text) + len(joiner)
        start, end = min(p.start for p in cur), max(p.end for p in cur)
        sub = (None, None)
        if kind == "line" and lines:
            marks, start, end = lines, lines[0][1], lines[-1][1]
        elif kind == "cell" and lines:
            sub = (lines[0][1], lines[-1][1])
        chunks.append(Chunk(joiner.join(p.text for p in cur), kind, start, end, cur[0].heading, marks,
                            cur[0].label, *sub))

    for p in (p for s in segments for p in _pieces(s)):
        new_unit = bool(cur) and kind in UNITS and p.start != cur[-1].start
        new_section = bool(cur) and p.heading != cur[-1].heading and size >= MIN_FLUSH
        if cur and (new_unit or new_section or size + len(p.text) > TARGET):
            emit()
            carry: list[Piece] = []
            acc = 0
            if not (new_unit or new_section):  # overlap only within a page/slide/cell and section
                for q in reversed(cur):
                    if acc + len(q.text) > OVERLAP:
                        break
                    carry.insert(0, q)
                    acc += len(q.text) + 1
            cur, size = carry, acc
        cur.append(p)
        size += len(p.text) + 1
    if cur:
        emit()
    return chunks
