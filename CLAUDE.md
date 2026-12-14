# brain

Local semantic search over the user's files. Python + uv, Typer/Rich CLI, Textual TUI,
SQLite (FTS5 + sqlite-vec), Ollama for embeddings/LLM.

- Run: `uv run brain <cmd>`; tests: `uv run pytest`.
- Indexed folders are **read-only** — never write, move or delete anything in them.
- Embedder and LLM are behind `brain/models/` interfaces; select by `"provider:model"` strings in config.
- Config: `~/.config/brain/config.toml` (override with `BRAIN_CONFIG`); DB: `~/.local/share/brain/brain.db`
  (override dir with `BRAIN_DATA_DIR`) — tests must use the overrides, never the real DB.
- Target: Hyprland 0.53+ (`windowrule = ..., match:class ...` syntax), Omarchy helpers (`omarchy-launch-*`).
