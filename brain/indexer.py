"""Incremental indexing: scan → diff by (mtime,size) then content hash → extract → chunk →
lexical write → embed.

Files are only read. Renames are detected by content hash (the row is moved, nothing
re-embedded), and chunk embeddings are reused by chunk hash (edits, duplicate copies).

Lexical first: phase A writes each file's row, chunks and both FTS indexes in one transaction,
so it is keyword-searchable at once. Phase B embeds chunks without a vector in batches that
commit on their own; if Ollama is unavailable they stay pending and the next run retries them.
"""

from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import config, db
from .chunker import CHUNKER_VERSION, Chunk, chunk
from .config import Config
from .extract import extract, file_type
from .models.embedder import Embedder
from .models.ollama import LocalInferenceError

BATCH = 16

# Root availability (see root_state). Anything but OK means: keep that root's index as-is.
ROOT_OK, ROOT_MISSING, ROOT_UNMOUNTED, ROOT_PARTIAL = "ok", "missing", "unmounted", "partial"


class EmbedderChanged(Exception):
    def __init__(self, old: str, new: str):
        super().__init__(f"index was built with {old}, config now says {new}")
        self.old, self.new = old, new


@dataclass
class RootScan:
    status: str
    failed: list[Path] = field(default_factory=list)  # subtrees whose index must be kept
    kept: int = 0  # indexed files not seen but preserved because their subtree was unavailable


@dataclass
class Stats:
    scanned: int = 0
    unchanged: int = 0
    added: int = 0
    updated: int = 0
    renamed: int = 0
    deleted: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    chunks_embedded: int = 0
    chunks_reused: int = 0
    roots: dict[Path, RootScan] = field(default_factory=dict)
    withheld: dict[Path, int] = field(default_factory=dict)  # root -> deletions blocked by the guard
    pending: int = 0  # chunks still without a vector after this run
    embed_error: str | None = None  # why embedding stopped (Ollama unavailable), if it did


def low_priority() -> None:
    """nice 10 + idle IO class for this process."""
    try:
        os.nice(10)
    except OSError:
        pass
    subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], check=False, capture_output=True)


def _dir_excluded(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(name, p.rstrip("/")) for p in patterns)


def _file_excluded(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in patterns if not p.endswith("/"))


def wanted(path: Path, root: Path, cfg: Config) -> bool:
    """Is this file (under `root`) indexable per type support, `types` and `exclude`?"""
    ft = file_type(path)
    if not ft or (cfg.types and ft not in cfg.types) or (ft == "image" and not cfg.ocr):
        return False
    *dirs, name = path.relative_to(root).parts
    return not any(_dir_excluded(d, cfg.exclude) for d in dirs) and not _file_excluded(name, cfg.exclude)


def _device(path: Path) -> int:
    return os.stat(path).st_dev


def _like_under(root: Path) -> str:
    return str(root).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def root_record(conn: sqlite3.Connection, root: Path) -> dict:
    """{"dev", "last_ok", "status"} from the last full scan of `root`, or {} if never scanned."""
    raw = db.get_meta(conn, f"root:{root}")
    return json.loads(raw) if raw else {}


def _known_files_present(conn: sqlite3.Connection, root: Path, sample: int = 20) -> bool:
    rows = conn.execute("SELECT path, mtime, size FROM files WHERE path LIKE ? ESCAPE '\\' LIMIT ?",
                        (_like_under(root), sample))
    for path, mtime, size in rows:
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_mtime == mtime and st.st_size == size:
            return True
    return False


def root_state(conn: sqlite3.Connection, root: Path) -> str:
    """Availability of a configured root, without walking it. The single source of truth for
    index, watcher, status, doctor and open.

    missing:   path doesn't exist (or isn't a directory)
    unmounted: st_dev differs from the last ok scan and none of its indexed files are present
               (device numbers of btrfs subvolumes / USB disks may change across reboots; the
               same files with the same size+mtime mean the same data, so that counts as ok)
    partial:   the root itself can't be stat'ed (permissions)
    ok:        walkable; a walk may still downgrade it to partial (see scan)
    """
    try:
        dev = _device(root)
    except (FileNotFoundError, NotADirectoryError):
        return ROOT_MISSING
    except OSError:
        return ROOT_PARTIAL
    if not root.is_dir():
        return ROOT_MISSING
    old = root_record(conn, root).get("dev")
    if old is not None and old != dev and not _known_files_present(conn, root):
        return ROOT_UNMOUNTED
    return ROOT_OK


def scan(cfg: Config, conn: sqlite3.Connection) -> tuple[dict[Path, os.stat_result], dict[Path, RootScan]]:
    """Walk every available root. Unavailable roots aren't walked; walk errors mark subtrees failed."""
    found: dict[Path, os.stat_result] = {}
    roots: dict[Path, RootScan] = {}
    for root in cfg.folders:
        state = root_state(conn, root)
        if state != ROOT_OK:
            roots[root] = RootScan(state, [root])
            continue
        failed: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: failed.append(Path(e.filename or root))):
            d = Path(dirpath)
            dirnames[:] = [n for n in dirnames if not _dir_excluded(n, cfg.exclude)]
            for name in filenames:
                p = d / name
                if wanted(p, root, cfg):
                    try:
                        st = p.stat()
                    except FileNotFoundError:  # vanished during the walk: really gone
                        continue
                    except OSError:
                        failed.append(p)
                        continue
                    if st.st_size > 0:
                        found[p] = st
        roots[root] = RootScan(ROOT_PARTIAL if failed else ROOT_OK, failed)
    return found, roots


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


class Lock:
    """One indexer at a time (CLI `index` vs the watcher)."""

    def __init__(self, path: Path | None = None):
        path = path or config.DATA_DIR / "index.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = path.open("w")

    def __enter__(self):
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another brain indexer is running (brain watch?)") from None
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def check_embedder(conn: sqlite3.Connection, embedder: Embedder) -> None:
    old = db.get_meta(conn, "embedder")
    if old and old != embedder.name:
        raise EmbedderChanged(old, embedder.name)


@dataclass
class Job:
    path: Path
    st: os.stat_result
    hash: str
    file_id: int | None  # existing row to replace
    chunks: list[Chunk]
    error: str | None = None


def _cached_vectors(conn: sqlite3.Connection, hashes: list[str]) -> dict[str, bytes]:
    if not hashes or not db.has_vec_table(conn):
        return {}
    out: dict[str, bytes] = {}
    for i in range(0, len(hashes), 500):
        part = hashes[i:i + 500]
        rows = conn.execute(
            f"SELECT c.hash, v.embedding FROM chunks c JOIN chunks_vec v ON v.rowid = c.id "
            f"WHERE c.hash IN ({','.join('?' * len(part))})", part)
        out.update((h, e) for h, e in rows)
    return out


def plan(conn: sqlite3.Connection, cfg: Config, stats: Stats, paths: list[Path] | None = None,
         on_extract: Callable[[Path], None] | None = None, allow_mass_delete: bool = False) -> list[Job]:
    """Diff the filesystem against the DB; apply renames/deletions; return files to (re)index.

    `paths` limits the scan to specific files (watcher); otherwise all configured folders.
    Deletion rule: a file is deleted only when its root is available and its subtree was read
    without errors; mass deletions per root are withheld unless `allow_mass_delete`.
    """
    if paths is None:
        found, stats.roots = scan(cfg, conn)
        known = {Path(r["path"]): r for r in conn.execute("SELECT * FROM files")}
    else:
        found = {}
        for p in paths:
            root = next((f for f in cfg.folders if p.is_relative_to(f)), None)
            if root is None:
                continue
            if root not in stats.roots:
                state = root_state(conn, root)
                stats.roots[root] = RootScan(state, [] if state == ROOT_OK else [root])
            if root in stats.roots[root].failed:  # root unavailable (a single unreadable file doesn't count)
                continue
            try:
                st = p.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:  # unreadable, not gone
                stats.roots[root].status = ROOT_PARTIAL
                stats.roots[root].failed.append(p)
                continue
            if stat.S_ISREG(st.st_mode) and wanted(p, root, cfg):
                found[p] = st
        known = {}
        for p in paths:
            r = conn.execute("SELECT * FROM files WHERE path=?", (str(p),)).fetchone()
            if r:
                known[p] = r
    stats.scanned = len(found)

    # OCR just enabled: retry files that previously yielded no text (scanned PDFs, images)
    retry_empty: set[int] = set()
    if cfg.ocr and db.get_meta(conn, "ocr") != "on":
        retry_empty = {r[0] for r in conn.execute(
            "SELECT id FROM files f WHERE type IN ('pdf', 'image') AND NOT EXISTS "
            "(SELECT 1 FROM chunks c WHERE c.file_id = f.id)")}
    unavailable = [f for rs in stats.roots.values() for f in rs.failed]
    gone = {}
    for p, r in known.items():
        if p in found:
            continue
        if any(p.is_relative_to(f) for f in unavailable):  # can't tell: keep it (and never pair it as a rename)
            root = next((f for f in stats.roots if p.is_relative_to(f)), None)
            if root is not None:
                stats.roots[root].kept += 1
            continue
        gone[p] = r
    gone_by_hash = {r["hash"]: r for r in gone.values()}
    jobs: list[Job] = []
    for p, st in sorted(found.items()):
        row = known.get(p)
        # re-extract if OCR was just enabled for an empty file, or it was chunked by an older chunker
        retry = row is not None and (row["id"] in retry_empty or row["chunker_version"] != CHUNKER_VERSION)
        if row and not retry and row["mtime"] == st.st_mtime and row["size"] == st.st_size:
            stats.unchanged += 1
            continue
        h = file_hash(p)
        if row and not retry and row["hash"] == h:  # touched but same content
            conn.execute("UPDATE files SET mtime=?, size=? WHERE id=?", (st.st_mtime, st.st_size, row["id"]))
            stats.unchanged += 1
            continue
        if not row and (old := gone_by_hash.pop(h, None)) is not None:  # renamed/moved
            conn.execute("UPDATE files SET path=?, mtime=?, size=? WHERE id=?",
                         (str(p), st.st_mtime, st.st_size, old["id"]))
            _rename_names(conn, old["id"], p)
            del gone[Path(old["path"])]
            stats.renamed += 1
            continue
        if on_extract:
            on_extract(p)
        try:
            chunks = chunk(extract(p, ocr=cfg.ocr))
            err = None
        except Exception as e:  # corrupt/encrypted/unsupported content: record, don't retry until it changes
            chunks, err = [], f"{type(e).__name__}: {e}"
            stats.failed.append((str(p), err))
        jobs.append(Job(p, st, h, row["id"] if row else None, chunks, err))

    if not allow_mass_delete:
        for root in cfg.folders:
            doomed = [p for p in gone if p.is_relative_to(root)]
            total = conn.execute("SELECT count(*) FROM files WHERE path LIKE ? ESCAPE '\\'",
                                 (_like_under(root),)).fetchone()[0]
            if len(doomed) > cfg.mass_delete_min and len(doomed) > cfg.mass_delete_ratio * total:
                for p in doomed:
                    del gone[p]
                stats.withheld[root] = len(doomed)
    for p, row in gone.items():
        db.delete_file(conn, row["id"])
        stats.deleted += 1
    if paths is None:
        for root, rs in stats.roots.items():
            rec = root_record(conn, root)
            rec["status"] = rs.status
            if rs.status == ROOT_OK:
                rec.update(dev=_device(root), last_ok=time.time())
            db.set_meta(conn, f"root:{root}", json.dumps(rec))
    if cfg.ocr and paths is None:
        db.set_meta(conn, "ocr", "on")
    conn.commit()
    return jobs


def _rename_names(conn: sqlite3.Connection, file_id: int, new_path: Path) -> None:
    """Contentless FTS rows can't be updated in place: delete + reinsert with the new name."""
    rows = conn.execute("SELECT id, text, heading FROM chunks WHERE file_id=?", (file_id,)).fetchall()
    name = db.fold(new_path.stem.replace("_", " "))
    for t in ("chunks_fts", "chunks_tri"):
        for r in rows:
            conn.execute(f"DELETE FROM {t} WHERE rowid=?", (r["id"],))
            conn.execute(f"INSERT INTO {t}(rowid, text, heading, name) VALUES(?,?,?,?)",
                         (r["id"], db.fold(r["text"]), db.fold(r["heading"] or ""), name))


def write_lexical(conn: sqlite3.Connection, jobs: list[Job], stats: Stats) -> None:
    """Phase A: one transaction per file (row, chunks, both FTS indexes). Vectors whose chunk text
    is unchanged are reused by chunk hash; everything else is left pending for embed_pending()."""
    for job in jobs:
        vectors = _cached_vectors(conn, list({c.hash for c in job.chunks}))  # before the old chunks go
        if job.file_id is not None:
            db.delete_chunks(conn, job.file_id)
            conn.execute("UPDATE files SET hash=?, mtime=?, size=?, indexed_at=?, error=?, chunker_version=? "
                         "WHERE id=?", (job.hash, job.st.st_mtime, job.st.st_size, time.time(), job.error,
                                        CHUNKER_VERSION, job.file_id))
            file_id = job.file_id
            stats.updated += 1
        else:
            file_id = conn.execute(
                "INSERT INTO files(path, hash, mtime, size, type, indexed_at, error, chunker_version) "
                "VALUES(?,?,?,?,?,?,?,?)", (str(job.path), job.hash, job.st.st_mtime, job.st.st_size,
                                            file_type(job.path), time.time(), job.error, CHUNKER_VERSION)).lastrowid
            stats.added += 1
        name = db.fold(job.path.stem.replace("_", " "))
        for ord_, c in enumerate(job.chunks):
            cid = conn.execute(
                'INSERT INTO chunks(file_id, ord, kind, start, "end", heading, text, hash, marks, label, '
                'sub_start, sub_end) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (file_id, ord_, c.kind, c.start, c.end, c.heading, c.text, c.hash, json.dumps(c.marks),
                 c.label, c.sub_start, c.sub_end)).lastrowid
            row = (cid, db.fold(c.text), db.fold(c.heading or ""), name)
            conn.execute("INSERT INTO chunks_fts(rowid, text, heading, name) VALUES(?,?,?,?)", row)
            conn.execute("INSERT INTO chunks_tri(rowid, text, heading, name) VALUES(?,?,?,?)", row)
            if c.hash in vectors:
                conn.execute("INSERT INTO chunks_vec(rowid, embedding) VALUES(?, ?)", (cid, vectors[c.hash]))
                stats.chunks_reused += 1
        conn.commit()
    db.set_meta(conn, "last_index", str(time.time()))
    db.set_meta(conn, "chunker_version", str(CHUNKER_VERSION))
    conn.commit()


def embed_pending(conn: sqlite3.Connection, embedder: Embedder, stats: Stats,
                  progress: Callable[[int], None] | None = None) -> None:
    """Phase B: embed chunks without a vector, BATCH at a time; each batch commits on its own, so an
    interrupt loses at most one batch. Raises LocalInferenceError if Ollama fails (rest stays pending)."""
    after = 0
    try:
        while rows := db.pending_chunks(conn, after, BATCH):
            after = rows[-1]["id"]
            vectors = _cached_vectors(conn, list({r["hash"] for r in rows}))
            todo = {r["hash"]: r for r in rows if r["hash"] not in vectors}  # one call per distinct text
            if todo:
                texts = [f"{r['heading']}\n{r['text']}" if r["heading"] else r["text"] for r in todo.values()]
                for h, v in zip(todo, embedder.embed(texts), strict=True):
                    vectors[h] = db.pack(v)
                if not db.has_vec_table(conn):
                    db.ensure_vec_table(conn, embedder.name, embedder.dim)
            for r in rows:
                conn.execute("INSERT INTO chunks_vec(rowid, embedding) VALUES(?, ?)", (r["id"], vectors[r["hash"]]))
            conn.commit()
            stats.chunks_embedded += len(todo)
            stats.chunks_reused += len(rows) - len(todo)
            if progress:
                progress(len(rows))
    except BaseException:
        conn.rollback()  # drop the unfinished batch
        raise
    finally:
        stats.pending = db.pending_count(conn)


def store(conn: sqlite3.Connection, embedder: Embedder, jobs: list[Job], stats: Stats,
          progress: Callable[[int], None] | None = None) -> None:
    """Phase A then phase B; embedding errors propagate (see index() for the tolerant variant)."""
    write_lexical(conn, jobs, stats)
    embed_pending(conn, embedder, stats, progress)


def index(conn: sqlite3.Connection, cfg: Config, embedder: Embedder | None, stats: Stats,
          paths: list[Path] | None = None, allow_mass_delete: bool = False) -> None:
    """plan → phase A → phase B. With no embedder, or if Ollama fails, the run still completes
    lexically and records stats.pending / stats.embed_error."""
    write_lexical(conn, plan(conn, cfg, stats, paths=paths, allow_mass_delete=allow_mass_delete), stats)
    if embedder is None:
        stats.pending = db.pending_count(conn)
        return
    try:
        embed_pending(conn, embedder, stats)
    except LocalInferenceError as e:
        stats.embed_error = str(e)
