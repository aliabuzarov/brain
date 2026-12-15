"""R2: a root that is missing, unmounted or partly unreadable must never wipe its index."""

import json
import os
import shutil
import time

import pytest
from typer.testing import CliRunner

from brain import cli, config, db, indexer, search

from .test_indexer import FakeEmbedder
from .test_watcher import live, paths  # noqa: F401  (pytest fixture + helper)


def reindex(cfg, conn, **kw):
    stats = indexer.Stats()
    emb = FakeEmbedder()
    indexer.check_embedder(conn, emb)
    indexer.store(conn, emb, indexer.plan(conn, cfg, stats, **kw), stats)
    return stats


def under(conn, root):
    """Rows for files under `root` in every store: files, chunks, both FTS indexes, vectors."""
    files = [r[0] for r in conn.execute("SELECT id FROM files WHERE path LIKE ?", (f"{root}/%",))]
    ids = [r[0] for r in conn.execute(
        f"SELECT id FROM chunks WHERE file_id IN ({','.join('?' * len(files))})", files)]
    marks = ",".join("?" * len(ids))
    return {"files": len(files), "chunks": len(ids), **{
        t: conn.execute(f"SELECT count(*) FROM {t} WHERE rowid IN ({marks})", ids).fetchone()[0]
        for t in ("chunks_fts", "chunks_tri", "chunks_vec")}}


def make_root(path, word, n=3):
    path.mkdir()
    for i in range(n):
        (path / f"{word}{i}.md").write_text(f"# {word} {i}\n{word}word number {i}\n")
    return path


@pytest.fixture
def roots(tmp_path):
    a, b = make_root(tmp_path / "a", "alpha"), make_root(tmp_path / "b", "beta")
    cfg = config.Config(folders=[a, b], path=tmp_path / "c.toml")
    conn = db.connect(tmp_path / "brain.db")
    reindex(cfg, conn)
    return cfg, conn, a, b


def test_missing_root_preserves_index(roots, tmp_path):
    cfg, conn, a, b = roots
    before = under(conn, b)
    assert before["files"] == 3 and before["chunks"] == before["chunks_vec"] > 0
    shutil.move(b, tmp_path / "b_away")  # test fixture, not user data
    s = reindex(cfg, conn)
    assert under(conn, b) == before and s.deleted == 0
    assert s.roots[b].status == "missing" and s.roots[a].status == "ok"
    hits = search.search(conn, None, "betaword", k=10)  # files under the missing root stay searchable
    assert any(h.path.startswith(str(b)) for h in hits)


def test_unmounted_root_preserves_index(roots, tmp_path, monkeypatch):
    cfg, conn, a, b = roots
    before = under(conn, b)
    away = tmp_path / "b_disk"
    away.mkdir()
    for f in b.iterdir():  # the mountpoint is left empty, as after an unmount
        shutil.move(f, away / f.name)
    real = os.stat
    monkeypatch.setattr(indexer, "_device", lambda p: 999_999 if p == b else real(p).st_dev, raising=False)
    s = reindex(cfg, conn)
    assert under(conn, b) == before and s.deleted == 0
    assert s.roots[b].status == "unmounted"


def test_device_change_with_same_files_is_not_unmounted(roots, monkeypatch):
    """btrfs/USB device numbers can change across reboots; the same files on disk mean the same data."""
    cfg, conn, a, b = roots
    real = os.stat
    monkeypatch.setattr(indexer, "_device", lambda p: 999_999 if p == b else real(p).st_dev)
    (b / "beta0.md").unlink()
    s = reindex(cfg, conn)
    assert s.roots[b].status == "ok" and s.deleted == 1
    assert json.loads(db.get_meta(conn, f"root:{b}"))["dev"] == 999_999


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_permission_error_subtree_preserves_only_that_subtree(roots):
    cfg, conn, a, b = roots
    sub = make_root(b / "sub", "gamma")
    reindex(cfg, conn)
    kept = under(conn, sub)
    (b / "beta0.md").unlink()
    sub.chmod(0)
    try:
        s = reindex(cfg, conn)
    finally:
        sub.chmod(0o755)
    assert under(conn, sub) == kept and kept["files"] == 3
    assert s.deleted == 1 and not (conn.execute("SELECT 1 FROM files WHERE path=?", (str(b / "beta0.md"),))
                                   .fetchone())
    assert s.roots[b].status == "partial" and s.roots[b].failed == [sub]


def test_healthy_root_still_deletes_removed_file(roots):
    cfg, conn, a, b = roots
    (a / "alpha0.md").unlink()
    s = reindex(cfg, conn)
    assert s.deleted == 1 and s.roots[a].status == "ok"
    assert under(conn, a)["files"] == 2 and under(conn, a)["chunks"] == under(conn, a)["chunks_vec"]


def test_rename_not_paired_across_unavailable_root(roots, tmp_path):
    cfg, conn, a, b = roots
    before = under(conn, b)
    shutil.copy(b / "beta0.md", a / "copied.md")  # same content hash as a file under b
    shutil.move(b, tmp_path / "b_away")
    s = reindex(cfg, conn)
    assert (s.renamed, s.added, s.deleted) == (0, 1, 0)
    assert under(conn, b) == before


def test_mass_delete_guard_blocks_then_allows_with_flag(tmp_path):
    root = make_root(tmp_path / "many", "item", n=30)
    cfg = config.Config(folders=[root], path=tmp_path / "c.toml")
    conn = db.connect(tmp_path / "brain.db")
    reindex(cfg, conn)
    for i in range(25):
        (root / f"item{i}.md").unlink()
    s = reindex(cfg, conn)
    assert s.deleted == 0 and s.withheld == {root: 25} and under(conn, root)["files"] == 30
    s = reindex(cfg, conn, allow_mass_delete=True)
    assert s.deleted == 25 and not s.withheld and under(conn, root)["files"] == 5


def test_mass_delete_thresholds_configurable(tmp_path):
    root = make_root(tmp_path / "few", "item", n=4)
    cfg = config.Config(folders=[root], path=tmp_path / "c.toml", mass_delete_min=1, mass_delete_ratio=0.5)
    conn = db.connect(tmp_path / "brain.db")
    reindex(cfg, conn)
    for i in range(3):
        (root / f"item{i}.md").unlink()
    s = reindex(cfg, conn)
    assert s.deleted == 0 and s.withheld == {root: 3}


def test_watcher_root_deletion_does_not_wipe_index(live):  # noqa: F811
    cfg, folder, _ = live
    shutil.rmtree(folder)  # the test's own folder
    time.sleep(3)  # debounce (0.5 s) + batch + full rescan
    assert paths(cfg) == ["a.md"]
    conn = db.connect(cfg.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'alpha'").fetchone()[0] == 1
    finally:
        conn.close()


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    class Emb(FakeEmbedder):
        def verify(self):
            pass

    monkeypatch.setattr("brain.models.embedder.make_embedder", lambda cfg: Emb())
    monkeypatch.setattr(indexer, "low_priority", lambda: None)
    monkeypatch.setattr("brain.power.on_ac_power", lambda: True)
    a, b = make_root(tmp_path / "a", "alpha"), make_root(tmp_path / "b", "beta")
    config.ensure_config()
    config.save_folders(config.load(), [a, b])
    return a, b


def test_index_exit_code_when_root_skipped(cli_env, tmp_path):
    a, b = cli_env
    runner = CliRunner()
    assert runner.invoke(cli.app, ["index"]).exit_code == 0
    shutil.move(b, tmp_path / "b_away")
    result = runner.invoke(cli.app, ["index"])
    assert result.exit_code == cli.EXIT_ROOT_SKIPPED == 3
    assert f"{b}: missing — skipped, index preserved (3 files)" in result.output
    status = runner.invoke(cli.app, ["status"])
    assert "missing" in status.output


def test_open_on_unavailable_root_explains(cli_env, tmp_path, monkeypatch):
    a, b = cli_env
    runner = CliRunner()
    runner.invoke(cli.app, ["index"])
    search.save_last([search.Result(**{**dict.fromkeys(search.Result.__dataclass_fields__),
                                       "path": str(b / "beta0.md"), "ftype": "md", "kind": "line",
                                       "start": 1, "end": 2})])
    shutil.move(b, tmp_path / "b_away")
    opened = []
    monkeypatch.setattr("brain.opener.open_at", lambda *a, **k: opened.append(a) or "")
    result = runner.invoke(cli.app, ["open", "1"])
    assert result.exit_code == cli.EXIT_ROOT_SKIPPED and not opened
    assert "missing" in result.output


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_watcher_paths_unreadable_file_does_not_affect_siblings(roots):
    cfg, conn, a, b = roots
    sub = make_root(b / "sub", "gamma")
    reindex(cfg, conn)
    (b / "beta0.md").unlink()
    sub.chmod(0)
    try:
        s = reindex(cfg, conn, paths=[sub / "gamma0.md", b / "beta0.md", b / "beta1.md"])
    finally:
        sub.chmod(0o755)
    left = {os.path.basename(r[0]) for r in conn.execute("SELECT path FROM files")}
    assert s.deleted == 1 and "beta0.md" not in left and {"gamma0.md", "beta1.md"} <= left
