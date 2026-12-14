"""`brain doctor`: environment checks. Each check returns (status, name, detail)."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess

import httpx

from . import opener, power
from .config import Config

OK, WARN, FAIL = "ok", "warn", "fail"


def _ollama_models(cfg: Config) -> list[str] | None:
    try:
        r = httpx.get(f"{cfg.ollama_url}/api/tags", timeout=3)
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    return [m["name"] for m in r.json().get("models", [])]


def _has_model(installed: list[str], spec: str) -> bool:
    name = spec.split(":", 1)[1]
    if ":" not in name:
        name += ":latest"
    return name in installed


def run(cfg: Config) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    add = lambda s, n, d="": out.append((s, n, d))  # noqa: E731

    add(OK, "config", str(cfg.path))
    if cfg.folders:
        missing = [f for f in cfg.folders if not f.is_dir()]
        add(FAIL if missing else OK, "folders",
            f"missing: {', '.join(map(str, missing))}" if missing else f"{len(cfg.folders)} configured")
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

    # Ollama
    models = _ollama_models(cfg)
    if models is None:
        add(FAIL, "ollama", f"not reachable at {cfg.ollama_url} (systemctl --user start ollama)")
    else:
        ver = httpx.get(f"{cfg.ollama_url}/api/version", timeout=3).json().get("version", "?")
        add(OK, "ollama", f"v{ver} at {cfg.ollama_url}, keep_alive={cfg.keep_alive}")
        for role, spec in (("embedder", cfg.embedder), ("llm", cfg.llm)):
            if spec.startswith("ollama:"):
                ok = _has_model(models, spec)
                add(OK if ok else FAIL, role,
                    spec if ok else f"{spec} not pulled (ollama pull {spec.split(':', 1)[1]})")
            else:
                add(OK, role, spec)
    if cfg.cloud_llm:
        provider = cfg.cloud_llm.split(":", 1)[0]
        key = {"anthropic": cfg.anthropic_api_key, "openai": cfg.openai_api_key}.get(provider)
        add(OK if key else WARN, "cloud_llm", cfg.cloud_llm + ("" if key else " (no API key set)"))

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
