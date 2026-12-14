"""Turn extracted segments into ~600-token chunks with ~15% overlap.

Sizes are in characters (~4 chars/token for English, a bit less for Azerbaijani).
Segments are first cut into small *pieces* (never crossing a line/page boundary we need
to report), then pieces are packed into chunks. A heading change (new section, new
function) starts a new chunk once the current one is reasonably full.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field

from .extract import Segment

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


@dataclass
class Chunk:
    text: str
    kind: str
    start: int
    end: int
    heading: str | None
    # (char offset in text, location) where each page/slide/line run begins, so search can
    # point at the exact page inside a multi-page chunk
    marks: list[tuple[int, int]] = field(default_factory=list)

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


def _pieces(seg: Segment) -> list[Piece]:
    h = nfc(seg.heading) if seg.heading else None
    out: list[Piece] = []
    if seg.kind == "line":  # code/text: keep exact line numbers and indentation
        group: list[str] = []
        gstart = seg.start
        size = 0
        for i, line in enumerate(nfc(seg.text).split("\n")):
            ln = seg.start + i
            if group and size + len(line) > PIECE:
                out.append(Piece("\n".join(group), gstart, ln - 1, h))
                group, size = [], 0
            if not group:
                gstart = ln
            if len(line) > PIECE:  # e.g. a very long single line: split it, same line number
                if group:
                    out.append(Piece("\n".join(group), gstart, ln - 1, h))
                out += [Piece(p, ln, ln, h) for p in _hard_split(line, PIECE)]
                group, size = [], 0
                continue
            group.append(line)
            size += len(line) + 1
        if group:
            out.append(Piece("\n".join(group), gstart, seg.end, h))
        return out
    # page / slide / para / cell: one location for the whole segment
    for para in re.split(r"\n\s*\n", clean_prose(seg.text)):
        buf = ""
        for sent in _SENT.split(para):
            for part in _hard_split(sent, PIECE):
                if buf and len(buf) + len(part) + 1 > PIECE:
                    out.append(Piece(buf, seg.start, seg.end, h))
                    buf = ""
                buf = f"{buf} {part}" if buf else part
        if buf.strip():
            out.append(Piece(buf, seg.start, seg.end, h))
    return out


def chunk(segments: list[Segment]) -> list[Chunk]:
    if not segments:
        return []
    kind = segments[0].kind
    joiner = "\n" if kind == "line" else "\n\n" if kind == "cell" else " "
    chunks: list[Chunk] = []
    cur: list[Piece] = []
    size = 0

    def emit() -> None:
        marks: list[tuple[int, int]] = []
        off = 0
        for p in cur:
            if not marks or marks[-1][1] != p.start:
                marks.append((off, p.start))
            off += len(p.text) + len(joiner)
        chunks.append(Chunk(joiner.join(p.text for p in cur), kind,
                            min(p.start for p in cur), max(p.end for p in cur), cur[0].heading, marks))

    for p in (p for s in segments for p in _pieces(s)):
        new_section = bool(cur) and p.heading != cur[-1].heading and size >= MIN_FLUSH
        if cur and (new_section or size + len(p.text) > TARGET):
            emit()
            carry: list[Piece] = []
            acc = 0
            if not new_section:  # overlap only within a section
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
