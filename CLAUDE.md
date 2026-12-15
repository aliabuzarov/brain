# brain

Local semantic search over the user's files. Python + uv, Typer/Rich CLI, Textual TUI,
SQLite (FTS5 + sqlite-vec), Ollama for embeddings/LLM.

- Run: `uv run brain <cmd>`; tests: `uv run pytest`.
- Indexed folders are **read-only** — never write, move or delete anything in them.
- Select installed models with `"ollama:<model>"` in config. The shared Ollama client validates the loopback endpoint, live cloud policy, and model before sending text.
- Config: `~/.config/brain/config.toml` (override with `BRAIN_CONFIG`); DB: `~/.local/share/brain/brain.db`
  (override dir with `BRAIN_DATA_DIR`) — tests must use the overrides, never the real DB.
- Target: Hyprland 0.53+ (`windowrule = ..., match:class ...` syntax), Omarchy helpers (`omarchy-launch-*`).
