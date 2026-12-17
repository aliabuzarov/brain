"""`brain` command-line interface."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import config as config_mod

app = typer.Typer(help="Local, private semantic search over your own files.", no_args_is_help=True,
                  pretty_exceptions_show_locals=False)
console = Console()
err_console = Console(stderr=True)

# Exit codes (documented in README): 1 = error, 3 = a folder was unavailable and skipped (its
# index kept), 4 = deletions withheld by the mass-deletion guard, 5 = a search index failed,
# 6 = indexed for keyword search but some chunks are still pending embedding.
EXIT_ROOT_SKIPPED = 3
EXIT_MASS_DELETE_WITHHELD = 4
EXIT_SEARCH_BACKEND = 5
EXIT_EMBEDDING_PENDING = 6


@app.callback()
def _main() -> None:
    """Local, private semantic search over your own files."""


def _cfg() -> config_mod.Config:
    if config_mod.ensure_config():
        err_console.print(f"[dim]Created config at {config_mod.CONFIG_PATH}[/]")
    return config_mod.load()


def _ask_folders(cfg: config_mod.Config) -> None:
    console.print("[bold]No folders configured yet.[/] Enter folders to index (read-only), one per line; "
                  "empty line to finish.")
    folders: list[Path] = []
    while True:
        raw = typer.prompt("folder", default="", show_default=False).strip()
        if not raw:
            break
        p = Path(raw).expanduser().resolve()
        if p.is_dir():
            folders.append(p)
        else:
            console.print(f"[red]not a directory:[/] {p}")
    if not folders:
        raise typer.Exit(1)
    config_mod.save_folders(cfg, folders)
    console.print(f"Saved to {cfg.path}")


@app.command()
def index(reindex: bool = typer.Option(False, "--reindex", help="Drop the index and rebuild everything."),
          allow_mass_delete: bool = typer.Option(
              False, "--allow-mass-delete", help="Apply deletions even if a folder loses most of its files.")
          ) -> None:
    """Index configured folders (incremental). Files become keyword-searchable first, then embedded;
    if Ollama is unavailable, embedding is left pending for the next run."""
    from rich.progress import (BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn,
                               TimeElapsedColumn, TimeRemainingColumn)

    from . import db, indexer, power
    from .models.embedder import make_embedder
    from .models.ollama import LocalInferenceError

    cfg = _cfg()
    emb, emb_error = None, None
    try:
        emb = make_embedder(cfg)
        emb.verify()
    except LocalInferenceError as e:
        if reindex:  # rebuilding drops the index first (until it is made atomic): never without embeddings
            err_console.print(f"[red]Indexing blocked.[/] {e}")
            raise typer.Exit(1) from None
        emb, emb_error = None, str(e)
        err_console.print(f"[yellow]Embedding unavailable — indexing for keyword search only.[/] {e}",
                          soft_wrap=True)
    if not cfg.folders:
        _ask_folders(cfg)
    indexer.low_priority()
    if not power.on_ac_power():
        console.print("[yellow]On battery[/] — indexing anyway since you asked explicitly.")

    with indexer.Lock():
        conn = db.connect(cfg.db_path)
        if reindex:
            db.reset(conn)
        try:
            if emb is not None:
                indexer.check_embedder(conn, emb)
        except indexer.EmbedderChanged:
            if not typer.confirm("Embedder changed. Rebuild the whole index?"):
                raise typer.Exit(1)
            db.reset(conn)

        stats = indexer.Stats()
        cols = (SpinnerColumn(), TextColumn("{task.description}"), BarColumn(), MofNCompleteColumn(),
                TimeElapsedColumn(), TextColumn("ETA"), TimeRemainingColumn())
        with Progress(*cols, console=console, transient=False) as prog:
            scan = prog.add_task("Scanning", total=None)
            jobs = indexer.plan(conn, cfg, stats, allow_mass_delete=allow_mass_delete,
                                on_extract=lambda p: prog.update(scan, description=f"Extracting {p.name[:40]}"))
            prog.update(scan, description=f"Scanned {stats.scanned} files", total=1, completed=1)
            indexer.write_lexical(conn, jobs, stats)
            stats.pending = db.pending_count(conn)
            if emb is not None and stats.pending:
                task = prog.add_task(f"Embedding {stats.pending} chunks", total=stats.pending)
                try:
                    indexer.embed_pending(conn, emb, stats, progress=lambda n: prog.advance(task, n))
                except LocalInferenceError as e:
                    emb_error = str(e)

    console.print(
        f"[green]Done.[/] {stats.added} added, {stats.updated} updated, {stats.renamed} renamed, "
        f"{stats.deleted} deleted, {stats.unchanged} unchanged · chunks: {stats.chunks_embedded} embedded, "
        f"{stats.chunks_reused} reused")
    for path, err in stats.failed:
        console.print(f"[yellow]skipped[/] {path}: {err}")
    skipped = {r: rs for r, rs in stats.roots.items() if rs.status != indexer.ROOT_OK}
    for root, rs in skipped.items():
        if rs.status == indexer.ROOT_PARTIAL and rs.failed != [root]:
            console.print(f"[yellow]⚠ {root}: partial — {len(rs.failed)} unreadable path(s) skipped, "
                          f"index preserved ({rs.kept} files)[/]")
            for f in rs.failed[:5]:
                console.print(f"    [dim]{f}[/]")
        else:
            console.print(f"[yellow]⚠ {root}: {rs.status} — skipped, index preserved ({rs.kept} files)[/]",
                          soft_wrap=True)
    for root, n in stats.withheld.items():
        console.print(f"[yellow]⚠ {root}: {n} deletions withheld (more than "
                      f"{cfg.mass_delete_ratio:.0%} of its files) — rerun with --allow-mass-delete if intended[/]",
                      soft_wrap=True)
    if stats.pending:
        console.print(f"[yellow]⚠ {stats.pending} chunks pending embedding[/] ({emb_error or 'embedding stopped'}). "
                      "They are keyword-searchable; run `brain index` again when Ollama is available.",
                      soft_wrap=True)
    if skipped:
        raise typer.Exit(EXIT_ROOT_SKIPPED)
    if stats.withheld:
        raise typer.Exit(EXIT_MASS_DELETE_WITHHELD)
    if stats.pending:
        raise typer.Exit(EXIT_EMBEDDING_PENDING)


def parse_since(value: str | None) -> float | None:
    """'7d', '2w', '3m', '1y', or an ISO date → unix time."""
    import re
    import time
    from datetime import datetime

    if not value:
        return None
    if m := re.fullmatch(r"(\d+)\s*([dwmy])", value.strip().lower()):
        days = int(m[1]) * {"d": 1, "w": 7, "m": 30, "y": 365}[m[2]]
        return time.time() - days * 86400
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        raise typer.BadParameter("use e.g. 7d, 2w, 3m, 1y or 2026-09-01") from None


def _keyword_only(reason: str) -> None:
    err_console.print(f"[yellow]Keyword search only. {reason}[/]")


def _partial_results(error) -> None:
    err_console.print(f"[yellow]Partial results — a search index failed: {error}[/]", soft_wrap=True)


def _search_failed(error) -> typer.Exit:
    err_console.print(f"[red]Search failed.[/] {error}", soft_wrap=True)
    return typer.Exit(EXIT_SEARCH_BACKEND)


def open_index(cfg: config_mod.Config, need_embedder: bool = True, *,
               on_inference_unavailable: Callable[[str], None] = _keyword_only):
    """(conn, embedder or None). Falls back to keyword-only search if Ollama is unavailable."""
    from . import db
    from .models.embedder import make_embedder
    from .models.ollama import LocalInferenceError

    conn = db.connect(cfg.db_path)
    if not need_embedder:
        return conn, None
    try:
        emb = make_embedder(cfg)
        stored = db.get_meta(conn, "embedder")
        if stored and stored != emb.name:
            on_inference_unavailable("Index was built with a different embedder. Run `brain index` to rebuild.")
            return conn, None
        emb.verify()
    except LocalInferenceError as e:
        on_inference_unavailable(str(e))
        return conn, None
    return conn, emb


def render_results(results) -> None:
    from rich.text import Text

    home = str(Path.home())
    for i, r in enumerate(results, start=1):
        head = Text.assemble((f"{i:>2} ", "bold cyan"), (r.name, "bold"), ("  ·  ", "dim"), (r.location, "green"))
        if r.heading:
            head.append(f"  ·  {r.heading[:60]}", style="italic dim")
        head.append(f"   {r.score:.3f}", style="dim")
        snip = Text(r.snippet)
        for s, e in r.spans or []:
            snip.stylize("bold yellow", s, e)
        console.print(head)
        console.print(Text("    ") + snip)
        console.print(Text("    " + r.path.replace(home, "~", 1), style="dim"))


@app.command()
def search(
    query: str = typer.Argument(..., help="What you're looking for, in plain language."),
    type_: list[str] = typer.Option(None, "--type", "-t", help="pdf, pptx, docx, md, txt, ipynb, code"),
    folder: Path = typer.Option(None, "--folder", "-f", help="Only files under this folder."),
    since: str = typer.Option(None, "--since", "-s", help="Modified since: 7d, 2w, 3m, 1y or 2026-09-01."),
    limit: int = typer.Option(10, "--limit", "-k"),
    plain: bool = typer.Option(False, "--plain", help="One line per result (for dmenu/Walker)."),
    save_to: Path = typer.Option(None, "--save-to", help="Write results here instead of the per-user default "
                                 "(use one file per session, e.g. from Walker)."),
) -> None:
    """Hybrid (semantic + keyword) search. Then `brain open N` opens result N."""
    from .search import Filters, SearchBackendError, save_last
    from .search import search as do_search

    cfg = _cfg()
    conn, emb = open_index(cfg)
    filt = Filters(types=type_ or None, folder=folder.expanduser().resolve() if folder else None,
                   since=parse_since(since))
    try:
        results = do_search(conn, emb, query, k=limit, filters=filt, on_inference_unavailable=_keyword_only,
                            on_backend_warning=_partial_results)
    except SearchBackendError as e:
        raise _search_failed(e) from None
    save_last(results, save_to, query=query)
    if plain:
        for r in results:
            print(f"{r.name} · {r.location} — {' '.join(r.snippet.split())[:140]}")
        return
    if not results:
        console.print("[dim]No results.[/]")
        return
    render_results(results)


@app.command("open")
def open_cmd(n: int = typer.Argument(1, help="Result number from the last search."),
             from_: Path = typer.Option(None, "--from", help="Results file written by `search --save-to`.")
             ) -> None:
    """Open result N of the last search at its page/slide/line."""
    import sys

    from . import db, indexer
    from .opener import open_at
    from .search import load_last, stale

    results = load_last(from_)
    if not 1 <= n <= len(results):
        console.print(f"[red]No result #{n}[/] (last search had {len(results)}).")
        raise typer.Exit(1)
    r = results[n - 1]
    cfg = _cfg()
    root = next((f for f in cfg.folders if Path(r["path"]).is_relative_to(f)), None)
    if root is not None:
        conn = db.connect(cfg.db_path)
        try:
            state = indexer.root_state(conn, root)
        finally:
            conn.close()
        if state != indexer.ROOT_OK:
            console.print(f"[red]Can't open {Path(r['path']).name}:[/] its folder {root} is {state}. "
                          "Mount or reconnect it and try again.", soft_wrap=True)
            raise typer.Exit(EXIT_ROOT_SKIPPED)
    if stale(r):
        console.print(f"[red]{Path(r['path']).name} changed since this search[/] — its page/line may have "
                      "moved. Search again.", soft_wrap=True)
        raise typer.Exit(1)
    ran = open_at(r["path"], r["ftype"], r["kind"], r.get("focus") or r["start"], in_terminal=sys.stdout.isatty())
    console.print(f"[dim]{ran}[/]")


@app.command()
def ui() -> None:
    """Floating search UI: live results, Enter opens at the spot, Tab = ask mode."""
    from .tui import run

    run()


@app.command()
def ask(
    question: str = typer.Argument(..., help="Question about your notes (English or Azerbaijani)."),
    k: int = typer.Option(5, "--sources", "-k", help="Number of excerpts to give the model."),
) -> None:
    """Answer from your notes with citations using a local model."""
    from .models.llm import make_llm
    from .models.ollama import LocalInferenceError
    from .rag import ask as do_ask
    from .rag import tag
    from .search import SearchBackendError, save_last

    cfg = _cfg()
    try:
        llm = make_llm(cfg.llm, cfg)
        llm.verify()
        conn, emb = open_index(cfg)
        try:
            sources, stream = do_ask(conn, emb, llm, question, k=k, on_backend_warning=_partial_results)
        finally:
            conn.close()
        console.print(f"[dim]{llm.name} · {len(sources)} sources[/]\n")
        for piece in stream:
            console.out(piece, end="", highlight=False)
    except LocalInferenceError as e:
        err_console.print(f"[red]Answer unavailable.[/] {e}")
        raise typer.Exit(1) from None
    except SearchBackendError as e:
        raise _search_failed(e) from None
    except KeyboardInterrupt:
        return
    console.print()
    if sources:
        save_last(sources, query=question)
        console.print("\n[bold]Sources[/] [dim](brain open N)[/]")
        for i, r in enumerate(sources, start=1):
            console.print(f" [cyan]{i}[/] {tag(r)}" + (f" [dim]{r.heading[:60]}[/]" if r.heading else ""))


@app.command()
def watch(verbose: bool = typer.Option(False, "-v", "--verbose")) -> None:
    """Watch folders and keep the index fresh (run via systemd --user)."""
    import logging

    from . import indexer, watcher
    from .models.embedder import make_embedder
    from .models.ollama import LocalInferenceError

    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(levelname)s %(message)s")  # journald adds timestamps
    cfg = _cfg()
    try:
        emb = make_embedder(cfg)
    except LocalInferenceError as e:
        err_console.print(f"[red]Watcher blocked.[/] {e}")
        raise typer.Exit(1) from None
    if not cfg.folders:
        console.print("[red]No folders configured.[/] Run `brain index` first.")
        raise typer.Exit(1)
    indexer.low_priority()
    try:
        watcher.run(cfg, emb)
    except KeyboardInterrupt:
        pass


@app.command()
def status() -> None:
    """Index size, last run, models."""
    import time

    from . import db, indexer
    from .models.ollama import LocalInferenceError, validate_config

    cfg = _cfg()
    conn = db.connect(cfg.db_path)
    by_type = conn.execute("SELECT type, count(*) FROM files GROUP BY type ORDER BY 2 DESC").fetchall()
    n_chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    empty = conn.execute("SELECT count(*) FROM files f WHERE error IS NULL AND NOT EXISTS "
                         "(SELECT 1 FROM chunks c WHERE c.file_id = f.id)").fetchone()[0]
    failed = conn.execute("SELECT count(*) FROM files WHERE error IS NOT NULL").fetchone()[0]
    last = db.get_meta(conn, "last_index")
    size = sum(p.stat().st_size for p in cfg.db_path.parent.glob(cfg.db_path.name + "*"))

    t = Table(show_header=False, box=None, padding=(0, 1))
    lines = []
    for f in cfg.folders:
        rec, live = indexer.root_record(conn, f), indexer.root_state(conn, f)
        state = live if live != indexer.ROOT_OK else rec.get("status", "not indexed yet")
        ok_at = time.strftime("%Y-%m-%d %H:%M", time.localtime(rec["last_ok"])) if "last_ok" in rec else "never"
        colour = "green" if state == indexer.ROOT_OK else "yellow"
        lines.append(f"{f}  [{colour}]{state}[/] [dim](last ok scan {ok_at})[/]")
    t.add_row("[bold]folders[/]", "\n".join(lines) or "[yellow]none[/]")
    t.add_row("[bold]files[/]", f"{sum(c for _, c in by_type)}  ("
              + ", ".join(f"{c} {ty}" for ty, c in by_type) + ")")
    pending = db.pending_count(conn)
    t.add_row("[bold]chunks[/]", str(n_chunks) + (f"  [yellow]({pending} pending embedding)[/]" if pending else ""))
    if empty or failed:
        t.add_row("[bold]no text[/]", f"{empty} files without extractable text (scans?), {failed} failed")
    t.add_row("[bold]last index[/]", time.strftime("%Y-%m-%d %H:%M", time.localtime(float(last))) if last else "never")
    try:
        validate_config(cfg)
    except LocalInferenceError as e:
        t.add_row("[bold]inference[/]", str(e))
    else:
        stored = db.get_meta(conn, "embedder")
        embedder = "index built with a different embedder" if stored and stored != cfg.embedder else cfg.embedder
        t.add_row("[bold]embedder[/]", f"{embedder} (dim {db.get_meta(conn, 'dim') or '?'})")
        t.add_row("[bold]llm[/]", cfg.llm)
    t.add_row("[bold]database[/]", f"{cfg.db_path}  ({size / 1e6:.1f} MB)")
    console.print(t)


@app.command()
def doctor() -> None:
    """Check Ollama, models, sqlite-vec, viewers and other dependencies."""
    from . import doctor as doc

    results = doc.run(_cfg())
    table = Table(show_header=False, box=None, padding=(0, 1))
    style = {doc.OK: "[green]✓[/]", doc.WARN: "[yellow]![/]", doc.FAIL: "[red]✗[/]"}
    for status, name, detail in results:
        table.add_row(style[status], f"[bold]{name}[/]", detail)
    console.print(table)
    if any(s == doc.FAIL for s, *_ in results):
        raise typer.Exit(1)
