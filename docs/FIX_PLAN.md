# brain — Full Fix Plan (all open bugs & problems)

> How to use: save this file as `docs/FIX_PLAN.md` in the repo, then tell the agent:
> "Read AGENTS.md, docs/architecture.md and docs/FIX_PLAN.md. Execute the plan starting
> at the first item not marked done in docs/PROGRESS.md. Follow the per-item gates."

---

## 0. Role, context, and global rules

You are the sole engineer on `brain`, a strictly local semantic search engine over the
owner's academic files (EN + AZ). Stack: Python 3.12+/uv, Typer+Rich CLI, Textual TUI,
SQLite (FTS5 unicode61 + FTS5 trigram + sqlite-vec), Ollama on loopback (bge-m3
embeddings, qwen3.5:4b for `ask`). Hybrid retrieval = vector + BM25 + trigram → RRF.

Before starting, read: `AGENTS.md`, `docs/architecture.md`, `docs/roadmap.md`,
`docs/engineering-log.md`, `docs/reports/ENGINEERING_REPORT.md`, `docs/reports/PHASE_0_REPORT.md`.

### Global rules (apply to EVERY item, non-negotiable)
1. **Test-first.** For every bug: write a failing regression test → show it failing on
   the current code → implement the minimal fix → full suite green. No fix without a test
   that would have caught it.
2. **Never touch real data.** Tests use `BRAIN_CONFIG` / `BRAIN_DATA_DIR` overrides and
   `tmp_path`. Never read or write `~/.local/share/brain/brain.db`. Indexed folders are
   read-only, always, including in tests (tests create their own fixtures).
3. **Local only.** No cloud inference, no network except loopback Ollama. Tests use the
   stub/fake embedder and a fake LLM; no test may require a running Ollama unless it's
   marked `@pytest.mark.live` and skipped by default.
4. **Approval gates.** STOP and ask the owner before: adding a dependency, any schema
   change/migration (propose the exact DDL first; prefer additive nullable columns),
   system config changes (systemd, Hyprland, Ollama), model downloads, commits/pushes,
   and moving to the next item.
5. **Surgical diffs.** Change only what the item requires. No drive-by refactors or
   renames. If you find a new bug, log it in `docs/engineering-log.md` and continue.
6. **One item = one commit.** After an item is green: show the diff + test output +
   proposed commit message → wait for approval → commit → update `docs/PROGRESS.md`.
7. **Resumability.** Keep `docs/PROGRESS.md` current after every item: status per item
   (todo / in progress / awaiting approval / done), commit hash, open questions. A new
   session must be able to continue from that file alone.
8. **Single source of truth.** Location formatting, embedder fingerprinting and root
   status each get exactly one implementation that every consumer uses.
9. **Errors are never silent.** No `except Exception: pass`, and no converting errors into
   empty results.

### Per-item deliverables (then STOP)
- Failing-test output, then passing full-suite output (count before → after)
- Full diff; any DDL called out separately
- A short note in `docs/engineering-log.md` (what changed, why, invariants)
- A manual verification checklist the owner can run on the real setup
- A proposed commit message

---

## Execution order

| # | Item | Severity | Why this position |
|---|------|----------|-------------------|
| 0 | Commit Phase 1.1 + repo housekeeping | — | Protect finished work |
| 1 | R2: root-safe reconciliation | High | Only bug that destroys data |
| 2 | R10: surface FTS errors | Med-high | Tiny; makes later debugging honest |
| 3 | R3: exact page/slide/line locations | High | Most user-visible bug |
| 4 | R8: per-session result files | High | Small, isolated |
| 5 | R1: lexical-first, resumable embedding | High | Indexing reliability |
| 6 | Atomic `--reindex` | High | Rebuild must not lose the index |
| 7 | R5: embedding fingerprints | Med | Prevents mixed/invalid vectors |
| 8 | R9: OCR / extraction settings invalidate | Med | Builds on the fingerprint |
| 9 | R6: bounded indexing memory | Med | Laptop with 16 GB RAM |
| 10 | R7: citation verification in `ask` | Med | Trustworthy RAG |
| 11 | Math / symbol queries | Low | Nice to have |
| 12 | License decision memo | Release blocker | Decision only, no code |

---

## Item 0: Commit Phase 1.1 + housekeeping

- Phase 1.1 (local-only inference, R4) is done but uncommitted (116 tests passing).
- Re-run the full suite to confirm it's green.
- Move `ENGINEERING_REPORT.md` and `PHASE_0_REPORT.md` to `docs/reports/`. Propose adding
  them to `.gitignore` if the repo may become public (they contain machine details).
  Ask the owner.
- Create `docs/PROGRESS.md` with the table above and all items set to `todo`.
- Propose a commit message; commit only after approval.

---

## Item 1: R2 — root-safe reconciliation

**Bug:** `brain/indexer.py` `scan()`/`plan()` treat "not seen during scan" as "deleted".
A missing, unmounted or partially unreadable root deletes rows, both FTS indexes and
vectors for every file under it.

**Required behavior**
1. `scan()` returns per-root status:
   - `ok`: complete walk, no errors
   - `missing`: path doesn't exist
   - `unmounted`: exists, but `st_dev` differs from the value recorded at the last `ok` scan
   - `partial`: walk errors; record the failing subpaths (use `os.walk(onerror=...)`)
2. `plan()`:
   - `ok` → deletions/renames as today
   - `missing`/`unmounted` → zero deletions and zero renames under that root
   - `partial` → no deletions under the failed subpaths
   - Rename detection never pairs files across non-`ok` scopes.
3. **Mass-deletion guard:** for an `ok` root, if a plan deletes >50% of its files AND
   >20 files, abort the deletions with a warning unless `--allow-mass-delete` is given.
   Make the thresholds configurable.
4. Store per-root `st_dev` after each `ok` scan (use the existing meta table if possible;
   otherwise propose DDL and stop).
5. The watcher follows the same rules; root/mountpoint deletion events trigger a rule-based
   rescan, never a cascade delete.
6. UX: `brain index` prints a line per non-`ok` root
   (`⚠ <root>: unmounted — skipped, index preserved (N files)`); `brain status` shows each
   root's status and last ok scan; `brain doctor` warns; a distinct documented exit code
   when any root was skipped. `brain open` on an unavailable root prints a clear message.
7. Files under unavailable roots remain searchable.

**Tests** (`tests/test_reconciliation.py`; assert on rows + both FTS + `chunks_vec`):
`test_missing_root_preserves_index`, `test_unmounted_root_preserves_index` (monkeypatch
the device lookup), `test_permission_error_subtree_preserves_only_that_subtree` (skip if
root), `test_healthy_root_still_deletes_removed_file`,
`test_rename_not_paired_across_unavailable_root`,
`test_mass_delete_guard_blocks_then_allows_with_flag`,
`test_watcher_root_deletion_does_not_wipe_index`, `test_index_exit_code_when_root_skipped`.

**Follow-up proposal (do NOT implement now):** tombstones (`missing_since`, grace period,
`brain prune`). Write it up in the engineering log; the owner decides later.

---

## Item 2: R10 — never hide FTS errors

**Bug:** `brain/search.py:116` swallows `sqlite3.OperationalError` (missing table,
`database is locked`, corrupt FTS) and returns `[]`, which looks like "no results".

**Required behavior**
1. Introduce a specific exception (e.g. `SearchBackendError`) carrying which backend failed
   (unicode61 FTS / trigram FTS / vector) and the cause.
2. Partial failure policy: if one backend fails and others succeed, return the results
   plus a structured warning. If all fail, raise.
3. `database is locked`: retry with a short bounded busy timeout
   (`PRAGMA busy_timeout`, e.g. 2–5 s) before failing.
4. Surface it:
   - CLI: message on stderr + distinct non-zero exit code (document it)
   - TUI: visible error/warning line, app keeps running
   - Walker: `notify-send` with a short message
5. Genuine "no matches" is still a clean, empty, exit-0 result.

**Tests:** `test_missing_fts_table_raises_not_empty`,
`test_locked_db_retries_then_reports`, `test_one_backend_fails_others_still_return_with_warning`,
`test_no_matches_is_clean_empty_result`, `test_cli_exit_code_on_backend_error`.

---

## Item 3: R3 — exact page/slide/line locations

**Bug:** chunks span pages (2,562 of 3,414 real chunks) and line groups; only the first
page/line is stored, so results, citations and `open` point to the wrong place
(`brain/chunker.py`, `search.py`, `cli.py open`, `opener.py`).

**Required behavior**
1. **PDF:** flush the chunk at every page end; never merge pages. Overlap only within a
   page. Optional: prepend the previous page's tail as embedding-only context (not in FTS,
   not affecting location); skip it if it complicates things. Store the **physical page
   index** (choose a base, document it, use it everywhere) and the **printed label**
   (`page.get_label()`, may be empty).
2. **PPTX:** never cross slides; notes and tables belong to their own slide.
3. **Code/MD/TXT/ipynb:** `start_line`/`end_line` are the exact lines of the chunk's own
   text. Notebooks: cell index + line within the cell.
4. **DOCX:** heading/paragraph location; never invent pages.
5. **One formatter:** `p. 142 (PDF 160)` when there's a label, `p. 160` otherwise;
   `slide 7`; `lines 10–40`. Used by the CLI, TUI, Walker and `ask` citations.
6. **Opener:** always open by physical index. Evince `-p` = label, `-i` = index → use
   `-i`. Verify zathura/okular flag semantics via `--help`/man on this machine and
   record them in a code comment. nvim `+LINE`, code `-g file:line`.
7. **`chunker_version`** in DB meta (bump). Files whose version differs are re-chunked
   incrementally, file by file; unchanged chunk text reuses vectors by chunk hash. Never
   call `db.reset()`; the index stays searchable throughout.
8. Schema additions (page label, version): additive nullable columns only, with DDL
   proposed and approved first.

**Tests** (`tests/test_locations.py`; generate fixtures with PyMuPDF/python-pptx, no
binary fixtures >100 KB): `test_pdf_chunks_never_span_pages`,
`test_pdf_hit_on_page_n_opens_page_n` (assert the built argv, don't launch),
`test_pdf_page_label_stored_and_displayed` (roman-numeral front matter),
`test_opener_uses_physical_index_for_evince`, `test_pptx_chunks_never_span_slides`,
`test_code_chunk_line_ranges_exact`, `test_markdown_line_ranges_exact`,
`test_ask_citation_uses_resolved_location`,
`test_chunker_version_bump_reextracts_incrementally` (embedder call count drops thanks to
reuse).

**Extra deliverables:** a rebuild plan for the real index (command, time estimate, backup
step `cp brain.db brain.db.bak`), and a read-only SQL query that counts chunks spanning
more than one page (expected after the rebuild: 0).

---

## Item 4: R8 — per-session results (Walker/CLI race)

**Bug:** CLI and Walker share one global `last_results.json` (`search.py:236`,
`contrib/brain-walker`); concurrent searches can open another session's result.

**Required behavior**
1. `brain search --save-to <path>` writes results to an explicit file;
   `brain open --from <path> N` reads it.
2. Walker script: `mktemp` per invocation, pass `--save-to`/`--from`, clean up with `trap`.
3. Writes are atomic (write a temp file in the same dir → `os.replace`).
4. Plain `brain search` / `brain open N` keep working (per-user default file, atomic
   writes). Results files carry a timestamp + query; `open` refuses entries whose file
   changed since the search (mtime/hash mismatch) with a clear message.
5. Results files live in `$XDG_RUNTIME_DIR/brain/` (fallback: data dir), mode 0600.

**Tests:** `test_concurrent_sessions_do_not_cross` (two save-to files, interleaved),
`test_results_write_is_atomic`, `test_open_from_explicit_file`,
`test_default_last_results_still_works`, `test_open_refuses_stale_entry`.

---

## Item 5: R1 — lexical-first, resumable embedding

**Bug:** `brain/indexer.py` `store()` embeds before the lexical writes; if Ollama is
down, new or edited files don't become keyword-searchable either.

**Required behavior**
1. Phase A (one transaction per file): file row + chunks + both FTS indexes. The file is
   keyword-searchable immediately.
2. Phase B: embed "pending" chunks (anti-join `chunks` ⟕ `chunks_vec`, or an explicit
   state) in bounded batches; each batch commits on its own.
3. If Ollama is down: Phase A completes, Phase B reports "N chunks pending embedding",
   and the exit code/status reflects it. The next run or watcher tick retries pending
   chunks only.
4. Search must handle chunks without vectors (vector leg just doesn't return them; no
   errors).
5. `brain status` shows the pending-embedding count; `brain doctor` mentions it.
6. Interrupting the process (SIGINT/kill) mid-phase-B loses at most one batch and never
   leaves a half-written file.

**Tests:** `test_ollama_down_file_still_keyword_searchable`,
`test_pending_chunks_embedded_on_next_run`,
`test_interrupt_mid_embedding_is_resumable`,
`test_search_ignores_chunks_without_vectors`, `test_status_reports_pending_count`.

---

## Item 6: Atomic `--reindex`

**Bug:** `brain/cli.py:75–82` calls `db.reset()` before rebuilding; a mid-way failure
leaves no searchable index.

**Required behavior**
1. Build the new index in a sibling file (`brain.db.new`) with the same schema.
2. Reuse vectors from the old DB by chunk hash + embedder fingerprint (Item 7; if Item 7
   isn't done yet, match by embedder name + dim and leave a TODO).
3. On success: checkpoint WAL, close all connections, keep the old DB as
   `brain.db.prev`, then `os.replace(brain.db.new, brain.db)`. Handle the `-wal`/`-shm`
   files correctly.
4. On failure or interrupt: delete `brain.db.new`; the old DB is untouched and searchable.
5. A running watcher must not write to the old DB during the swap (lock file or pause
   signal; document the mechanism).
6. Disk-space check before starting (need ≈ current DB size free); abort clearly if not.

**Tests:** `test_reindex_failure_keeps_old_index_searchable`,
`test_reindex_success_swaps_and_keeps_prev`, `test_reindex_reuses_vectors`,
`test_reindex_interrupted_cleans_temp`, `test_reindex_respects_watcher_lock`.

---

## Item 7: R5 — embedding fingerprints

**Bug:** `indexer.check_embedder` identifies the embedder by name only; changing the
model weights or tag, the dimension, the normalization or the chunker can silently mix
incompatible vectors.

**Required behavior**
1. Fingerprint = {provider, model name, model **digest** (from Ollama `/api/show` or
   `/api/tags`), dim, normalization, `chunker_version`, extraction settings version}.
   Store it in meta.
2. On startup/index: compare with the live fingerprint. On mismatch, refuse to write new
   vectors and tell the user exactly what changed and what to run (`brain index --reindex`,
   now atomic). Keyword search keeps working.
3. Never mix vectors from two fingerprints in one `chunks_vec`.
4. `brain status` / `brain doctor` display the fingerprint.
5. If Ollama is unreachable, keep the stored fingerprint and continue lexically (consistent
   with Item 5).

**Tests:** `test_digest_change_blocks_vector_writes`,
`test_dim_change_detected`, `test_chunker_version_change_detected`,
`test_unreachable_ollama_keeps_lexical_working`,
`test_status_shows_fingerprint`.

---

## Item 8: R9 — OCR/extraction settings invalidate the extraction

**Bug:** toggling OCR (or changing its languages) doesn't re-extract the affected files.

**Required behavior**
1. Per-file `extraction_fingerprint` = {extractor name+version, OCR enabled, OCR langs,
   tesseract version if used}.
2. A changed fingerprint → that file is re-extracted incrementally (vector reuse by chunk
   hash still applies).
3. Only files the setting affects (PDFs/images where OCR applies) are re-extracted.

**Tests:** `test_ocr_toggle_reextracts_only_affected_files`,
`test_ocr_lang_change_reextracts`, `test_unrelated_files_untouched`.

---

## Item 9: R6 — bounded indexing memory

**Bug:** bulk indexing holds unbounded data in memory (all chunks/texts of big files or
of the whole batch).

**Required behavior**
1. Extraction streams per page/slide/cell; the chunker consumes a generator.
2. Embedding batches are capped by both chunk count and total characters (configurable).
3. Commit per batch; drop references between files.
4. Add `--max-memory-mb` (soft) or document the limits; log peak RSS at the end of
   `brain index` (`resource.getrusage`).
5. Measure on a synthetic large corpus (e.g. a 1,000-page generated PDF + 2,000 small
   files) and report peak RSS before vs after.

**Tests:** `test_extractor_is_streaming` (generator, page-at-a-time),
`test_embed_batches_respect_limits`, `test_large_pdf_peak_memory_under_threshold`
(generous threshold, marked `slow`).

---

## Item 10: R7 — citation verification in `ask`

**Bug:** citations from the LLM aren't verified; it can cite files/pages that weren't
retrieved or that don't contain the claim.

**Required behavior**
1. Give each retrieved chunk a short ID in the prompt (`[S1]`, `[S2]`, …); instruct the
   model to cite only these IDs.
2. After generation, parse citations: drop/flag any ID that wasn't provided; map valid IDs
   to the resolved location formatter from Item 3.
3. If the answer has zero valid citations → show it as unsupported, or abstain with
   "not found in your notes" (make this configurable; default: abstain).
4. Streaming: stream the text, then append the verified source list at the end; mark any
   invalid citation inline (e.g. `[?]`).
5. The answer language follows the question (EN/AZ); keep that behavior.

**Tests (fake LLM):** `test_invalid_citation_id_flagged`,
`test_valid_ids_map_to_correct_locations`, `test_no_valid_citation_abstains`,
`test_streaming_appends_verified_sources`.

---

## Item 11: Math / symbol queries (low priority)

**Problem:** `x + y = z` produces zero lexical tokens (operators and 1-letter variables are
dropped; trigram needs ≥3 chars).

**Required behavior (minimal)**
1. If a query yields zero lexical tokens, fall back to a normalized substring match
   (whitespace-collapsed) over chunk text, with a bounded scan or an indexed normalized
   column; propose the approach first.
2. Never crash or silently return nothing for symbol-only queries; vector search still runs.

**Tests:** `test_symbol_only_query_returns_matches`,
`test_symbol_query_does_not_error`.

---

## Item 12: License decision (memo only, no code)

PyMuPDF is AGPLv3. Write `docs/license-decision.md` (≤1 page) with these options:
(a) license brain as AGPL-3.0; (b) replace the PDF backend (pypdfium2 = Apache/BSD,
pdfplumber/pdfminer.six = MIT) and choose MIT/Apache. For each option: impact on
features (page labels, TOC, OCR path), migration effort, and risks. Recommend one.
**Do not change code or dependencies**; the owner decides.

---

## Final wrap-up (after all items)
- Full suite green; report the total test count and runtime.
- Update `README.md` (new flags: `--allow-mass-delete`, `--save-to/--from`, exit codes,
  pending embeddings, fingerprint, rebuild instructions).
- Update `docs/architecture.md` invariants (deletion rule, lexical-first, one location
  per chunk, fingerprint).
- Measure and report RAM: idle, during `brain index`, during `brain ask`.
- `docs/PROGRESS.md`: everything marked done with commit hashes; leftover ideas
  (tombstones/prune, Phase 3 bilingual eval) listed as next.
