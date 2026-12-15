"""R8: each search session has its own results file; opening never crosses sessions."""

import json
import os
import stat

import pytest
from typer.testing import CliRunner

from brain import cli, search

from .test_reconciliation import cli_env  # noqa: F401  (pytest fixture)


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr("brain.opener.open_at", lambda path, *a, **k: calls.append(path) or f"open {path}")
    return calls


def test_concurrent_sessions_do_not_cross(cli_env, opened, tmp_path):  # noqa: F811
    a, b = cli_env
    runner = CliRunner()
    assert runner.invoke(cli.app, ["index"]).exit_code == 0
    fa, fb = tmp_path / "session-a.json", tmp_path / "session-b.json"
    assert runner.invoke(cli.app, ["search", "--plain", "--save-to", str(fa), "alphaword"]).exit_code == 0
    assert runner.invoke(cli.app, ["search", "--plain", "--save-to", str(fb), "betaword"]).exit_code == 0
    assert runner.invoke(cli.app, ["open", "--from", str(fa), "1"]).exit_code == 0
    assert runner.invoke(cli.app, ["open", "--from", str(fb), "1"]).exit_code == 0
    assert opened[0].startswith(str(a)) and opened[1].startswith(str(b))


def test_results_write_is_atomic(tmp_path, monkeypatch):
    (tmp_path / "out").mkdir()
    target = tmp_path / "out/res.json"
    r = search.Result(1, str(target), "md", "line", 1, 1, None, "t", 1.0)
    search.save_last([r], target, query="first")
    before = target.read_text()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    def crash(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(search.os, "replace", crash)
    with pytest.raises(OSError):
        search.save_last([r, r], target, query="second")
    assert target.read_text() == before  # never half-written
    assert sorted(p.name for p in target.parent.iterdir()) == ["res.json"]  # temp file cleaned up


def test_open_from_explicit_file(cli_env, opened, tmp_path):  # noqa: F811
    a, b = cli_env
    runner = CliRunner()
    runner.invoke(cli.app, ["index"])
    f = tmp_path / "walker.json"
    runner.invoke(cli.app, ["search", "--plain", "--save-to", str(f), "betaword"])
    runner.invoke(cli.app, ["search", "--plain", "alphaword"])  # default file: must not interfere
    saved = json.loads(f.read_text())
    assert saved["query"] == "betaword" and saved["saved_at"] > 0 and saved["results"][0]["path"].startswith(str(b))
    assert runner.invoke(cli.app, ["open", "--from", str(f), "2"]).exit_code == 0
    assert opened == [saved["results"][1]["path"]]
    missing = runner.invoke(cli.app, ["open", "--from", str(tmp_path / "nope.json"), "1"])
    assert missing.exit_code == 1 and "No result #1" in missing.output


def test_default_last_results_still_works(cli_env, opened, tmp_path):  # noqa: F811
    a, b = cli_env
    runner = CliRunner()
    runner.invoke(cli.app, ["index"])
    assert runner.invoke(cli.app, ["search", "alphaword"]).exit_code == 0
    default = tmp_path / "run/brain/last_results.json"
    assert default.exists() and stat.S_IMODE(default.stat().st_mode) == 0o600
    assert stat.S_IMODE(default.parent.stat().st_mode) == 0o700
    assert runner.invoke(cli.app, ["open", "1"]).exit_code == 0
    assert opened and opened[0].startswith(str(a))


def test_default_falls_back_to_data_dir_without_runtime_dir(monkeypatch, tmp_path):
    from brain import config

    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert search.results_path() == config.DATA_DIR / "last_results.json"


def test_open_refuses_stale_entry(cli_env, opened, tmp_path):  # noqa: F811
    a, b = cli_env
    runner = CliRunner()
    runner.invoke(cli.app, ["index"])
    runner.invoke(cli.app, ["search", "alphaword"])
    target = json.loads((tmp_path / "run/brain/last_results.json").read_text())["results"][0]["path"]
    with open(target, "a") as f:  # the test's own fixture file
        f.write("edited after the search\n")
    os.utime(target, (1, 1))
    result = runner.invoke(cli.app, ["open", "1"])
    assert result.exit_code == 1 and "changed since" in result.output and not opened
