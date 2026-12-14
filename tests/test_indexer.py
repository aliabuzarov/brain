import hashlib
import os
import shutil

import pytest

from brain import config, db, indexer


class FakeEmbedder:
    name = "fake:hash"
    dim = 8

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += len(texts)
        return [[b / 255 for b in hashlib.sha256(t.encode()).digest()[:8]] for t in texts]


@pytest.fixture
def env(tmp_path, docs):
    cfg = config.Config(folders=[docs], path=tmp_path / "c.toml")
    conn = db.connect(tmp_path / "brain.db")
    return cfg, conn, FakeEmbedder(), docs


def run(cfg, conn, emb):
    stats = indexer.Stats()
    indexer.check_embedder(conn, emb)
    indexer.store(conn, emb, indexer.plan(conn, cfg, stats), stats)
    return stats


def counts(conn):
    return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("files", "chunks", "chunks_vec")}


def test_full_then_noop(env):
    cfg, conn, emb, docs = env
    s = run(cfg, conn, emb)
    assert s.added == 8 and not s.failed
    c = counts(conn)
    assert c["files"] == 8 and c["chunks"] == c["chunks_vec"] > 0
    calls = emb.calls
    s = run(cfg, conn, emb)
    assert (s.unchanged, s.added, s.updated) == (8, 0, 0) and emb.calls == calls


def test_touch_without_change_does_not_reembed(env):
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    calls = emb.calls
    os.utime(docs / "mod.py", (1, 1))
    s = run(cfg, conn, emb)
    assert s.unchanged == 8 and emb.calls == calls


def test_edit_reembeds_only_changed_chunks(env):
    cfg, conn, emb, docs = env
    (docs / "long.md").write_text("\n\n".join(f"# Section {i}\n" + f"para {i} " * 200 for i in range(6)))
    run(cfg, conn, emb)
    before = emb.calls
    text = (docs / "long.md").read_text().replace("para 5 ", "changed ", 1)
    (docs / "long.md").write_text(text)
    s = run(cfg, conn, emb)
    assert s.updated == 1
    assert 0 < emb.calls - before < 3  # only the edited section's chunk(s)
    assert counts(conn)["chunks"] == counts(conn)["chunks_vec"]


def test_rename_moves_row_without_reembedding(env):
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    calls = emb.calls
    (docs / "sub").mkdir()
    shutil.move(docs / "notes.docx", docs / "sub/renamed_notes.docx")  # test fixture, not user data
    s = run(cfg, conn, emb)
    assert (s.renamed, s.deleted, s.added) == (1, 0, 0) and emb.calls == calls
    assert conn.execute("SELECT count(*) FROM files WHERE path LIKE '%renamed_notes.docx'").fetchone()[0] == 1
    hit = conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'name:renamed'").fetchall()
    assert hit


def test_delete_removes_everything(env):
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    n = counts(conn)
    (docs / "slides.pptx").unlink()
    s = run(cfg, conn, emb)
    assert s.deleted == 1
    after = counts(conn)
    assert after["files"] == n["files"] - 1 and after["chunks"] == after["chunks_vec"] < n["chunks"]
    fts = conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'joins'").fetchone()[0]
    assert fts == 0


def test_duplicate_copy_reuses_embeddings(env):
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    calls = emb.calls
    shutil.copy(docs / "calc.pdf", docs / "calc (1).pdf")
    s = run(cfg, conn, emb)
    assert s.added == 1 and emb.calls == calls and s.chunks_reused > 0


def test_corrupt_file_recorded_not_fatal(env):
    cfg, conn, emb, docs = env
    (docs / "broken.pdf").write_bytes(b"not a pdf")
    s = run(cfg, conn, emb)
    assert len(s.failed) == 1 and s.added == 9
    s = run(cfg, conn, emb)  # not retried until it changes
    assert not s.failed


def test_exclude_patterns(env):
    cfg, conn, emb, docs = env
    (docs / "node_modules").mkdir()
    (docs / "node_modules/x.js").write_text("var a = 1;")
    (docs / "app.min.js").write_text("var b = 2;")
    run(cfg, conn, emb)
    paths = [r[0] for r in conn.execute("SELECT path FROM files")]
    assert not any("node_modules" in p or p.endswith(".min.js") for p in paths)


def test_embedder_change_detected(env):
    cfg, conn, emb, docs = env
    run(cfg, conn, emb)
    other = FakeEmbedder()
    other.name = "fake:other"
    with pytest.raises(indexer.EmbedderChanged):
        indexer.check_embedder(conn, other)
    db.reset(conn)
    run(cfg, conn, other)
    assert db.get_meta(conn, "embedder") == "fake:other"


def test_types_filter_and_dir_only_exclude(env):
    cfg, conn, emb, docs = env
    (docs / "sub").mkdir()
    (docs / "sub/deep.pdf").write_bytes((docs / "calc.pdf").read_bytes())
    (docs / "sub/deep.md").write_text("# deep")
    cfg.types = ["pdf"]
    cfg.exclude = cfg.exclude + ["*/"]
    run(cfg, conn, emb)
    paths = sorted(os.path.basename(r[0]) for r in conn.execute("SELECT path FROM files"))
    assert paths == ["calc.pdf"]  # md filtered by type, sub/ not descended into
    cfg.exclude = cfg.exclude[:-1]
    s = run(cfg, conn, emb)
    assert s.added == 1  # sub/deep.pdf now included; deep.md still filtered
