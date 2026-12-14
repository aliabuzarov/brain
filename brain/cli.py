"""`brain` command-line interface."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from . import config as config_mod

app = typer.Typer(help="Local, private semantic search over your own files.", no_args_is_help=True)
console = Console()


@app.callback()
def _main() -> None:
    """Local, private semantic search over your own files."""


def _cfg() -> config_mod.Config:
    if config_mod.ensure_config():
        console.print(f"[dim]Created config at {config_mod.CONFIG_PATH}[/]")
    return config_mod.load()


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
