"""`brain watch`: keep the index fresh. inotify (watchdog) → debounce → incremental index.

- Events are collected and processed once the folder has been quiet for DEBOUNCE seconds,
  so a burst (git checkout, unzip, editor save dance) becomes one batch.
- On battery with index_on_battery=false, changes queue up until AC power returns.
- At startup, a full (cheap, stat-based) reconcile catches changes made while not running.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from . import db, indexer, power
from .config import Config
from .models.embedder import Embedder, OllamaEmbedder
from .models.ollama import LocalInferenceError

DEBOUNCE = 5.0
log = logging.getLogger("brain.watch")


class Collector(FileSystemEventHandler):
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.files: set[Path] = set()
        self.dirs: set[Path] = set()  # moved/deleted directories: expand later
        self.full = False  # a root itself changed (deleted/moved/recreated): rule-based full rescan
        self.last = 0.0

    def _root(self, p: Path) -> Path | None:
        return next((f for f in self.cfg.folders if p.is_relative_to(f)), None)

    def _add(self, raw: str | bytes, is_dir: bool) -> None:
        p = Path(os.fsdecode(raw))
        root = self._root(p)
        if root is None:
            return
        if p == root:
            with self.lock:
                self.full = True
                self.last = time.monotonic()
            return
        if is_dir:
            if not any(indexer._dir_excluded(d, self.cfg.exclude) for d in p.relative_to(root).parts):
                with self.lock:
                    self.dirs.add(p)
                    self.last = time.monotonic()
        elif indexer.wanted(p, root, self.cfg):
            with self.lock:
                self.files.add(p)
                self.last = time.monotonic()

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in ("opened", "closed_no_write"):
            return
        if event.event_type in ("created", "modified", "closed") and event.is_directory:
            if event.event_type == "created":  # new folder (e.g. unzip): scan it
                self._add(event.src_path, True)
            return
        self._add(event.src_path, event.is_directory)
        if dest := getattr(event, "dest_path", ""):
            self._add(dest, event.is_directory)

    def take(self) -> tuple[set[Path], set[Path]] | None:
        """Pending (files, dirs) if quiet for DEBOUNCE seconds, else None."""
        with self.lock:
            if not (self.files or self.dirs) or time.monotonic() - self.last < DEBOUNCE:
                return None
            batch = (self.files, self.dirs)
            self.files, self.dirs = set(), set()
            return batch

    def take_full(self) -> bool:
        """True once if a root event is pending and the folder has been quiet for DEBOUNCE seconds."""
        with self.lock:
            if not self.full or time.monotonic() - self.last < DEBOUNCE:
                return False
            self.full = False
            return True

    def put_back(self, files: set[Path], dirs: set[Path]) -> None:
        with self.lock:
            self.files |= files
            self.dirs |= dirs


def expand(conn, cfg: Config, files: set[Path], dirs: set[Path]) -> list[Path]:
    """Directory events → the indexed files under them + the wanted files now on disk."""
    out = set(files)
    for d in dirs:
        esc = str(d).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        out |= {Path(r[0]) for r in conn.execute("SELECT path FROM files WHERE path LIKE ? ESCAPE '\\'",
                                                  (esc + "/%",))}
        root = next((f for f in cfg.folders if d.is_relative_to(f)), None)
        if root and d.is_dir():
            for dirpath, dirnames, filenames in os.walk(d):
                dirnames[:] = [n for n in dirnames if not indexer._dir_excluded(n, cfg.exclude)]
                out |= {Path(dirpath) / n for n in filenames if indexer.wanted(Path(dirpath) / n, root, cfg)}
    return sorted(out)


def index_batch(cfg: Config, embedder: Embedder, paths: list[Path] | None) -> indexer.Stats:
    """paths=None → full reconcile of all folders; [] → only retry pending embeddings.
    Lexical indexing always runs; if Ollama is unavailable, stats.embed_error is set."""
    stats = indexer.Stats()
    with indexer.Lock():
        emb: Embedder | None = embedder
        try:
            if isinstance(embedder, OllamaEmbedder):
                embedder.verify()
        except LocalInferenceError as e:
            emb, stats.embed_error = None, str(e)
        conn = db.connect(cfg.db_path)
        try:
            if emb is not None:
                indexer.check_embedder(conn, emb)
            indexer.index(conn, cfg, emb, stats, paths=paths)
        finally:
            conn.close()
    return stats


def _summary(s: indexer.Stats) -> str:
    return (f"+{s.added} ~{s.updated} →{s.renamed} -{s.deleted} "
            f"(embedded {s.chunks_embedded}, reused {s.chunks_reused}, failed {len(s.failed)})")


def _warn_roots(s: indexer.Stats) -> None:
    for root, rs in s.roots.items():
        if rs.status != indexer.ROOT_OK:
            log.warning("%s: %s — skipped, index preserved (%d files)", root, rs.status, rs.kept)
    for root, n in s.withheld.items():
        log.warning("%s: %d deletions withheld (mass-deletion guard) — run `brain index --allow-mass-delete` "
                    "if intended", root, n)


def _embedding_failed(s: indexer.Stats, stop: threading.Event) -> bool:
    """Log a pending-embedding failure and back off. True if the pending chunks need a retry."""
    if s.embed_error is None:
        return False
    log.warning("%s — %d chunks pending embedding (keyword search works) — will retry", s.embed_error, s.pending)
    stop.wait(30)
    return True


def _recursive(cfg: Config) -> bool:
    """If excludes rule out every subdirectory (e.g. "*/"), watch only the top level."""
    return not indexer._dir_excluded("\x00any-dir", cfg.exclude)


def run(cfg: Config, embedder: Embedder, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    collector = Collector(cfg)
    observer = Observer()
    for folder in cfg.folders:
        observer.schedule(collector, str(folder), recursive=_recursive(cfg))
    observer.start()
    log.info("watching %s (recursive=%s)", ", ".join(map(str, cfg.folders)), _recursive(cfg))

    conn = db.connect(cfg.db_path)
    has_index = db.get_meta(conn, "last_index") is not None
    conn.close()
    pending_full = has_index  # initial full index is an explicit `brain index`, not the watcher's job
    if not has_index:
        log.warning("no index yet — run `brain index` once; watching for new changes meanwhile")

    waiting_for_ac = False
    retry_embed = False
    try:
        while not stop.wait(1.0):
            if not cfg.index_on_battery and not power.on_ac_power():
                if not waiting_for_ac:
                    log.info("on battery — deferring indexing until AC power (index_on_battery=false)")
                    waiting_for_ac = True
                continue
            if waiting_for_ac:
                log.info("AC power — resuming")
                waiting_for_ac = False
            batch = None
            try:
                if collector.take_full():
                    pending_full = True
                if pending_full:
                    log.info("reconciling with disk…")
                    stats = index_batch(cfg, embedder, None)
                    log.info("reconcile: %s", _summary(stats))
                    _warn_roots(stats)
                    pending_full = False
                    retry_embed = _embedding_failed(stats, stop)
                    continue
                batch = collector.take()
                if batch is None:
                    if retry_embed:  # no new events: just retry the pending embeddings
                        stats = index_batch(cfg, embedder, [])
                        if stats.chunks_embedded:
                            log.info("embedded %d pending chunk(s)", stats.chunks_embedded)
                        retry_embed = _embedding_failed(stats, stop)
                    continue
                conn = db.connect(cfg.db_path)
                paths = expand(conn, cfg, *batch)
                conn.close()
                if paths:
                    stats = index_batch(cfg, embedder, paths)
                    log.info("%d changed path(s): %s", len(paths), _summary(stats))
                    _warn_roots(stats)
                    for p, err in stats.failed:
                        log.warning("skipped %s: %s", p, err)
                    retry_embed = _embedding_failed(stats, stop)
            except indexer.EmbedderChanged:
                log.warning("index embedder differs from the configured embedder — run `brain index`")
                if batch:
                    collector.put_back(*batch)
                stop.wait(30)
            except RuntimeError as e:  # lock held by `brain index`, or Ollama unavailable: retry later
                log.warning("%s — will retry", e)
                if batch:
                    collector.put_back(*batch)
                stop.wait(30)
            except Exception:
                log.exception("indexing failed — will retry")
                if batch:
                    collector.put_back(*batch)
                stop.wait(30)
    finally:
        observer.stop()
        observer.join()
