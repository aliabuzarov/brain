# Fix plan progress

Source: [FIX_PLAN.md](FIX_PLAN.md). Statuses: todo / in progress / awaiting approval / done.
A new session resumes at the first item that is not `done`.

| # | Item | Severity | Status | Commit |
|---|------|----------|--------|--------|
| 0 | Commit Phase 1.1 + repo housekeeping | — | done | 5ebd37a |
| 1 | R2: root-safe reconciliation | High | done | bc4b12f |
| 2 | R10: surface FTS errors | Med-high | done | 05da131 |
| 3 | R3: exact page/slide/line locations | High | done | 31da922 |
| 4 | R8: per-session result files | High | done | 0c434f9 |
| 5 | R1: lexical-first, resumable embedding | High | awaiting approval | |
| 6 | Atomic `--reindex` | High | todo | |
| 7 | R5: embedding fingerprints | Med | todo | |
| 8 | R9: OCR / extraction settings invalidate | Med | todo | |
| 9 | R6: bounded indexing memory | Med | todo | |
| 10 | R7: citation verification in `ask` | Med | todo | |
| 11 | Math / symbol queries | Low | todo | |
| 12 | License decision memo | Release blocker | todo | |

## Open questions

- Item 0: resolved — `docs/reports/` is gitignored (local only).
- Item 0: resolved — AGENTS.md and `.codex/` are committed.

- Item 1: resolved — owner approved the `unmounted` heuristic (st_dev change **and** no indexed files present).
- Item 1: tombstones/`brain prune` follow-up — owner decides later.

- Item 3: DDL approved (files.chunker_version, chunks.label/sub_start/sub_end); notebooks chunk per cell (owner).
- Item 3: real-index rebuild is run by the owner (plan in the Item 3 hand-off / engineering log).

## Log

- 2026-12-15 — Item 0: suite green (116 passed). Reports moved to `docs/reports/`, doc links updated. Committed as 5ebd37a; `docs/reports/` gitignored. Next: Item 1 (R2).
- 2026-12-15 — Item 1: implemented + 12 regressions; suite 116 → 128 passed. Awaiting commit approval.
- 2026-12-15 — Item 1: committed as bc4b12f. Next: Item 2 (R10).
- 2026-12-15 — Item 2: implemented + 8 regressions; suite 128 → 136 passed. Awaiting commit approval.
- 2026-12-15 — Item 2: committed as 05da131. Next: Item 3 (R3).
- 2026-12-15 — Item 3: implemented + 12 regressions; suite 136 → 148 passed. Awaiting commit approval.
- 2026-12-15 — Item 3: committed as 31da922. Owner to run the real-index rebuild. Next: Item 4 (R8).
- 2026-12-15 — Item 4: implemented + 6 regressions; suite 148 → 154 passed. Awaiting commit approval.
- 2026-12-15 — Item 4: committed as 0c434f9. Next: Item 5 (R1).
- 2026-12-15 — Item 5: implemented + 5 regressions (1 Phase 1.1 test updated by design); suite 154 → 159 passed. Awaiting commit approval.
