# Engineering log

## 2026-12-14 — Workflow setup

- Adopted native project profiles for Engineer, Reviewer, and QA. The primary session owns architecture, scope, acceptance, and escalation.
- Recorded locked architecture and the approval-gated Phase 0–5 roadmap. Existing application behavior remains the baseline for stabilization.
- Reused the existing local [engineering assessment](reports/ENGINEERING_REPORT.md) and [Phase 0 report](reports/PHASE_0_REPORT.md) as historical evidence where available. The historical baseline reported 42 passing tests and reproduced locality, source-location, reconciliation, Walker, indexing, and error-reporting failures. Setup did not rerun those experiments. The reports were already untracked in this checkout.
- Codex CLI 0.177.4 listed both preferred models and supported the configured efforts. All three TOML profiles parsed. Read-only CLI runs of the custom Reviewer and QA confirmed the owner approval gates and all six roadmap phases. The Engineer profile was checked statically during setup.
- The independent Reviewer prompted an explicit fresh-context rule for initial review. QA verified the Phase 0 isolation requirements and all nine local documentation links in this checkout.

## 2026-12-14 — Phase 1.1 scope

- The owner accepted Phase 0 and authorized R4 privacy enforcement only. Retain BGE-M3, Ollama with Vulkan, and the existing SQLite, FTS5, and sqlite-vec stack.
- The Engineer owns configuration, Ollama model clients, the CLI, TUI, watcher, doctor, search fallback, any indexing call-site validation, and the local-inference regression tests. The Architect owns the README, developer guidance, architecture, roadmap, and engineering log. QA and Reviewer leave implementation files untouched.
- Accept against intercepted transport evidence of zero off-host attempts, successful verified-local inference, rejection before payload transmission, keyword fallback, and a passing full suite. QA uses synthetic content and temporary databases. The Reviewer starts from the scope and diff with fresh context.
- The direct, operator-managed Ollama loopback listener is trusted. Validate its active cloud policy and the exact installed model before each inference request. Reject suspicious configuration before any requests and keep configuration error messages free of raw values.
- A metadata-only request to the active daemon returned `cloud.disabled=false` and `source=none`. The service needs separately approved cloud disablement before Brain can send inference inputs. Production configuration, database, and service settings are outside this task.

## 2026-12-14 — Phase 1.1 verification

- QA reproduced R4 on the archived baseline with intercepted requests to the OpenAI and Anthropic providers, an off-host Ollama URL, and an environment proxy. The baseline passed all 42 existing tests.
- The independent reviewer found keyword fallback failures for incompatible vector dimensions and a malformed `keep_alive`, incomplete chat streams reported as successful, and a config creation notice on plain-search stdout. The Architect assigned these four cases to the Engineer for the first repair iteration.
- After repair, the Architect's isolated repository run passed 116 tests, including 74 Phase 1.1 regressions. QA passed 97 additional checks with 985 intercepted requests, including 119 synthetic inference payloads, and observed zero off-host or proxy attempts. The Reviewer independently verified the repaired failure paths and found no remaining R4 blockers.
- R4 met the isolated acceptance criteria. Live inference was deferred until the owner approved disabling cloud features on the installed daemon. The explicit `--reindex` workflow still resets after preflight and can leave a partial rebuild if inference fails later. Atomic rebuilding and immutable model fingerprints are outside this scope.

## Phase 1.1 live verification

- Owner approved a dedicated cloud-disable drop-in for the running Ollama user unit and a restart while idle. Scope is that drop-in, synthetic checks using the installed models and an isolated `brain doctor` invocation, and the roadmap and engineering log. Acceptance requires a changed service PID, live `cloud.disabled=true`, successful Brain embedding and chat, and a passing doctor. The production index and model inventory are out of scope.
- Matched the IPv4 loopback listener to the active `ollama.service` user unit. Confirmed zero resident models and zero established connections immediately before restart. Added `99-brain-local-only.conf` with `OLLAMA_NO_CLOUD=1` and verified the base unit and other effective environment settings were preserved. The new process reported `cloud.disabled=true` and `source=env`.
- `brain doctor` passed with temporary paths. Brain's live clients returned two finite, nonzero 1,024-dimensional BGE-M3 vectors from synthetic English and Azerbaijani sentences and a completed Qwen3.5 4B stream with the expected arithmetic result. The smoke test created no database and used installed models. Phase 1.1 is complete. Phase 1.2 remains at the owner approval gate.

## 2026-12-15 — Fix plan Item 1 (R2): root-safe reconciliation

- **Change.** `indexer.root_state()` is the single source of truth for root availability (index, watcher, `status`, `doctor`, `open`). `scan()` skips `missing`/`unmounted` roots and records walk errors (`os.walk(onerror=…)`, per-file `stat` errors) as failed subtrees (`partial`). `plan()` never deletes or rename-pairs a file under a failed subtree or unavailable root. A per-root mass-deletion guard withholds deletions above `mass_delete_ratio` (0.5) **and** `mass_delete_min` (20) unless `--allow-mass-delete`. The watcher's path mode uses the same rules; an event on a root itself triggers a rule-based full rescan.
- **Storage.** No DDL. Per-root state lives in the existing `meta` table as `root:<path>` → JSON `{dev, last_ok, status}`; `dev`/`last_ok` are written only after an `ok` full scan.
- **Deviation from the plan (owner approved).** `unmounted` = `st_dev` differs from the last ok scan **and** none of a sample of ≤20 indexed files under the root exists with the same size+mtime. A bare `st_dev` check would mark a healthy root permanently `unmounted` whenever device numbers change — this machine's home is btrfs, where subvolume device numbers are assigned at mount time, and USB disks renumber.
- **Exit codes.** 3 = a folder was unavailable and skipped (also `brain open` on such a folder); 4 = deletions withheld by the guard. Documented in the README.
- **Invariants.** "Not seen during a scan" means deleted only if the file's root was available and its subtree was read without errors. Files under unavailable roots stay in `files`, both FTS tables and `chunks_vec`, and remain searchable.
- **Verification.** 12 new regressions in `tests/test_reconciliation.py` (10 failed on the previous code; the healthy-root test failed only on the new `Stats.roots` field; one more caught a path-mode bug in this change before review). Full suite 116 → 128 passing.
- **Known limits / new findings.** (1) Removing a folder from the config still deletes its index on the next scan, unguarded (pre-existing, intentional). (2) If a watched root is deleted and later recreated, watchdog's observer for it is gone until `brain watch` restarts, so new events under it are missed until then (startup reconcile catches up). Not fixed here.
- **Follow-up proposal (not implemented): tombstones.** Instead of deleting a vanished file immediately, set a nullable `files.missing_since` and hide it from search; delete only after a grace period (e.g. 7 days) or via `brain prune`. This would make even an `ok`-root mistake (e.g. a sync client briefly emptying a folder) reversible without the mass-delete guard. Needs additive DDL (`ALTER TABLE files ADD COLUMN missing_since REAL`) and search filtering; owner decides.
