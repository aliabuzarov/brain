"""Config loading. ~/.config/brain/config.toml, created from a template on first run."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

_xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
_xdg_data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")

CONFIG_PATH = Path(os.environ.get("BRAIN_CONFIG") or _xdg_config / "brain/config.toml")
DATA_DIR = Path(os.environ.get("BRAIN_DATA_DIR") or _xdg_data / "brain")

DEFAULT_EXCLUDE = ["node_modules", ".venv", ".git", "__pycache__", "dist", "build", "*.min.js"]

TEMPLATE = """\
# brain config
# Folders to index (read-only). Use absolute paths or ~.
folders = []

# Glob patterns matched against each directory name and the file name.
# A trailing "/" matches directories only (e.g. "*/" = don't descend into subfolders).
exclude = ["node_modules", ".venv", ".git", "__pycache__", "dist", "build", "*.min.js"]

# File types to index; empty = all supported.
# Supported: pdf, pptx, docx, md, txt, ipynb, code (.py .cpp .h .c .js .ts .sql .java .go .rs)
types = []

# "<provider>:<model>". Changing the embedder requires a full re-index.
embedder = "ollama:bge-m3"
llm = "ollama:{llm}"

# Optional cloud LLM, used ONLY by `brain ask --cloud` (never for embeddings).
# e.g. "anthropic:claude-haiku-5-5" or "openai:gpt-4o-mini". Keys come from
# ANTHROPIC_API_KEY / OPENAI_API_KEY env vars or the *_api_key fields below.
cloud_llm = ""
anthropic_api_key = ""
openai_api_key = ""

ollama_url = "http://localhost:11434"
keep_alive = "2m"          # how long Ollama keeps a model in RAM after use

index_on_battery = false   # watcher defers indexing until on AC power

# OCR scanned PDF pages and .png/.jpg images with tesseract (eng+aze if installed). Slow.
ocr = false
"""

DEFAULT_LLM = "qwen3.5:4b"  # best of qwen3:4b / qwen3.5:4b / gemma3:4b on Azerbaijani RAG tests


@dataclass
class Config:
    folders: list[Path] = field(default_factory=list)
    exclude: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE))
    types: list[str] = field(default_factory=list)
    embedder: str = "ollama:bge-m3"
    llm: str = f"ollama:{DEFAULT_LLM}"
    cloud_llm: str = ""
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    ollama_url: str = "http://localhost:11434"
    keep_alive: str = "2m"
    index_on_battery: bool = False
    ocr: bool = False
    path: Path = CONFIG_PATH

    @property
    def db_path(self) -> Path:
        return DATA_DIR / "brain.db"


def ensure_config(path: Path = CONFIG_PATH) -> bool:
    """Create the config from the template if missing. Returns True if created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(llm=DEFAULT_LLM))
    return True


def load(path: Path = CONFIG_PATH) -> Config:
    ensure_config(path)
    raw = tomllib.loads(path.read_text())
    cfg = Config(path=path)
    for key, value in raw.items():
        if hasattr(cfg, key) and key != "path":
            setattr(cfg, key, value)
    cfg.folders = [Path(f).expanduser().resolve() for f in raw.get("folders", [])]
    cfg.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY") or cfg.anthropic_api_key
    cfg.openai_api_key = os.environ.get("OPENAI_API_KEY") or cfg.openai_api_key
    return cfg


def save_folders(cfg: Config, folders: list[Path]) -> None:
    """Rewrite only the `folders = [...]` line, keeping the user's comments intact."""
    text = cfg.path.read_text()
    value = "folders = [" + ", ".join(f'"{f}"' for f in folders) + "]"
    text, n = re.subn(r"^folders\s*=\s*\[[^\]]*\]", lambda _: value, text, count=1, flags=re.M)
    if n == 0:
        text = value + "\n" + text
    cfg.path.write_text(text)
    cfg.folders = folders
