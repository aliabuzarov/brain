# brain

Local, private semantic search over your own files: lecture PDFs, slides, notes, code,
textbooks. Ask in plain English or Azerbaijani, get the file + page/slide/line, and open it
right there. Optionally get an answer written from your notes, with citations.

Search runs on your laptop with SQLite and a trusted local Ollama daemon. Brain sends
inference inputs only after verifying that Ollama has disabled cloud features and that
the selected model is installed locally.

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
   Environment=OLLAMA_NO_CLOUD=1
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
| `brain open 3` | Open result 3 of the last search (`--from FILE` with `search --save-to FILE` keeps sessions separate; results live in `$XDG_RUNTIME_DIR/brain/`, mode 0600, and `open` refuses a file changed since the search): PDF at the page (Evince `-i`, zathura `-P`, okular `-p`), code/text in `$EDITOR` at the line (`nvim +N`, `code -g f:N`), PPTX/DOCX with the default app |
| `brain ask "Zəncir qaydası nədir?"` | Answer from your notes using local generation, streamed with source citations in the question's language |
| `brain ui` | The TUI: live results as you type, ↑/↓, Enter opens, Tab = ask mode, Esc quits |
| `brain index` | Incremental index with progress bar + ETA. `--reindex` rebuilds from scratch, `--allow-mass-delete` see below |
| `brain watch` | The watcher (normally run by systemd) |
| `brain status` | Folder availability + last ok scan, files, chunks, last index, models, DB size |
| `brain doctor` | Checks Ollama's cloud policy and installed models using metadata, plus sqlite-vec, FTS5, viewers, editor and OCR |

Search tips: typing without Azerbaijani letters works (`zencir qaydasi` finds *zəncir qaydası*);
suffixed forms match (`törəmə` finds *törəməsini*); file names and section headings are
searchable and weighted higher.

**Unavailable folders never lose their index.** A folder that is missing, unmounted (its
device changed and none of its indexed files are there) or partly unreadable is skipped:
nothing under it, or under the unreadable subfolders, is deleted, and it stays searchable.
If a scan would delete more than half of a folder's indexed files *and* more than 20 files
(`mass_delete_ratio`, `mass_delete_min`), those deletions are withheld until you run
`brain index --allow-mass-delete`. The watcher follows the same rules.

**Search errors are never shown as "no results".** If one search index fails (word, trigram
or vector), you get the other indexes' results plus a warning on stderr / in the TUI status
line / as a Walker notification. If all of them fail, search stops with an error. A locked
database is retried for up to 3 s first.

Exit codes: `0` ok (including a search with no matches) · `1` error · `3` a folder was
unavailable and skipped (also `brain open` on such a folder) · `4` deletions withheld by the
mass-deletion guard · `5` a search index failed (`search`, `ask`) · `6` indexed for keyword
search, but some chunks are still pending embedding.

**Keyword search never waits for embeddings.** `brain index` first makes new and edited files
keyword-searchable, then embeds them in small batches. If Ollama is down (or stops midway),
the rest stay *pending*: `brain status` and `brain doctor` show how many, and the next
`brain index` or watcher pass embeds only those. Interrupting loses at most one batch.

## Config — `~/.config/brain/config.toml`

```toml
folders = ["~/Uni", "~/Notes"]
exclude = ["node_modules", ".venv", ".git", "__pycache__", "dist", "build", "*.min.js"]
#          "*/" (trailing slash = directories only) stops descending into subfolders
types = []                    # e.g. ["pdf", "pptx"]; empty = all supported
embedder = "ollama:bge-m3"
llm = "ollama:qwen3.5:4b"
ollama_url = "http://127.0.0.1:11434"
keep_alive = "2m"
index_on_battery = false      # watcher waits for AC power
ocr = false                   # tesseract for scanned PDF pages + .png/.jpg
mass_delete_ratio = 0.5       # withhold a folder's deletions above this share of its files…
mass_delete_min = 20          # …and above this many files (override: --allow-mass-delete)
```

Supported: PDF (pages, TOC section titles), PPTX (slides, titles, tables, speaker notes),
DOCX (paragraphs, heading styles, tables), Markdown/TXT (lines, `#` headings), Jupyter
(cells), code `.py .cpp .h .c .js .ts .sql .java .go .rs` (split by function/class, exact
line ranges), and with `ocr = true` scanned PDFs and images.

Every result has one exact location: a chunk never spans two PDF pages, slides or notebook
cells. PDFs show the printed page label and the physical page when they differ
(`p. 142 (PDF 160)`); `brain open` always jumps to the physical page. Code and text show
`lines 10–40` and open at the best-matching line; notebooks show `cell 4, lines 2–5`.
After upgrading Brain, the next `brain index` re-chunks older files one by one (reusing
vectors for unchanged text); the index stays searchable throughout.

Your files are only ever **read**. The index lives in `~/.local/share/brain/brain.db`.

## Local inference

Point `ollama_url` directly at the trusted Ollama service on this machine. Use an HTTP
loopback address such as `http://127.0.0.1:11434` or `http://[::1]:11434`. Brain maps
`localhost` to `127.0.0.1` without DNS. Use a direct listener without a forwarding proxy
or tunnel. Brain ignores environment proxies and rejects redirects. The Ollama listener
is part of the local trust boundary.

Set `OLLAMA_NO_CLOUD=1` on the Ollama service and restart it, or use the daemon's
`disable_ollama_cloud` setting. Run `brain doctor` to verify the live policy and models.
Brain expects Ollama to report `cloud.disabled=true` with an environment or configuration
source. If Brain cannot verify the embedder, existing keyword search remains available.
Indexing requires a verified embedder, and answers require a verified generation model.
See [Ollama's cloud settings](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).

For older Brain configs, remove any nonempty `cloud_llm`, `anthropic_api_key`, and
`openai_api_key` settings and change remote model specs to installed `ollama:<model>`
specs. Empty entries from the old template are accepted. Brain reports invalid legacy
settings without displaying their values or rewriting the config.

## Swapping models

- Change `llm = "ollama:<model>"` to select an installed generation model. The index can be reused.
- Change `embedder = "ollama:<model>"` to select an installed embedding model. The DB records
  which embedder built it, and `brain index` asks before rebuilding. Search uses keyword results
  until the configured embedder matches the index.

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
(live inotify, battery deferral), OCR, the ask pipeline, and local-only inference. Tests use
temporary databases, fake models, and intercepted inference transport.
