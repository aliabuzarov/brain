import threading
import time

import pytest

from brain import config, db, indexer, watcher

from .test_indexer import FakeEmbedder


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


@pytest.fixture
def live(tmp_path, monkeypatch):
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "a.md").write_text("# A\nalpha content\n")
    cfg = config.Config(folders=[folder], path=tmp_path / "c.toml")
    monkeypatch.setattr(config.Config, "db_path", property(lambda self: tmp_path / "brain.db"))
    monkeypatch.setattr(watcher, "DEBOUNCE", 0.5)
    on_ac = {"v": True}
    monkeypatch.setattr(watcher.power, "on_ac_power", lambda: on_ac["v"])
    emb = FakeEmbedder()
    # initial explicit index (the watcher only reconciles an existing index)
    conn = db.connect(cfg.db_path)
    stats = indexer.Stats()
    indexer.store(conn, emb, indexer.plan(conn, cfg, stats), stats)
    conn.close()
    stop = threading.Event()
    t = threading.Thread(target=watcher.run, args=(cfg, emb, stop), daemon=True)
    t.start()
    time.sleep(1.5)  # observer up + initial reconcile
    yield cfg, folder, on_ac
    stop.set()
    t.join(5)


def paths(cfg):
    conn = db.connect(cfg.db_path)
    try:
        return sorted(r[0].rsplit("/", 1)[-1] for r in conn.execute("SELECT path FROM files"))
    finally:
        conn.close()


def fts_hits(cfg, term):
    conn = db.connect(cfg.db_path)
    try:
        return conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (term,)).fetchone()[0]
    finally:
        conn.close()


def test_create_edit_rename_delete(live):
    cfg, folder, _ = live
    (folder / "b.md").write_text("# B\nbeta content\n")
    assert wait_for(lambda: paths(cfg) == ["a.md", "b.md"])

    (folder / "b.md").write_text("# B\ngamma content\n")
    assert wait_for(lambda: fts_hits(cfg, "gamma") == 1 and fts_hits(cfg, "beta") == 0)

    (folder / "b.md").rename(folder / "c.md")  # test fixture file, not user data
    assert wait_for(lambda: paths(cfg) == ["a.md", "c.md"])

    (folder / "c.md").unlink()
    assert wait_for(lambda: paths(cfg) == ["a.md"])


def test_new_subfolder_and_ignored_files(live):
    cfg, folder, _ = live
    (folder / "sub").mkdir()
    (folder / "sub/d.py").write_text("def d():\n    return 1\n")
    (folder / "image.png").write_bytes(b"\x89PNG")
    (folder / "node_modules").mkdir()
    (folder / "node_modules/x.js").write_text("var x;")
    assert wait_for(lambda: "d.py" in paths(cfg))
    time.sleep(1)
    assert paths(cfg) == ["a.md", "d.py"]


def test_battery_defers_until_ac(live):
    cfg, folder, on_ac = live
    on_ac["v"] = False
    (folder / "e.md").write_text("# E\nepsilon\n")
    time.sleep(2.5)
    assert "e.md" not in paths(cfg)
    on_ac["v"] = True
    assert wait_for(lambda: "e.md" in paths(cfg))
