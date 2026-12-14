# brain

Local, private semantic search over your own files: lecture PDFs, slides, notes, code,
textbooks. Ask in plain English or Azerbaijani, get the file + page/slide/line, and open it
right there. Optionally get an answer written from your notes, with citations.

Everything runs on your laptop (Ollama + SQLite). No API keys needed.

```
watched folders ─► watcher (inotify) ─► extract ─► chunk ─► embed (Ollama bge-m3) ─► SQLite
                                                                                  ├─ sqlite-vec (vectors)
                                                                                  ├─ FTS5 unicode61 (words)
                                                                                  └─ FTS5 trigram (substrings)
query ─► vector top-50 + BM25 top-50 + trigram top-50 ─► reciprocal rank fusion ─► results
                                                                                  └─► ask: local LLM + citations
UIs: CLI · floating TUI on SUPER+SHIFT+K · Walker
```

## Install

Requirements (Arch / Omarchy):

```bash
sudo pacman -S ollama ollama-vulkan   # Vulkan backend runs on the Radeon iGPU (~3x faster)
sudo pacman -S tesseract tesseract-data-eng tesseract-data-aze   # optional, for OCR
```

1. **Ollama as a user service** (models live in `~/.ollama/models`, unloaded after 2 min idle):

   ```ini
   # ~/.config/systemd/user/ollama.service
   [Unit]
   Description=Ollama (user) — local models for brain
   After=network.target

   [Service]
   ExecStart=/usr/bin/ollama serve
   Environment=OLLAMA_HOST=127.0.0.1:11434
   Environment=OLLAMA_KEEP_ALIVE=2m
   Environment=OLLAMA_MAX_LOADED_MODELS=1
   Environment=OLLAMA_IGPU_ENABLE=1      # Ollama skips integrated GPUs unless told otherwise
   Nice=10
   IOSchedulingClass=idle
   Restart=on-failure

   [Install]
   WantedBy=default.target
   ```

   ```bash
   systemctl --user enable --now ollama
   ollama pull bge-m3          # embeddings, 1.2 GB, multilingual (handles Azerbaijani)
   ollama pull qwen3.5:4b      # answers for `ask`, 3.3 GB
   ```

2. **brain itself** (editable install puts `brain` on your PATH in `~/.local/bin`):

   ```bash
   cd ~/Projects/brain
   uv tool install --editable . --python /usr/bin/python3
   brain doctor                # everything should be ✓
   brain index                 # asks for folders on first run, then indexes
   ```

3. **Hotkey + floating window** (Hyprland 0.53+ syntax):

   ```ini
   # ~/.config/hypr/bindings.conf
   bindd = SUPER SHIFT, K, Brain search, exec, omarchy-launch-or-focus BrainSearch "uwsm-app -- xdg-terminal-exec --app-id=BrainSearch -e brain ui"

   # ~/.config/hypr/hyprland.conf — reuse Omarchy's floating-window tag (float, center, 875×600)
   windowrule = tag +floating-window, match:class ^BrainSearch$
   ```

4. **Background watcher** (keeps the index fresh; defers work on battery):

   ```bash
   cp contrib/brain-watch.service ~/.config/systemd/user/
   systemctl --user enable --now brain-watch
   journalctl --user -u brain-watch -f      # see what it's doing
   ```

5. **Walker** (optional): `ln -s ~/Projects/brain/contrib/brain-walker ~/.local/bin/` and
   `ln -s ~/Projects/brain/contrib/brain-search.desktop ~/.local/share/applications/`.
   Then type "brain" in Walker → query → pick a result.

## Use

| Command | What it does |
|---|---|
| `brain search "where did we prove the chain rule"` | Hybrid search. Filters: `--type pdf`, `--folder ~/Uni/Calc`, `--since 2w` / `--since 2026-09-01`, `-k 20` |
| `brain open 3` | Open result 3 of the last search: PDF at the page (Evince `-i`, zathura `-P`, okular `-p`), code/text in `$EDITOR` at the line (`nvim +N`, `code -g f:N`), PPTX/DOCX with the default app |
| `brain ask "Zəncir qaydası nədir?"` | Answer from your notes only, streamed, cited as `[file, p. N]`; replies in the question's language; says so if it isn't in your notes. `--cloud` uses `cloud_llm` |
| `brain ui` | The TUI: live results as you type, ↑/↓, Enter opens, Tab = ask mode, Esc quits |
| `brain index` | Incremental index with progress bar + ETA. `--reindex` rebuilds from scratch |
| `brain watch` | The watcher (normally run by systemd) |
| `brain status` | Files, chunks, last index, models, DB size |
| `brain doctor` | Checks Ollama, models, sqlite-vec extension loading, FTS5 trigram, viewer, editor, OCR |

Search tips: typing without Azerbaijani letters works (`zencir qaydasi` finds *zəncir qaydası*);
suffixed forms match (`törəmə` finds *törəməsini*); file names and section headings are
searchable and weighted higher.

## Config — `~/.config/brain/config.toml`

```toml
folders = ["~/Uni", "~/Notes"]
exclude = ["node_modules", ".venv", ".git", "__pycache__", "dist", "build", "*.min.js"]
#          "*/" (trailing slash = directories only) stops descending into subfolders
types = []                    # e.g. ["pdf", "pptx"]; empty = all supported
embedder = "ollama:bge-m3"
llm = "ollama:qwen3.5:4b"
cloud_llm = ""                # e.g. "anthropic:claude-haiku-5-5" or "openai:gpt-4o-mini"
anthropic_api_key = ""        # or ANTHROPIC_API_KEY / OPENAI_API_KEY env vars
openai_api_key = ""
ollama_url = "http://localhost:11434"
keep_alive = "2m"
index_on_battery = false      # watcher waits for AC power
ocr = false                   # tesseract for scanned PDF pages + .png/.jpg
```

Supported: PDF (pages, TOC section titles), PPTX (slides, titles, tables, speaker notes),
DOCX (paragraphs, heading styles, tables), Markdown/TXT (lines, `#` headings), Jupyter
(cells), code `.py .cpp .h .c .js .ts .sql .java .go .rs` (split by function/class, exact
line ranges), and with `ocr = true` scanned PDFs and images.

Your files are only ever **read**. The index lives in `~/.local/share/brain/brain.db`.

## Swapping models

Both models sit behind small interfaces (`brain/models/embedder.py`, `brain/models/llm.py`)
selected by `"provider:model"`:

- **LLM**: change `llm = "ollama:<model>"` (after `ollama pull <model>`). No re-index needed.
  Cloud for `ask` only: set `cloud_llm` + key, run `brain ask --cloud "…"`.
- **Embedder**: change `embedder = "ollama:<model>"` (or `"openai:text-embedding-3-small"`,
  which sends your text to OpenAI — only if you choose it). The DB stores which embedder built
  it; `brain index` will ask before rebuilding. Search falls back to keyword-only until then.
- **New provider**: add a class with `name`, `dim`, `embed()` (or `name`, `stream()`) and a
  branch in `make_embedder` / `make_llm`.

Why these defaults: bge-m3 is multilingual and puts an Azerbaijani sentence close to its English
translation (cosine 0.65 vs 0.35 for unrelated text). qwen3.5:4b was the only one of
qwen3:4b / qwen3.5:4b / gemma3:4b that answered Azerbaijani questions in correct Azerbaijani,
from English sources, with citations, and declined when the answer wasn't in the excerpts.

## Speed and resources

Measured on this laptop (Radeon 780M iGPU via `ollama-vulkan` + `OLLAMA_IGPU_ENABLE=1`):

| | CPU only | iGPU (Vulkan) |
|---|---|---|
| embedding, per ~600-token chunk | 0.74 s | 0.23 s |
| search (query embedding + 3 retrievers + fusion) | | ~30–100 ms |

Embeddings are numerically the same on CPU and GPU (cosine 0.9999 for the same chunk), so you
can switch backends without re-indexing. Check with `ollama ps`: PROCESSOR should say GPU.

Resource use: see the measurements section at the end.

## Uninstall

```bash
systemctl --user disable --now brain-watch; rm ~/.config/systemd/user/brain-watch.service
uv tool uninstall brain
rm ~/.local/bin/brain-walker ~/.local/share/applications/brain-search.desktop
rm -r ~/.local/share/brain ~/.config/brain          # index + config (your files are untouched)
# remove the two lines (bindd … Brain search, windowrule … BrainSearch) from ~/.config/hypr
# optional: systemctl --user disable --now ollama; ollama rm bge-m3 qwen3.5:4b
```

## Development

`uv run pytest` — extractors, chunker, RRF fusion, search (folding, trigram, filters, dedupe),
incremental indexing (edits, renames, deletes, duplicates, embedder change), the watcher
(live inotify, battery deferral), OCR, and the ask pipeline. Tests use a fake embedder and a
temp DB; they never touch your real index.
