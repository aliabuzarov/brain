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

# Local Ollama models only. Changing the embedder requires a full re-index.
embedder = "ollama:bge-m3"
llm = "ollama:{llm}"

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
    inference_config_error: str | None = field(default=None, init=False)
    ollama_url: str = "http://localhost:11434"
    keep_alive: str | int | float = "2m"
    index_on_battery: bool = False
    ocr: bool = False
    # Mass-deletion guard: withhold a root's deletions if they exceed BOTH limits (--allow-mass-delete).
    mass_delete_ratio: float = 0.5
    mass_delete_min: int = 20
    path: Path = CONFIG_PATH

    @property
    def db_path(self) -> Path:
        return DATA_DIR / "brain.db"


def ensure_config(path: Path | None = None) -> bool:
    """Create the config from the template if missing. Returns True if created."""
    path = CONFIG_PATH if path is None else path
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(llm=DEFAULT_LLM))
    return True


def load(path: Path | None = None) -> Config:
    path = CONFIG_PATH if path is None else path
    ensure_config(path)
    cfg = Config(path=path)
    try:
        raw = tomllib.loads(path.read_text())
    except (tomllib.TOMLDecodeError, UnicodeError):
        cfg.inference_config_error = "Brain configuration is invalid. Fix the TOML syntax to enable local inference."
        return cfg
    except OSError:
        cfg.inference_config_error = "Brain configuration could not be read."
        return cfg
    for key, value in raw.items():
        if key in Config.__dataclass_fields__ and key not in {"folders", "path", "inference_config_error"}:
            setattr(cfg, key, value)
    folders = raw.get("folders", [])
    if not isinstance(folders, list) or not all(isinstance(folder, str) for folder in folders):
        cfg.inference_config_error = "Brain configuration requires folders to be a list of paths."
    else:
        try:
            cfg.folders = [Path(folder).expanduser().resolve() for folder in folders]
        except (OSError, RuntimeError, ValueError):
            cfg.inference_config_error = "Brain configuration contains an invalid folder path."
    if any(raw.get(key, "") != "" for key in ("cloud_llm", "anthropic_api_key", "openai_api_key")):
        cfg.inference_config_error = "Legacy cloud configuration is unsupported. Remove the cloud model and API key settings."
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
