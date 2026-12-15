# Fix plan progress

Source: [FIX_PLAN.md](FIX_PLAN.md). Statuses: todo / in progress / awaiting approval / done.
A new session resumes at the first item that is not `done`.

| # | Item | Severity | Status | Commit |
|---|------|----------|--------|--------|
| 0 | Commit Phase 1.1 + repo housekeeping | — | awaiting approval | |
| 1 | R2: root-safe reconciliation | High | todo | |
| 2 | R10: surface FTS errors | Med-high | todo | |
| 3 | R3: exact page/slide/line locations | High | todo | |
| 4 | R8: per-session result files | High | todo | |
| 5 | R1: lexical-first, resumable embedding | High | todo | |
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

## Log

- 2026-12-15 — Item 0: suite green (116 passed). Reports moved to `docs/reports/`, doc links updated. Awaiting commit approval.
