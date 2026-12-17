"""`brain doctor`: environment checks. Each check returns (status, name, detail)."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess

from . import opener, power
from .config import Config
from .models.embedder import make_embedder
from .models.llm import make_llm
from .models.ollama import LocalInferenceError, validate_config

OK, WARN, FAIL = "ok", "warn", "fail"


def run(cfg: Config) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    add = lambda s, n, d="": out.append((s, n, d))  # noqa: E731

    add(OK, "config", str(cfg.path))
    if cfg.folders:
        missing = [f for f in cfg.folders if not f.is_dir()]
        add(FAIL if missing else OK, "folders",
            f"missing: {', '.join(map(str, missing))}" if missing else f"{len(cfg.folders)} configured")
        if cfg.db_path.exists():  # don't create a database just to check
            from . import db, indexer
            conn = db.connect(cfg.db_path)
            try:
                for f in cfg.folders:
                    state = indexer.root_state(conn, f)
                    if state == indexer.ROOT_OK:
                        state = indexer.root_record(conn, f).get("status", indexer.ROOT_OK)
                    if state in (indexer.ROOT_UNMOUNTED, indexer.ROOT_PARTIAL):
                        add(WARN, "folder", f"{f}: {state} at last check — skipped by indexing, index preserved")
                pending = db.pending_count(conn)
                add(WARN if pending else OK, "embeddings",
                    f"{pending} chunks pending embedding (keyword-searchable) — run `brain index` when Ollama "
                    "is available" if pending else "every chunk has a vector")
            finally:
                conn.close()
    else:
        add(WARN, "folders", "none configured yet (`brain index` will ask)")

    # sqlite: extension loading + sqlite-vec + FTS5 trigram
    try:
        conn = sqlite3.connect(":memory:")
        conn.enable_load_extension(True)
        import sqlite_vec
        sqlite_vec.load(conn)
        vec = conn.execute("select vec_version()").fetchone()[0]
        add(OK, "sqlite-vec", f"python sqlite3 loads extensions; sqlite {sqlite3.sqlite_version}, vec {vec}")
    except Exception as e:  # AttributeError if Python built without extension support
        add(FAIL, "sqlite-vec", f"cannot load extension: {e}")
    try:
        sqlite3.connect(":memory:").execute(
            "create virtual table t using fts5(x, tokenize='trigram')")
        add(OK, "fts5", "unicode61 + trigram tokenizers available")
    except sqlite3.Error as e:
        add(FAIL, "fts5", str(e))

    # Use the same metadata checks as inference, with no inference requests.
    try:
        endpoint = validate_config(cfg)
    except LocalInferenceError as e:
        add(FAIL, "ollama", str(e))
    else:
        for role, model in (("embedder", make_embedder(cfg)), ("llm", make_llm(cfg.llm, cfg))):
            try:
                model.verify()
            except LocalInferenceError as e:
                add(FAIL, role, str(e))
            else:
                add(OK, role, f"{model.name} verified at {endpoint} with Ollama cloud features disabled")

    # Openers
    app, jump = opener.pdf_viewer()
    add(OK if jump else WARN, "pdf viewer",
        f"{app} (page jump)" if jump else f"{app or 'none'} (no page-jump support; plain xdg-open)")
    ed = opener.editor()
    add(OK if shutil.which(ed.split()[0]) else WARN, "editor", ed)
    add(OK if shutil.which("xdg-terminal-exec") else WARN, "terminal", "xdg-terminal-exec")

    # Optional OCR
    if shutil.which("tesseract"):
        langs = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True).stdout
        have = [l for l in ("eng", "aze") if l in langs.split()]
        add(OK if len(have) == 2 else WARN, "ocr (optional)",
            f"tesseract langs: {', '.join(have) or 'none'}"
            + ("" if "aze" in have else " — install tesseract-data-aze for Azerbaijani"))
    else:
        add(WARN, "ocr (optional)", "tesseract not installed")

    ac = power.on_ac_power()
    add(OK, "power", f"{'AC' if ac else 'battery'}; index_on_battery={cfg.index_on_battery}")
    return out
