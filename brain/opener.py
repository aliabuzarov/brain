"""Open a search result at the exact page / slide / line."""

from __future__ import annotations

import os
import shutil
import subprocess

# desktop-file id prefix -> (binary, argv builder for a 1-based physical page)
PDF_VIEWERS = {
    "org.pwmt.zathura": ("zathura", lambda f, p: ["zathura", "-P", str(p), f]),
    "zathura": ("zathura", lambda f, p: ["zathura", "-P", str(p), f]),
    "org.gnome.Evince": ("evince", lambda f, p: ["evince", "-i", str(p), f]),
    "evince": ("evince", lambda f, p: ["evince", "-i", str(p), f]),
    "org.gnome.Papers": ("papers", lambda f, p: ["papers", "-i", str(p), f]),
    "okularApplication_pdf": ("okular", lambda f, p: ["okular", "-p", str(p), f]),
    "org.kde.okular": ("okular", lambda f, p: ["okular", "-p", str(p), f]),
    "mupdf": ("mupdf", lambda f, p: ["mupdf", f, str(p)]),
}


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
