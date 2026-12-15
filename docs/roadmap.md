# Roadmap

Owner approval is required to start work in a new phase. Workflow setup precedes the Phase 0 work proposed here.

| Phase | Priority | Exit evidence |
| --- | --- | --- |
| 0 | Runtime validation and baseline measurements | Reproducible runtime inventory, isolated test results, failure reproductions, and bounded baseline measurements reviewed by the Lead Architect. |
| 1 | Correctness and privacy | Locality enforced across inference entry points, accurate source navigation, safe filesystem reconciliation, and invocation-specific Walker selection verified with regressions. |
| 2 | Indexing reliability | Independent lexical indexing, resumable semantic enrichment, compatible embedding fingerprints, bounded memory, and explicit error reporting verified under interruption and failure. |
| 3 | Bilingual retrieval evaluation | A labeled English and Azerbaijani query set with lexical, semantic, and hybrid quality results and documented failure cases. |
| 4 | Search latency, battery efficiency and desktop UX | Measured latency and resource use under defined conditions, plus verified CLI, TUI, and optional desktop flows. |
| 5 | Validated local RAG and public release | Grounding, citations, abstention, and local operation validated. Release checks cover licensing, documentation and installation on supported environments. |

Phase 0 was accepted after independent review. Its baseline and reproduced failures are recorded in the [Phase 0 report](reports/PHASE_0_REPORT.md).

## Phase 1.1 local-only inference

The owner approved R4 only. Verify zero off-host inference attempts in intercepted tests, successful verified-local embedding and generation, rejection before payload transmission, and existing keyword retrieval when inference fails. Cover the CLI, TUI, watcher, and doctor. Keep production indexes and configuration untouched. Phase 1.2 requires explicit owner approval.

**Complete.** R4 passed isolated acceptance and independent review. After the approved Ollama restart, Brain verified cloud disablement, both installed models passed live synthetic inference, and `brain doctor` passed. See the [engineering log](engineering-log.md#phase-11-live-verification).

## Phase 2 priority

**High — Make `brain index --reindex` atomic.** The current command resets the index after preflight. If inference fails or the process is interrupted after the reset, the previous searchable index can be lost or left partially rebuilt. Keep the previous index searchable until a replacement is ready. Verify policy changes, embedding failures, and interruption during rebuild using temporary databases.

## Phase 0 work plan

1. Compare the existing [Phase 0 report](reports/PHASE_0_REPORT.md), if present in the checkout, with the current revision. Inventory Python, uv, SQLite, FTS5, sqlite-vec and the installed loopback Ollama/model runtime using read-only checks. Record unavailable components and how the active CPU or GPU backend was verified.
2. Run existing tests with the installed environment and temporary configuration, cache and data paths. Reproduce locality, source-location, incomplete-scan and Walker issues with synthetic fixtures, mocked transports and a mocked launcher. Recheck lexical indexing during embedding failure and explicit database errors for Phase 2 triage.
3. Use a small fixed bilingual synthetic corpus to time lexical, vector and hybrid search, embedding startup and warm calls where available, and incremental indexing. Record corpus size, repetitions, sample count, warm/cold conditions, backend, latency, throughput and peak RSS. List unavailable measurements and estimates separately. Live synthetic inference requires a verified local runtime.
4. Have QA publish reproducible results and Reviewer independently challenge the isolation, methods and conclusions. The Lead Architect records confirmed findings, baseline limitations and proposed Phase 1 tasks, then stops at the owner approval gate.
