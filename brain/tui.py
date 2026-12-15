"""`brain ui`: live search as you type; Enter opens at the exact spot; Tab toggles ask mode."""

from __future__ import annotations

import time

from textual.content import Content
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Input, Label, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from . import config as config_mod
from .opener import open_at
from .search import Result, SearchBackendError, search

DEBOUNCE = 0.25


def _option(i: int, r: Result) -> Option:
    # Textual-native Content: rich.Text loses spaces at style boundaries when converted
    parts: list = [(r.name, "bold"), ("  ·  ", "dim"), (r.location, "$success")]
    if r.heading:
        parts.append((f"  ·  {r.heading[:50]}", "italic dim"))
    snip = Content(r.snippet.replace("\n", " "))
    for s, e in r.spans or []:
        snip = snip.stylize("bold $warning", s, e)
    return Option(Content.assemble(*parts, "\n", snip), id=str(i))


class BrainApp(App):
    TITLE = "brain"
    CSS = """
    Screen { background: $background; }
    #bar { height: 3; }
    #mode { width: 9; height: 3; content-align: center middle; text-style: bold; color: $accent; }
    #query { width: 1fr; }
    #results { height: 1fr; border: none; padding: 0 1; }
    #results > .option-list--option { padding: 0 0 1 0; }
    #answer { height: 1fr; padding: 0 2; display: none; overflow-y: auto; }
    #status { height: 1; padding: 0 1; color: $text-muted; }
    """
    BINDINGS = [
        Binding("escape", "quit", "Quit", priority=True),
        Binding("tab", "toggle_mode", "Search/Ask", priority=True),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("up", "move(-1)", show=False, priority=True),
        Binding("pagedown", "move(5)", show=False, priority=True),
        Binding("pageup", "move(-5)", show=False, priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        from .cli import open_index

        self.cfg = config_mod.load()
        self.conn, self.embedder = None, None
        self._open_index = open_index
        self._embedding_issue: str | None = None
        self.results: list[Result] = []
        self.mode = "search"
        self._seq = 0

    def compose(self) -> ComposeResult:
        with Horizontal(id="bar"):
            yield Label("SEARCH", id="mode")
            yield Input(placeholder="Search your notes…", id="query")
        yield OptionList(id="results")
        yield Markdown(id="answer")
        yield Static("↑↓ select · Enter open · Tab ask · Esc quit", id="status")

    def on_mount(self) -> None:
        self.query_one("#query", Input).focus()
        self.connect()

    @work(thread=True, exclusive=True, group="init")
    def connect(self) -> None:
        """Open the DB and verify the embedder off the UI thread."""
        issues: list[str] = []
        conn, emb = self._open_index(self.cfg, on_inference_unavailable=issues.append)
        # sqlite connections are bound to their creating thread; reopen per worker instead
        conn.close()
        self.embedder = emb
        if issues:
            self._embedding_issue = issues[0]
            self.call_from_thread(self.set_status, f"Keyword search only. {issues[0]}")

    def set_status(self, msg: str) -> None:
        self.query_one("#status", Static).update(msg)

    # ---- search -------------------------------------------------------------------
    @on(Input.Changed, "#query")
    def _changed(self, event: Input.Changed) -> None:
        if self.mode == "search":
            self._seq += 1
            self.run_search(event.value, self._seq)

    @work(thread=True, exclusive=True, group="search")
    def run_search(self, query: str, seq: int) -> None:
        time.sleep(DEBOUNCE)  # debounce: a newer keystroke cancels/overtakes this one
        if seq != self._seq or not query.strip():
            if not query.strip():
                self.call_from_thread(self.show_results, [], 0.0, seq)
            return
        from . import db

        t = time.time()
        conn = db.connect(self.cfg.db_path)
        issues: list[str] = []
        warnings: list[SearchBackendError] = []
        try:
            results = search(conn, self.embedder, query, k=20, on_inference_unavailable=issues.append,
                             on_backend_warning=warnings.append)
        except SearchBackendError as e:
            self.call_from_thread(self.show_results, [], time.time() - t, seq, backend_issue=f"Search failed. {e}")
            return
        finally:
            conn.close()
        issue = issues[0] if issues else self._embedding_issue
        backend = f"Partial results — a search index failed: {warnings[0]}" if warnings else None
        self.call_from_thread(self.show_results, results, time.time() - t, seq, issue, backend)

    def show_results(self, results: list[Result], took: float, seq: int, inference_issue: str | None = None,
                     backend_issue: str | None = None) -> None:
        if seq != self._seq:
            return
        self.results = results
        ol = self.query_one("#results", OptionList)
        ol.clear_options()
        ol.add_options([_option(i, r) for i, r in enumerate(results)])
        if results:
            ol.highlighted = 0
        if backend_issue:
            self.set_status(backend_issue)
        elif inference_issue:
            self.set_status(f"Keyword search only. {inference_issue}")
        elif results:
            self.set_status(f"{len(results)} results · {took * 1000:.0f} ms · "
                            "↑↓ select · Enter open · Tab ask · Esc quit")

    def action_move(self, delta: int) -> None:
        ol = self.query_one("#results", OptionList)
        if self.mode == "search" and ol.option_count:
            ol.highlighted = max(0, min(ol.option_count - 1, (ol.highlighted or 0) + delta))
        elif self.mode == "ask":
            self.query_one("#answer", Markdown).scroll_relative(y=delta * 3, animate=False)

    @on(OptionList.OptionSelected, "#results")
    def _clicked(self, event: OptionList.OptionSelected) -> None:
        self.open_result(int(event.option.id))

    def open_result(self, i: int) -> None:
        r = self.results[i]
        open_at(r.path, r.ftype, r.kind, r.target, in_terminal=False)
        self.exit()

    # ---- ask ----------------------------------------------------------------------
    def action_toggle_mode(self) -> None:
        self.mode = "ask" if self.mode == "search" else "search"
        ask = self.mode == "ask"
        self.query_one("#mode", Label).update("ASK" if ask else "SEARCH")
        self.query_one("#results").display = not ask
        self.query_one("#answer").display = ask
        inp = self.query_one("#query", Input)
        inp.placeholder = "Ask a question about your notes… (Enter)" if ask else "Search your notes…"
        self.set_status("Enter ask · Tab search · ↑↓ scroll · Esc quit" if ask
                        else "↑↓ select · Enter open · Tab ask · Esc quit")
        if not ask and inp.value:
            self._seq += 1
            self.run_search(inp.value, self._seq)

    @on(Input.Submitted, "#query")
    def _submitted(self, event: Input.Submitted) -> None:
        if self.mode == "search":
            ol = self.query_one("#results", OptionList)
            if self.results and ol.highlighted is not None:
                self.open_result(ol.highlighted)
        elif event.value.strip():
            self.query_one("#answer", Markdown).update("_Searching your notes…_")
            self.run_ask(event.value.strip())

    @work(thread=True, exclusive=True, group="ask")
    def run_ask(self, question: str) -> None:
        from . import db
        from .models.llm import make_llm
        from .models.ollama import LocalInferenceError
        from .rag import ask, tag

        md = self.query_one("#answer", Markdown)
        try:
            llm = make_llm(self.cfg.llm, self.cfg)
            llm.verify()
        except LocalInferenceError as e:
            self.call_from_thread(md.update, f"**Answer unavailable.** {e}")
            return
        conn = db.connect(self.cfg.db_path)
        warnings: list[SearchBackendError] = []
        try:
            sources, stream = ask(conn, self.embedder, llm, question, on_backend_warning=warnings.append)
        except SearchBackendError as e:
            self.call_from_thread(md.update, f"**Search failed.** {e}")
            return
        finally:
            conn.close()
        if warnings:
            self.call_from_thread(self.set_status, f"Partial results — a search index failed: {warnings[0]}")
        self.call_from_thread(md.update, f"_Thinking with {llm.name}…_")
        text, last = "", 0.0
        try:
            for piece in stream:
                text += piece
                if time.time() - last > 0.1:  # throttle re-renders
                    self.call_from_thread(md.update, text)
                    last = time.time()
        except LocalInferenceError as e:
            text += f"\n\n**Answer unavailable.** {e}"
        if sources:
            text += "\n\n---\n**Sources**\n\n" + "\n".join(f"- {tag(r)}" for r in sources)
        self.call_from_thread(md.update, text)


def run() -> None:
    BrainApp().run()
