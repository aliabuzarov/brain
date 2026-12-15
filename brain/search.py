"""Hybrid search: vector KNN + FTS5 BM25 (words) + FTS5 trigram (substrings), fused with RRF."""

from __future__ import annotations

import bisect
import json
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config, db
from .chunker import nfc
from .extract import format_location
from .models.embedder import Embedder
from .models.ollama import LocalInferenceError

RRF_K = 60
POOL = 50  # candidates per retriever
WEIGHTS = {"vec": 1.0, "fts": 1.0, "tri": 0.5}
BUSY_TIMEOUT_MS = 3000  # a locked DB is retried by SQLite for this long, then reported
BACKENDS = {"vec": "vector", "fts": "word (FTS5 unicode61)", "tri": "trigram (FTS5)", "rows": "chunk store"}


class SearchBackendError(Exception):
    """One or more retrieval backends failed. `failures` maps backend key (see BACKENDS) to the cause."""

    def __init__(self, failures: dict[str, Exception]):
        self.failures = failures
        super().__init__("; ".join(f"{BACKENDS[k]} index: {e}" for k, e in failures.items()))


@dataclass
class Result:
    chunk_id: int
    path: str
    ftype: str
    kind: str
    start: int
    end: int
    heading: str | None
    text: str
    score: float
    snippet: str = ""
    spans: list[tuple[int, int]] | None = None  # highlight ranges within snippet
    focus: int | None = None  # best-matching page/slide/line inside the chunk
    label: str | None = None  # printed PDF page label
    sub_start: int | None = None  # notebook cells: lines within the cell
    sub_end: int | None = None

    @property
    def target(self) -> int:
        """Where to open: the focused page/line, else the chunk start."""
        return self.focus or self.start

    @property
    def location(self) -> str:
        """The resolved location shown everywhere (CLI, TUI, Walker, `ask` citations)."""
        if self.focus and self.kind != "line":  # chunk from before chunker v2 spanning pages
            return format_location(self.kind, self.focus, self.focus)
        return format_location(self.kind, self.start, self.end, self.label, self.sub_start, self.sub_end)

    @property
    def name(self) -> str:
        return Path(self.path).name


@dataclass
class Filters:
    types: list[str] | None = None
    folder: Path | None = None
    since: float | None = None  # unix time; files modified at/after

    def sql(self) -> tuple[str, list]:
        where, args = [], []
        if self.types:
            where.append(f"f.type IN ({','.join('?' * len(self.types))})")
            args += self.types
        if self.folder:
            where.append("f.path LIKE ? ESCAPE '\\'")
            esc = str(self.folder).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args.append(esc.rstrip("/") + "/%")
        if self.since:
            where.append("f.mtime >= ?")
            args.append(self.since)
        return " AND ".join(where), args


def _key(s: str) -> str:
    """Length-preserving matching key: lowercase, ə→e/ı→i, strip diacritics (ş→s)."""
    return "".join(unicodedata.normalize("NFD", (c.lower()[:1] or c))[0] for c in db.fold(s))


def tokens(query: str) -> list[str]:
    return [t for t in re.findall(r"\w+", db.fold(nfc(query))) if len(t) > 1]


def _prefix(t: str) -> str:
    """Crude stem for agglutinative Azerbaijani: drop up to 4 trailing chars (suffixes like
    -lardan, -ları, -sını), keeping at least 5: faktlardan→faktla, törəməsini→törəmə."""
    return t if len(t) < 7 else t[: max(5, len(t) - 4)]


def _vector(conn, qv: bytes, filt: Filters) -> list[int]:
    if not db.has_vec_table(conn):
        return []
    where, args = filt.sql()
    if not where:
        rows = conn.execute("SELECT rowid FROM chunks_vec WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                            (qv, POOL))
    else:  # filtered: exact scan over the matching subset
        rows = conn.execute(
            f"SELECT c.id FROM chunks c JOIN files f ON f.id = c.file_id JOIN chunks_vec v ON v.rowid = c.id "
            f"WHERE {where} ORDER BY vec_distance_cosine(v.embedding, ?) LIMIT ?", [*args, qv, POOL])
    return [r[0] for r in rows]


def _fts(conn, table: str, match: str, filt: Filters) -> list[int]:
    if not match:
        return []
    where, args = filt.sql()
    extra = f" AND rowid IN (SELECT c.id FROM chunks c JOIN files f ON f.id = c.file_id WHERE {where})" if where else ""
    rows = conn.execute(
        f"SELECT rowid FROM {table} WHERE {table} MATCH ?{extra} "
        f"ORDER BY bm25({table}, 1.0, 2.0, 3.0) LIMIT ?", [match, *args, POOL])
    return [r[0] for r in rows]


def _keyword(conn, table: str, terms: list[str], filt: Filters) -> tuple[list[int], float]:
    """Chunks containing all terms (AND) if there are any; else chunks with any term (OR)."""
    strict = _fts(conn, table, " AND ".join(terms), filt)
    if strict or len(terms) < 2:
        return strict, 1.0
    return _fts(conn, table, " OR ".join(terms), filt), 1.0


def rrf(rankings: dict[str, list[int]], weights: dict[str, float] = WEIGHTS, k: int = RRF_K) -> dict[int, float]:
    scores: dict[int, float] = {}
    for name, ids in rankings.items():
        for rank, cid in enumerate(ids, start=1):
            scores[cid] = scores.get(cid, 0.0) + weights.get(name, 1.0) / (k + rank)
    return scores


def _terms(query: str) -> list[str]:
    return sorted({_prefix(_key(t)) for t in tokens(query) if len(t) > 2}, key=len, reverse=True)


def focus(text: str, marks: list[list[int]], query: str) -> int | None:
    """Location (page/slide/line) inside a chunk with the most query-term hits. Whole-term
    matches outweigh stem-prefix matches (marker3q5 vs the shared prefix "marke")."""
    if len(marks) < 2 or not (terms := _terms(query)):
        return None
    key = _key(text)
    whole = {_key(t) for t in tokens(query) if len(t) > 2}
    hits = [(m.start(), 1) for t in terms for m in re.finditer(re.escape(t), key)]
    hits += [(m.start(), 2) for t in whole for m in re.finditer(re.escape(t), key)]
    if not hits:
        return None
    offsets = [o for o, _ in marks]
    counts: dict[int, int] = {}
    for h, weight in hits:
        i = bisect.bisect_right(offsets, h) - 1
        counts[i] = counts.get(i, 0) + weight
    best = max(sorted(counts), key=counts.__getitem__)
    return marks[best][1]


def snippet(text: str, query: str, width: int = 220) -> tuple[str, list[tuple[int, int]]]:
    """Best window of `text` around query terms, plus highlight spans (relative to the window)."""
    flat = re.sub(r"\s+", " ", text).strip()
    key = _key(flat)
    terms = _terms(query)
    hits: list[tuple[int, int]] = []
    for t in terms:
        for m in re.finditer(re.escape(t), key):
            s, e = m.start(), m.end()
            while e < len(key) and key[e].isalnum():  # extend to the whole word
                e += 1
            while s > 0 and key[s - 1].isalnum():
                s -= 1
            if not any(s < he and hs < e for hs, he in hits):
                hits.append((s, e))
    if not hits:
        win = flat[:width]
        return (win + ("…" if len(flat) > width else "")), []
    hits.sort()
    best = max(range(len(hits)), key=lambda i: sum(1 for h in hits if hits[i][0] <= h[0] < hits[i][0] + width))
    start = max(0, hits[best][0] - width // 4)
    if start:
        start = flat.find(" ", start) + 1 or start
    end = min(len(flat), start + width)
    lead = "…" if start else ""
    spans = [(len(lead) + s - start, len(lead) + min(e, end) - start) for s, e in hits if start <= s < end]
    return lead + flat[start:end] + ("…" if end < len(flat) else ""), spans


def search(conn: sqlite3.Connection, embedder: Embedder | None, query: str, k: int = 10,
           filters: Filters | None = None, *,
           on_inference_unavailable: Callable[[str], None] | None = None,
           on_backend_warning: Callable[[SearchBackendError], None] | None = None) -> list[Result]:
    """Hybrid search. If every backend that ran failed, raises SearchBackendError. If only some
    failed, returns the others' results and reports the failure to `on_backend_warning`
    (raises instead when no handler is given: failures are never silent)."""
    old_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    conn.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_MS)}")
    try:
        return _search(conn, embedder, query, k, filters, on_inference_unavailable, on_backend_warning)
    finally:
        conn.execute(f"PRAGMA busy_timeout = {int(old_timeout)}")


def _search(conn, embedder, query, k, filters, on_inference_unavailable, on_backend_warning) -> list[Result]:
    filt = filters or Filters()
    query = nfc(query).strip()
    toks = tokens(query)
    rankings: dict[str, list[int]] = {}
    failures: dict[str, Exception] = {}
    if embedder is not None:
        try:
            vector = embedder.embed([query])[0]
            stored_dim = db.get_meta(conn, "dim")
            if stored_dim is not None and stored_dim != str(len(vector)):
                raise LocalInferenceError("Ollama returned an embedding dimension that differs from the index.")
        except LocalInferenceError as e:
            if on_inference_unavailable:
                on_inference_unavailable(str(e))
        else:
            try:
                rankings["vec"] = _vector(conn, db.pack(vector), filt)
            except sqlite3.DatabaseError as e:
                failures["vec"] = e
    weights = dict(WEIGHTS)
    for name, table, terms in (("fts", "chunks_fts", [f'"{t}"' for t in toks]),
                               ("tri", "chunks_tri", [f'"{_prefix(t)}"' for t in toks if len(t) >= 3])):
        if not terms:
            continue
        try:
            rankings[name], strength = _keyword(conn, table, terms, filt)
        except sqlite3.DatabaseError as e:
            failures[name] = e
            continue
        weights[name] *= strength
    if failures:
        err = SearchBackendError(failures)
        if not rankings or on_backend_warning is None:
            raise err
        on_backend_warning(err)
    scores = rrf(rankings, weights)
    if not scores:
        return []
    ids = sorted(scores, key=scores.__getitem__, reverse=True)
    try:
        rows = {r["id"]: r for r in conn.execute(
            f'SELECT c.id, c.kind, c.start, c."end", c.heading, c.text, c.hash, c.marks, c.label, c.sub_start, '
            f"c.sub_end, f.path, f.type "
            f"FROM chunks c JOIN files f ON f.id = c.file_id WHERE c.id IN ({','.join('?' * len(ids))})", ids)}
    except sqlite3.DatabaseError as e:
        raise SearchBackendError({"rows": e}) from e
    out: list[Result] = []
    seen: set = set()
    for cid in ids:
        r = rows.get(cid)
        if r is None or r["hash"] in seen:  # identical chunk in a duplicate file copy
            continue
        res = Result(cid, r["path"], r["type"], r["kind"], r["start"], r["end"], r["heading"],
                     r["text"], scores[cid], *snippet(r["text"], query),
                     focus(r["text"], json.loads(r["marks"] or "[]"), query),
                     label=r["label"], sub_start=r["sub_start"], sub_end=r["sub_end"])
        spot = (r["path"], res.location)  # overlapping chunks can point at the same page
        if spot in seen:
            continue
        seen |= {r["hash"], spot}
        out.append(res)
        if len(out) == k:
            break
    return out


def results_path() -> Path:
    """Default results file for `search` → `open N`: $XDG_RUNTIME_DIR/brain/ (per user, tmpfs,
    cleared at logout), else the data dir. Walker passes its own per-invocation file instead."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) / "brain" if runtime and Path(runtime).is_dir() else config.DATA_DIR
    return base / "last_results.json"


def save_last(results: list[Result], path: Path | None = None, query: str = "") -> None:
    """Atomically write a results file (temp file in the same dir → os.replace), mode 0600.
    Each entry records the file's mtime/size at search time so `open` can refuse stale ones."""
    path = path or results_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    keep = ("path", "ftype", "kind", "start", "end", "heading", "focus")
    entries = []
    for r in results:
        entry = {k: v for k, v in asdict(r).items() if k in keep}
        try:
            st = os.stat(r.path)
            entry.update(mtime=st.st_mtime, size=st.st_size)
        except OSError:
            entry.update(mtime=None, size=None)
        entries.append(entry)
    data = json.dumps({"query": query, "saved_at": time.time(), "results": entries})
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # created with mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def load_last(path: Path | None = None) -> list[dict]:
    path = path or results_path()
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    return data["results"] if isinstance(data, dict) else data  # list: file written before results metadata


def stale(entry: dict) -> bool:
    """Has the file changed (or vanished) since the search that produced this entry?"""
    if "mtime" not in entry:
        return False  # legacy entry without a stamp
    try:
        st = os.stat(entry["path"])
    except OSError:
        return True
    return (st.st_mtime, st.st_size) != (entry["mtime"], entry["size"])
