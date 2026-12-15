"""Open a search result at the exact page / slide / line."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess

# desktop-file id -> (binary, argv builder for a 1-based physical page index). Always the
# physical index, never the printed label. Verified via --help on the dev machine (2026-12-15):
# evince/papers `-i, --page-index` = page number, `-p, --page-label` = label. zathura and okular
# weren't installed there; per their manuals zathura `-P/--page` and okular `-p/--page` take the
# 1-based page number, and mupdf takes it as the second positional argument.
PDF_VIEWERS = {
    "org.pwmt.zathura": ("zathura", lambda f, p: ["zathura", "-P", str(p), f]),
    "zathura": ("zathura", lambda f, p: ["zathura", "-P", str(p), f]),
    # evince/papers: -i is the 1-based physical page index (-p is the printed page *label*)
    "org.gnome.Evince": ("evince", lambda f, p: ["evince", "-i", str(p), f]),
    "evince": ("evince", lambda f, p: ["evince", "-i", str(p), f]),
    "org.gnome.Papers": ("papers", lambda f, p: ["papers", "-i", str(p), f]),
    "okularApplication_pdf": ("okular", lambda f, p: ["okular", "-p", str(p), f]),
    "org.kde.okular": ("okular", lambda f, p: ["okular", "-p", str(p), f]),
    "mupdf": ("mupdf", lambda f, p: ["mupdf", f, str(p)]),
}
TERMINAL_EDITORS = {"nvim", "vim", "vi", "nano", "micro", "hx", "helix", "kak"}


def default_app(mime: str) -> str | None:
    try:
        out = subprocess.run(["xdg-mime", "query", "default", mime],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.removesuffix(".desktop") or None


def pdf_viewer() -> tuple[str | None, bool]:
    """(desktop id, supports page jump)."""
    app = default_app("application/pdf")
    if app and app in PDF_VIEWERS and shutil.which(PDF_VIEWERS[app][0]):
        return app, True
    return app, False


def editor() -> str:
    return os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nvim"


def _detach(argv: list[str]) -> None:
    """Start a GUI/terminal app independent of us (own session; own systemd scope under uwsm)."""
    if shutil.which("uwsm-app"):
        argv = ["uwsm-app", "--", *argv]
    subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def editor_argv(path: str, line: int) -> tuple[list[str], bool]:
    """(argv, needs a terminal)."""
    ed = shlex.split(editor())
    name = os.path.basename(ed[0])
    if name in ("code", "codium", "code-oss", "cursor"):
        return [*ed, "-g", f"{path}:{line}"], False
    if name in ("hx", "helix"):
        return [*ed, f"{path}:{line}"], True
    return [*ed, f"+{line}", path], name in TERMINAL_EDITORS


def open_at(path: str, ftype: str, kind: str, target: int, in_terminal: bool = False) -> str:
    """Open `path` at page/slide/line `target`. Returns a short description of what ran.

    in_terminal: the caller owns an interactive terminal, so a terminal editor can run in
    the foreground; otherwise it is launched in a new terminal window.
    """
    if ftype == "pdf":
        app, jump = pdf_viewer()
        argv = PDF_VIEWERS[app][1](path, target) if jump and app else ["xdg-open", path]
        _detach(argv)
        return " ".join(argv)
    if kind == "line":
        argv, needs_term = editor_argv(path, target)
        if needs_term and in_terminal:
            subprocess.call(argv)
        elif needs_term:
            _detach(["xdg-terminal-exec", "--", *argv])
        else:
            _detach(argv)
        return " ".join(argv)
    # pptx / docx / ipynb: no CLI page/slide jump in LibreOffice — open the file
    _detach(["xdg-open", path])
    return f"xdg-open {path}"
