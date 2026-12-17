"""SQLite storage: files, chunks, FTS5 (unicode + trigram), sqlite-vec vectors."""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

import sqlite_vec

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    hash TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    type TEXT NOT NULL,
    indexed_at REAL NOT NULL,
    error TEXT,
    chunker_version INTEGER      -- NULL = chunked before versioning; see chunker.CHUNKER_VERSION
);
CREATE INDEX IF NOT EXISTS files_hash ON files(hash);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    ord INTEGER NOT NULL,
    kind TEXT NOT NULL,          -- page | slide | line | para | cell
    start INTEGER NOT NULL,
    "end" INTEGER NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    hash TEXT NOT NULL,
    marks TEXT,                  -- JSON [[offset, location], ...] within text
    label TEXT,                  -- printed PDF page label (start = physical page index), NULL if none
    sub_start INTEGER,           -- notebook cells: first/last line within the cell
    sub_end INTEGER
);
CREATE INDEX IF NOT EXISTS chunks_file ON chunks(file_id);
CREATE INDEX IF NOT EXISTS chunks_hash ON chunks(hash);
-- word search; remove_diacritics folds ş→s, ç→c, ü→u, ö→o, ğ→g (ə, ı via fold())
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, heading, name, content='', contentless_delete=1,
    tokenize='unicode61 remove_diacritics 2');
-- substring search so suffixed Azerbaijani forms match (törəmə ⊂ törəməsini)
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_tri USING fts5(
    text, heading, name, content='', contentless_delete=1,
    tokenize='trigram remove_diacritics 1');
"""


# Columns added after the first schema: (table, column, type). Additive and nullable only.
ADDED_COLUMNS = [("files", "chunker_version", "INTEGER"), ("chunks", "label", "TEXT"),
                 ("chunks", "sub_start", "INTEGER"), ("chunks", "sub_end", "INTEGER")]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, type_ in ADDED_COLUMNS:
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {type_}")
            except sqlite3.OperationalError as e:  # another process added it concurrently
                if "duplicate column" not in str(e):
                    raise
    conn.commit()


_FOLD = str.maketrans({"ə": "e", "Ə": "E", "ı": "i"})


def fold(s: str) -> str:
    """Fold Azerbaijani letters FTS5 can't strip (ə→e, ı→i) so ASCII-typed queries match.
    Applied to both indexed text and queries; other diacritics are folded by the tokenizer."""
    return s.translate(_FOLD)


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))


def has_vec_table(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name='chunks_vec'").fetchone() is not None


def ensure_vec_table(conn: sqlite3.Connection, embedder: str, dim: int) -> None:
    """Create the vector table for this embedder. Caller must check for model changes first."""
    if not has_vec_table(conn):
        conn.execute(f"CREATE VIRTUAL TABLE chunks_vec USING vec0(embedding float[{dim}] distance_metric=cosine)")
    set_meta(conn, "embedder", embedder)
    set_meta(conn, "dim", str(dim))


def pending_chunks(conn: sqlite3.Connection, after: int, limit: int) -> list[sqlite3.Row]:
    """Chunks without a vector, in id order, with id > `after` (a cursor, so each pass is linear)."""
    # NOT IN materialises vec0's rowids once (~2 ms / 5k chunks); a correlated NOT EXISTS does one slow
    # vec0 point lookup per chunk (~1 s / 5k chunks).
    missing = " AND c.id NOT IN (SELECT rowid FROM chunks_vec)" if has_vec_table(conn) else ""
    return conn.execute(f"SELECT c.id, c.heading, c.text, c.hash FROM chunks c WHERE c.id > ?{missing} "
                        f"ORDER BY c.id LIMIT ?", (after, limit)).fetchall()


def pending_count(conn: sqlite3.Connection) -> int:
    """Chunks that are keyword-searchable but have no vector yet."""
    if not has_vec_table(conn):
        return conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    return conn.execute("SELECT count(*) FROM chunks WHERE id NOT IN (SELECT rowid FROM chunks_vec)").fetchone()[0]


def reset(conn: sqlite3.Connection) -> None:
    """Drop all indexed data (used when the embedder changes)."""
    conn.execute("DROP TABLE IF EXISTS chunks_vec")
    for t in ("chunks_fts", "chunks_tri"):
        conn.execute(f"DELETE FROM {t}")
    conn.execute("DELETE FROM chunks")
    conn.execute("DELETE FROM files")
    conn.execute("DELETE FROM meta WHERE key IN ('embedder', 'dim')")
    conn.commit()


def pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def delete_chunks(conn: sqlite3.Connection, file_id: int) -> None:
    ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE file_id=?", (file_id,))]
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({marks})", ids)
    conn.execute(f"DELETE FROM chunks_tri WHERE rowid IN ({marks})", ids)
    if has_vec_table(conn):
        conn.execute(f"DELETE FROM chunks_vec WHERE rowid IN ({marks})", ids)
    conn.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))


def delete_file(conn: sqlite3.Connection, file_id: int) -> None:
    delete_chunks(conn, file_id)
    conn.execute("DELETE FROM files WHERE id=?", (file_id,))
