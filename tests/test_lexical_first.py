"""R1: files become keyword-searchable before (and without) embeddings; embedding resumes."""

import pytest
from typer.testing import CliRunner

from brain import cli, config, db, doctor, indexer, search  # import doctor before any monkeypatching
from brain.models.ollama import LocalInferenceError

from .test_indexer import FakeEmbedder
from .test_reconciliation import cli_env, make_root  # noqa: F401  (pytest fixture + helper)


class DownEmbedder(FakeEmbedder):
    def verify(self):
        raise LocalInferenceError("Ollama is not running.")

    def embed(self, texts):
        raise LocalInferenceError("Ollama is not running.")


class FlakyEmbedder(FakeEmbedder):
    """Interrupted (e.g. Ctrl-C) on the n-th embed call."""

    def __init__(self, fail_on):
        super().__init__()
        self.n, self.fail_on = 0, fail_on

    def embed(self, texts):
        self.n += 1
        if self.n == self.fail_on:
            raise KeyboardInterrupt
        return super().embed(texts)


@pytest.fixture
def setup(tmp_path):
    root = make_root(tmp_path / "notes", "alpha", n=6)
    cfg = config.Config(folders=[root], path=tmp_path / "c.toml")
    conn = db.connect(tmp_path / "brain.db")
    return cfg, conn, root


def index(cfg, conn, emb):
    stats = indexer.Stats()
    indexer.index(conn, cfg, emb, stats)
    return stats


def n_vectors(conn):
    return conn.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] if db.has_vec_table(conn) else 0


def test_ollama_down_file_still_keyword_searchable(setup):
    cfg, conn, root = setup
    s = index(cfg, conn, DownEmbedder())
    assert s.added == 6 and s.pending == 6 and "not running" in s.embed_error
    assert search.search(conn, None, "alphaword", k=10)
    (root / "alpha0.md").write_text("# edited\nzebrafish appear here now\n")  # test fixture
    s = index(cfg, conn, DownEmbedder())
    assert s.updated == 1 and search.search(conn, None, "zebrafish", k=1)[0].path.endswith("alpha0.md")
    assert not search.search(conn, None, "alphaword number 0", k=10)[0].path.endswith("alpha0.md")


def test_pending_chunks_embedded_on_next_run(setup):
    cfg, conn, root = setup
    index(cfg, conn, DownEmbedder())
    emb = FakeEmbedder()
    s = index(cfg, conn, emb)  # no file changed: only the pending chunks are embedded
    assert (s.unchanged, s.pending, s.chunks_embedded) == (6, 0, 6) and emb.calls == 6
    assert n_vectors(conn) == conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 6
    s = index(cfg, conn, emb)
    assert s.chunks_embedded == 0 and emb.calls == 6


def test_interrupt_mid_embedding_is_resumable(setup, monkeypatch):
    cfg, conn, root = setup
    monkeypatch.setattr(indexer, "BATCH", 2)
    with pytest.raises(KeyboardInterrupt):
        index(cfg, conn, FlakyEmbedder(fail_on=2))
    assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 6  # all lexical writes complete
    assert n_vectors(conn) == 2  # one batch committed, the interrupted batch lost
    assert db.pending_count(conn) == 4
    emb = FakeEmbedder()
    s = index(cfg, conn, emb)
    assert s.chunks_embedded == 4 and emb.calls == 4 and db.pending_count(conn) == 0


def test_search_ignores_chunks_without_vectors(setup):
    cfg, conn, root = setup
    emb = FakeEmbedder()
    index(cfg, conn, emb)
    (root / "fresh.md").write_text("# fresh\nkingfisher sighting\n")  # test fixture
    index(cfg, conn, DownEmbedder())
    assert db.pending_count(conn) == 1
    results = search.search(conn, emb, "kingfisher", k=10)
    assert results[0].path.endswith("fresh.md")  # found lexically
    assert len(search.search(conn, emb, "zzqxv", k=10)) == 6  # vector leg: only chunks with vectors


def test_status_reports_pending_count(cli_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr("brain.models.embedder.make_embedder", lambda cfg: DownEmbedder())
    runner = CliRunner()
    result = runner.invoke(cli.app, ["index"])
    assert result.exit_code == cli.EXIT_EMBEDDING_PENDING == 6
    assert "6 chunks pending embedding" in result.output and "not running" in result.output
    assert "6 pending embedding" in runner.invoke(cli.app, ["status"]).output
    def no_daemon_checks(cfg):
        raise LocalInferenceError("skipped in test")

    monkeypatch.setattr(doctor, "validate_config", no_daemon_checks)  # never contact a real Ollama
    checks = {name: (status, detail) for status, name, detail in doctor.run(config.load())}
    assert checks["embeddings"][0] == doctor.WARN and "6 chunks pending" in checks["embeddings"][1]
