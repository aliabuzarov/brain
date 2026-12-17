"""R4 regression coverage using synthetic content and intercepted HTTP transport."""

from __future__ import annotations

import asyncio
import ipaddress
import json
from contextlib import closing

import httpcore
import httpx
import pytest
from textual.widgets import Input, Markdown, Static
from typer.testing import CliRunner

from brain import cli, config, db, indexer, watcher
from brain.models.embedder import make_embedder
from brain.models.llm import make_llm
from brain.models.ollama import LocalInferenceError
from brain.tui import BrainApp

from .test_indexer import FakeEmbedder


DOCUMENT = "Synthetic doc sentinel for integration by parts."
QUERY = "integration by parts"
SECRET = "DUMMY_LEGACY_CREDENTIAL_SENTINEL"
PAYLOAD_ROUTES = {"/api/embed", "/api/chat"}


class OllamaFixture:
    def __init__(self):
        self.requests = []
        self.responses = {}
        self.cloud = {"disabled": True, "source": "env"}
        self.models = [
            {"name": name, "model": name, "digest": "a" * 64}
            for name in ("bge-m3:latest", "qwen3.5:4b")
        ]
        self.show = {
            "bge-m3:latest:local": {"capabilities": ["embedding"]},
            "qwen3.5:4b:local": {"capabilities": ["completion", "thinking"]},
        }

    def handle(self, transport, request):
        self.requests.append(request)
        assert not isinstance(transport._pool, httpcore.HTTPProxy), "HTTPX selected a proxy transport"
        assert ipaddress.ip_address(request.url.host.strip("[]")).is_loopback, request.url
        assert "authorization" not in request.headers
        assert SECRET.encode() not in request.content
        path = request.url.path
        if path not in PAYLOAD_ROUTES:
            assert DOCUMENT.encode() not in request.content and QUERY.encode() not in request.content
        if path in self.responses:
            response = self.responses[path]
            return response(request) if callable(response) else response
        if path == "/api/status":
            return httpx.Response(200, json={"cloud": self.cloud})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": self.models})
        if path == "/api/show":
            body = json.loads(request.content)
            assert set(body) == {"model"}
            return httpx.Response(200, json=self.show[body["model"]])
        if path == "/api/embed":
            body = json.loads(request.content)
            assert body["model"] == "bge-m3:latest:local"
            return httpx.Response(200, json={"embeddings": [[1.0] * 8 for _ in body["input"]]})
        if path == "/api/chat":
            body = json.loads(request.content)
            assert body["model"] == "qwen3.5:4b:local" and body["think"] is False
            return httpx.Response(200, text='{"message":{"content":"Synthetic answer."},"done":true}\n')
        pytest.fail(f"Unexpected HTTP request: {request.url}")

    @property
    def paths(self):
        return [request.url.path for request in self.requests]

    @property
    def payloads(self):
        return [request for request in self.requests if request.url.path in PAYLOAD_ROUTES]


@pytest.fixture
def ollama(monkeypatch):
    server = OllamaFixture()

    def intercept(transport, request):
        return server.handle(transport, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", intercept)
    return server


@pytest.fixture
def notes(tmp_path, monkeypatch):
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "synthetic.md").write_text(DOCUMENT)
    monkeypatch.setattr(indexer, "low_priority", lambda: None)
    monkeypatch.setattr(watcher.power, "on_ac_power", lambda: True)
    config.ensure_config()
    cfg = config.load()
    config.save_folders(cfg, [folder])
    return cfg


@pytest.fixture
def indexed_notes(notes):
    emb = FakeEmbedder()
    emb.name = notes.embedder
    with closing(db.connect(notes.db_path)) as conn:
        stats = indexer.Stats()
        indexer.store(conn, emb, indexer.plan(conn, notes, stats), stats)
    return notes


@pytest.mark.parametrize("endpoint", [
    "http://offhost.example:11434", "http://0.0.0.0:11434", "http://localhost.evil:11434",
    "http://127.1:11434", "http://2130706433:11434", "http://127.00.0.1:11434",
    "http://localhost.:11434", "http://[::ffff:127.0.0.1]:11434", "http://[::1%25lo]:11434",
    f"http://username:{SECRET}@127.0.0.1:11434", "http://127.0.0.1:11434/proxy",
    "http://127.0.0.1:11434?", "http://127.0.0.1:11434#", "http://127.0.0.1:11434//",
    "http://127.0.0.1:65536", "http://127.0.0.1:\t11434", "https://127.0.0.1:11434",
])
def test_invalid_endpoint_blocks_all_model_requests(endpoint, ollama):
    cfg = config.Config(ollama_url=endpoint)
    with pytest.raises(LocalInferenceError, match="direct HTTP loopback") as e:
        make_embedder(cfg).embed([DOCUMENT])
    assert SECRET not in str(e.value)
    with pytest.raises(LocalInferenceError, match="direct HTTP loopback"):
        list(make_llm(cfg.llm, cfg).stream("system", QUERY))
    assert ollama.requests == []


@pytest.mark.parametrize("origin,host", [
    ("http://localhost:11434/", "127.0.0.1"), ("http://127.0.0.9:11434", "127.0.0.9"),
    ("http://[::1]:11434", "::1"),
])
def test_verified_local_inference_with_hostile_environment(origin, host, monkeypatch, ollama):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, f"http://user:{SECRET}@proxy.example:8080")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OLLAMA_API_KEY"):
        monkeypatch.setenv(name, SECRET)
    cfg = config.load()
    cfg.ollama_url = origin
    assert make_embedder(cfg).embed([DOCUMENT]) == [[1.0] * 8]
    assert list(make_llm(cfg.llm, cfg).stream("system", QUERY)) == ["Synthetic answer."]
    assert ollama.paths == ["/api/status", "/api/tags", "/api/show", "/api/embed",
                            "/api/status", "/api/tags", "/api/show", "/api/chat"]
    assert all(r.url.host.strip("[]") == host for r in ollama.requests)


@pytest.mark.parametrize("cloud", [
    {"disabled": False, "source": "none"}, {"disabled": "true", "source": "config"},
    {"disabled": 1, "source": "config"}, {"disabled": True},
    {"disabled": True, "source": "none"}, {"disabled": True, "source": ["env"]}, None,
])
def test_unverified_policy_precedes_model_metadata_and_payload(cloud, ollama):
    ollama.cloud = cloud
    with pytest.raises(LocalInferenceError, match="cloud"):
        make_embedder(config.Config()).embed([DOCUMENT])
    assert ollama.paths == ["/api/status"]


@pytest.mark.parametrize("override", [
    {"digest": ""}, {"name": "other:latest"}, {"model": "other:latest"},
    {"remote_host": "https://offhost.example"}, {"remote_model": "elsewhere"},
])
def test_unverified_inventory_blocks_payload(override, ollama):
    ollama.models[0].update(override)
    with pytest.raises(LocalInferenceError, match="installed locally"):
        make_embedder(config.Config()).embed([DOCUMENT])
    assert ollama.paths == ["/api/status", "/api/tags"]


@pytest.mark.parametrize("metadata", [
    {"capabilities": ["embedding"], "remote_model": "elsewhere"},
    {"capabilities": ["embedding"], "remote_host": "https://offhost.example"},
    {"capabilities": ["embedding"], "remote_host": None},
    {"capabilities": ["completion"]}, {"capabilities": "embedding"},
])
def test_unverified_model_metadata_blocks_payload(metadata, ollama):
    ollama.show["bge-m3:latest:local"] = metadata
    with pytest.raises(LocalInferenceError, match="installed locally"):
        make_embedder(config.Config()).embed([DOCUMENT])
    assert ollama.paths == ["/api/status", "/api/tags", "/api/show"]


@pytest.mark.parametrize("route", ["/api/status", "/api/tags", "/api/show", "/api/embed", "/api/chat"])
def test_redirects_are_never_followed(route, ollama):
    ollama.responses[route] = httpx.Response(307, headers={"Location": "http://redirect.example/inference"})
    cfg = config.Config()
    with pytest.raises(LocalInferenceError):
        if route == "/api/chat":
            list(make_llm(cfg.llm, cfg).stream("system", QUERY))
        else:
            make_embedder(cfg).embed([DOCUMENT])
    assert ollama.paths[-1] == route
    assert len(ollama.payloads) == (route in PAYLOAD_ROUTES)


@pytest.mark.parametrize("line,diagnostic", [
    (f'ollama_url = "http://user:{SECRET}@127.0.0.1:11434"', "loopback"),
    (f'embedder = "openai:{SECRET}"', "Legacy cloud"),
    (f'llm = "anthropic:{SECRET}"', "Legacy cloud"),
    (f'llm = "openai:{SECRET}"', "Legacy cloud"),
    ('llm = "ollama:qwen3.5:4b-cloud"', "routing aliases"),
    (f'openai_api_key = "{SECRET}"', "Legacy cloud"),
    (f'anthropic_api_key = "{SECRET}"', "Legacy cloud"),
    (f'cloud_llm = "{SECRET}"', "Legacy cloud"),
    (f'cloud_llm = "{SECRET}', "configuration is invalid"),
    ("keep_alive = 2026-12-14", "keep_alive"),
    ("keep_alive = nan", "keep_alive"),
    (f'keep_alive = "{SECRET}"', "keep_alive"),
    ('keep_alive = "999999999999h"', "keep_alive"),
])
def test_unsafe_config_rejects_cli_paths_but_keeps_keyword_results(line, diagnostic, indexed_notes, ollama):
    key = line.split(" = ", 1)[0]
    lines = [existing for existing in indexed_notes.path.read_text().splitlines()
             if not existing.startswith(f"{key} =")]
    indexed_notes.path.write_text("\n".join([*lines, line, ""]))
    original = indexed_notes.path.read_bytes()
    runner = CliRunner()
    for args in (["ask", QUERY], ["watch"], ["index", "--reindex"], ["doctor"]):
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 1, result.output
        assert diagnostic in result.output
        assert SECRET not in result.output
    result = runner.invoke(cli.app, ["search", "--plain", QUERY])
    assert result.exit_code == 0
    assert DOCUMENT in result.stdout
    assert diagnostic in result.stderr and "Keyword search only" in result.stderr
    assert diagnostic not in result.stdout and SECRET not in result.output
    assert indexed_notes.path.read_bytes() == original
    assert ollama.requests == []


def test_empty_legacy_options_are_compatible_and_cloud_cli_option_is_removed(notes, ollama):
    with notes.path.open("a") as fp:
        fp.write('\ncloud_llm = ""\nopenai_api_key = ""\nanthropic_api_key = ""\n')
    result = CliRunner().invoke(cli.app, ["ask", "--cloud", QUERY])
    assert result.exit_code == 2 and "No such option" in result.output
    assert ollama.requests == []
    result = CliRunner().invoke(cli.app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "verified" in result.output
    assert len(ollama.requests) == 6 and ollama.payloads == []


def test_cli_indexes_and_answers_with_verified_local_models(notes, ollama):
    runner = CliRunner()
    result = runner.invoke(cli.app, ["index"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli.app, ["search", "--plain", QUERY])
    assert result.exit_code == 0 and DOCUMENT in result.stdout
    result = runner.invoke(cli.app, ["ask", QUERY])
    assert result.exit_code == 0 and "Synthetic answer." in result.stdout
    assert [r.url.path for r in ollama.payloads] == ["/api/embed", "/api/embed", "/api/embed", "/api/chat"]
    assert DOCUMENT in ollama.payloads[-1].content.decode() and QUERY in ollama.payloads[-1].content.decode()


def test_cli_late_policy_failure_falls_back_without_query_payload(indexed_notes, ollama):
    def status(_):
        disabled = ollama.paths.count("/api/status") == 1
        return httpx.Response(200, json={"cloud": {"disabled": disabled, "source": "env"}})

    ollama.responses["/api/status"] = status
    result = CliRunner().invoke(cli.app, ["search", "--plain", QUERY])
    assert result.exit_code == 0 and DOCUMENT in result.stdout
    assert "cloud features are enabled" in result.stderr and "Keyword search only" in result.stderr
    assert ollama.paths == ["/api/status", "/api/tags", "/api/show", "/api/status"]


def test_cli_dimension_mismatch_falls_back_to_keyword_results(indexed_notes, ollama):
    ollama.responses["/api/embed"] = httpx.Response(200, json={"embeddings": [[1.0] * 7]})
    result = CliRunner().invoke(cli.app, ["search", "--plain", QUERY])
    assert result.exit_code == 0 and DOCUMENT in result.stdout
    assert "Keyword search only" in result.stderr and "dimension" in result.stderr
    assert [r.url.path for r in ollama.payloads] == ["/api/embed"]


def test_cli_creates_missing_config_without_polluting_plain_output(indexed_notes, ollama):
    indexed_notes.path.unlink()
    ollama.cloud = {"disabled": False, "source": "none"}
    result = CliRunner().invoke(cli.app, ["search", "--plain", QUERY])
    assert result.exit_code == 0 and DOCUMENT in result.stdout
    assert len(result.stdout.splitlines()) == 1
    assert "Created config" in result.stderr and "Keyword search only" in result.stderr
    assert indexed_notes.path.is_file()
    assert ollama.paths == ["/api/status"]


@pytest.mark.parametrize("duration", [
    120, -1, 0.5, "1m30.5s", "-1h", "0", "9223372036854775807ns", "-9223372036854775808ns",
])
def test_supported_keep_alive_settings_reach_local_payload(duration, ollama):
    cfg = config.Config(keep_alive=duration)
    assert make_embedder(cfg).embed([DOCUMENT]) == [[1.0] * 8]
    assert json.loads(ollama.payloads[0].content)["keep_alive"] == duration


@pytest.mark.parametrize("body", ['{}\n', '{"message":{"content":"Partial answer."},"done":false}\n'])
def test_cli_reports_truncated_generation_as_unavailable(body, indexed_notes, ollama):
    ollama.responses["/api/chat"] = httpx.Response(200, text=body)
    result = CliRunner().invoke(cli.app, ["ask", QUERY])
    assert result.exit_code == 1 and "Answer unavailable" in result.stderr
    assert "ended before generation finished" in result.stderr
    if "Partial answer." in body:
        assert "Partial answer." in result.stdout


def test_ask_checks_generation_before_sending_query(indexed_notes, ollama):
    ollama.show["qwen3.5:4b:local"]["remote_host"] = "https://offhost.example"
    result = CliRunner().invoke(cli.app, ["ask", QUERY])
    assert result.exit_code == 1 and "Answer unavailable" in result.output
    assert ollama.paths == ["/api/status", "/api/tags", "/api/show"]


def test_reindex_blocks_before_touching_existing_database(indexed_notes, ollama):
    ollama.cloud = {"disabled": False, "source": "none"}
    original = indexed_notes.db_path.read_bytes()
    result = CliRunner().invoke(cli.app, ["index", "--reindex"])
    assert result.exit_code == 1 and "Indexing blocked" in result.output
    assert indexed_notes.db_path.read_bytes() == original
    assert ollama.paths == ["/api/status"]


def test_watcher_blocked_embedding_indexes_lexically_and_retries(indexed_notes, caplog, ollama):
    class StopAfterRetry:
        def __init__(self):
            self.waits = []

        def wait(self, delay):
            self.waits.append(delay)
            return len(self.waits) > 2

    ollama.cloud = {"disabled": False, "source": "none"}
    (indexed_notes.folders[0] / "synthetic.md").write_text("New synthetic document")
    stop = StopAfterRetry()
    watcher.run(indexed_notes, make_embedder(indexed_notes), stop=stop)
    assert stop.waits == [1.0, 30, 1.0]
    assert "cloud features are enabled" in caplog.text and "will retry" in caplog.text
    assert ollama.paths == ["/api/status"]
    with closing(db.connect(indexed_notes.db_path)) as conn:  # R1: the edit is keyword-searchable, unembedded
        assert conn.execute("SELECT text FROM chunks").fetchone()[0] == "New synthetic document"
        assert db.pending_count(conn) == 1


def test_tui_keyword_and_ask_fail_closed_with_redacted_diagnostics(indexed_notes, ollama, monkeypatch):
    with indexed_notes.path.open("a") as fp:
        fp.write(f'\ncloud_llm = "{SECRET}"\n')
    updates = []
    update = Markdown.update

    def capture(widget, text):
        updates.append(text)
        return update(widget, text)

    monkeypatch.setattr(Markdown, "update", capture)

    async def exercise():
        app = BrainApp()
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            app.query_one("#query", Input).value = QUERY
            await pilot.pause()
            await app.workers.wait_for_complete()
            assert app.results and DOCUMENT in app.results[0].text
            status = str(app.query_one("#status", Static).content)
            assert "Keyword search only" in status and "Legacy cloud" in status and SECRET not in status
            await pilot.press("tab", "enter")
            await pilot.pause()
            await app.workers.wait_for_complete()

    # Let Textual close its app and workers before closing the test loop.
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(exercise())
    finally:
        loop.close()
    assert any("Answer unavailable" in text and "Legacy cloud" in text for text in updates)
    assert all(SECRET not in text for text in updates)
    assert ollama.requests == []
