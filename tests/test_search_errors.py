"""R10: search backend errors are reported, never turned into an empty result."""

import asyncio
import sqlite3
import threading
import time
from contextlib import closing

import pytest
from textual.widgets import Input, Static
from typer.testing import CliRunner

from brain import cli, config, db, search
from brain.models.ollama import LocalInferenceError
from brain.search import SearchBackendError

from .test_indexer import env, run  # noqa: F401  (pytest fixture + helper)
from .test_local_inference import QUERY, indexed_notes, notes, ollama  # noqa: F401
from .test_reconciliation import cli_env  # noqa: F401


@pytest.fixture
def indexed(env):  # noqa: F811
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    return conn


def test_missing_fts_table_raises_not_empty(indexed):
    indexed.execute("DROP TABLE chunks_fts")
    indexed.execute("DROP TABLE chunks_tri")
    with pytest.raises(SearchBackendError) as e:
        search.search(indexed, None, "integration by parts")
    assert set(e.value.failures) == {"fts", "tri"}
    assert "no such table" in str(e.value)


def test_one_backend_fails_others_still_return_with_warning(indexed):
    indexed.execute("DROP TABLE chunks_tri")
    warnings = []
    results = search.search(indexed, None, "integration by parts", on_backend_warning=warnings.append)
    assert results and "calc.pdf" in results[0].path
    assert len(warnings) == 1 and set(warnings[0].failures) == {"tri"}


def test_partial_failure_without_handler_raises(indexed):
    indexed.execute("DROP TABLE chunks_tri")
    with pytest.raises(SearchBackendError):
        search.search(indexed, None, "integration by parts")


def test_no_matches_is_clean_empty_result(indexed):
    warnings = []
    assert search.search(indexed, None, "zzqxv wqpfj", on_backend_warning=warnings.append) == []
    assert warnings == []


def _hold_exclusive_lock(path, locked: threading.Event, release_after: float | None, done: threading.Event):
    w = sqlite3.connect(path, timeout=0)
    w.execute("PRAGMA locking_mode=EXCLUSIVE")
    w.execute("BEGIN EXCLUSIVE")
    w.execute("INSERT INTO meta(key, value) VALUES('lock', 'held')")
    locked.set()
    done.wait(release_after)
    w.rollback()
    w.close()


@pytest.mark.parametrize("release_after", [0.3, None])
def test_locked_db_retries_then_reports(env, monkeypatch, release_after):  # noqa: F811
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    conn.close()
    path = docs.parent / "brain.db"
    monkeypatch.setattr(search, "BUSY_TIMEOUT_MS", 1000)
    locked, done = threading.Event(), threading.Event()
    holder = threading.Thread(target=_hold_exclusive_lock, args=(path, locked, release_after, done))
    holder.start()
    reader = sqlite3.connect(path, timeout=0)  # opened lazily: no lock taken until the first query
    reader.row_factory = sqlite3.Row
    try:
        assert locked.wait(5)
        t = time.monotonic()
        if release_after is None:  # never released within the busy timeout: reported, not empty
            with pytest.raises(SearchBackendError) as e:
                search.search(reader, None, "integration by parts")
            assert "locked" in str(e.value) and time.monotonic() - t >= 0.9
        else:  # released while we wait: the busy timeout retries and the search succeeds
            assert search.search(reader, None, "integration by parts")
    finally:
        done.set()
        holder.join(5)
        reader.close()


def corrupt(path, table):
    """Remove an FTS5 table's internal data. Unlike a dropped table, db.connect() doesn't recreate it."""
    with closing(db.connect(path)) as conn:
        conn.execute(f"DROP TABLE {table}_data")
        conn.commit()


def test_cli_exit_code_on_backend_error(cli_env, monkeypatch):  # noqa: F811
    runner = CliRunner()
    assert runner.invoke(cli.app, ["index"]).exit_code == 0

    def down(cfg):
        raise LocalInferenceError("Ollama is not running.")

    monkeypatch.setattr("brain.models.embedder.make_embedder", down)
    clean = runner.invoke(cli.app, ["search", "zzqxv wqpfj"])
    assert clean.exit_code == 0 and "No results" in clean.output

    corrupt(config.load().db_path, "chunks_tri")
    partial = runner.invoke(cli.app, ["search", "--plain", "alphaword"])
    assert partial.exit_code == 0 and "alpha" in partial.stdout and "trigram" in partial.stderr

    corrupt(config.load().db_path, "chunks_fts")
    for args in (["search", "alphaword"], ["search", "--plain", "alphaword"]):
        failed = runner.invoke(cli.app, args)
        assert failed.exit_code == cli.EXIT_SEARCH_BACKEND == 5
        assert "Search failed" in failed.stderr and "corruption" in failed.stderr and not failed.stdout


def test_tui_shows_backend_error_and_keeps_running(indexed_notes, ollama):  # noqa: F811
    from brain.tui import BrainApp

    ollama.cloud = {"disabled": False, "source": "none"}  # keyword-only, so every backend in use fails
    corrupt(indexed_notes.db_path, "chunks_fts")
    corrupt(indexed_notes.db_path, "chunks_tri")

    async def exercise():
        app = BrainApp()
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            app.query_one("#query", Input).value = QUERY
            await pilot.pause()
            await app.workers.wait_for_complete()
            status = str(app.query_one("#status", Static).content)
            assert "Search failed" in status and app.is_running and app.results == []

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(exercise())
    finally:
        loop.close()
