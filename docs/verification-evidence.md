# Verification Evidence (Real Local Meko 1.20261210.0 + Official Local YugabyteDB 2026.1.3.2 YSQL)

All evidence below was captured from live execution on macOS (Apple Silicon `darwin/arm64`, Python 3.14.7) with zero cloud accounts, zero global hooks, zero third-party LLM keys, and zero logged tokens.

## 1. Real Local Services Verified

- **Official Local Meko OSS**: `meko-v1.20261210.0` (`meko-1.20261210.0-darwin-arm64.tar.gz`, SHA-256 verified against `SHA256SUMS`), isolated `--data-dir` (`.meko-data/`), loopback `http://127.0.0.1:7791/mcp`.
  - Storage engine: SQLite 3.53.4 + `sqlite-vec` v0.1.9 (Schema 16).
  - Local context engine: `Xenova/all-MiniLM-L6-v2` (384 dims) + `Xenova/ms-marco-MiniLM-L-6-v2` reranker (`transformers.js`, `usage_stats.sends: false`).
  - Live `tools/list` output (40 MCP tools): [meko-local-mcp-tools.json](meko-local-mcp-tools.json).
- **Official Local YugabyteDB YSQL** (optional operational index, configurable via env vars):
  - Native macOS ARM `yugabyte-2026.1.3.2` (checksum-verified, loopback-only, callhome off).
  - Live `SELECT version();`: `PostgreSQL 15.12-YB-2026.1.3.2-b0 on aarch64-apple-darwin24.6.0`.

## 2. Independent Agent Execution vs. Deterministic Application Logic

- **Independent Meko Agent Sessions** (verified distinct `agent_id`s & `conversation_id`s persisted in Meko):
  1. `supplier-policy-steward` — uploads Base Policy KB, writes immutable revisions + promoted memories.
  2. `returns-intake-agent` — captures synthetic replacement-part intakes as immutable Meko artifacts.
  3. `returns-evaluator-agent` — independently opens a fresh MCP session, runs live `context_search`/`memory_search`/`artifact_get`, verifies `promoted_memories`, and records decision artifacts.
  4. `audit-replay-agent` — reads `conversation_list`, pulls owner-scoped `conversation_get` traces across all agents, verifies SHA-256 artifacts, replays against current effective policy, and persists the Audit Report.
- **Deterministic Application Logic** (`src/exception_replay/policy.py`, `src/exception_replay/models.py`):
  - Strictly enforces exact `supplier_id`, exact `sku`, exact `lot_code` membership, verified promotion + approver metadata, effective-date precedence, effective revocations without fallback, contradictory-duplicate holds, and SHA-256 verification.
  - **No external LLM API is called** in the default no-key local demo.

## 3. Full End-to-End 13-Decision Demo + Meko Restart + YugabyteDB YSQL Proof

Command:
```sh
YUGABYTE_YSQLSH=/path/to/yugabyte-2026.1.3.2/bin/ysqlsh YUGABYTE_HOST=127.0.0.1 YUGABYTE_PORT=15439 YUGABYTE_SCHEMA=exception_replay_demo \
  PYTHONPATH=src python3 -m exception_replay.cli run-demo --reset --require-yugabyte --json-summary
```

Observed live results:
- **Meko datapack**: `exception-replay-ops` (`cc8665e2-dc01-49ac-89e8-a615d2c160f8`), Base Policy KB `state=completed`.
- **Meko server restart**: `old_pid=74911` → `new_pid=75819`, `224,740` bytes persisted on disk.
- **Post-restart fresh run (`DEC-RET-0013`, `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-2026-Q4-B`)**:
  - `outcome=STANDARD_POLICY_RETURN`, `reason_code=lot_excluded_by_active_revision`, `artifact_sha256=7b9bcb627ace28af1adb9ccc6147f419315703113b553262dd473643513ed13b`.
- **Replay summary (`batch_id=replay-c13d7455`)**:
  - `total_replayed=13`, `impacted_count=3` (`['DEC-RET-0002', 'DEC-RET-0003', 'DEC-RET-0009']`), `stale_evidence_count=5`.
- **Generated Audit Report in Meko**: `AUDIT-20261211-194209` (`sha256=a44bbfa9da48abcc9cf32ee7b20f34bcf70bd7baa9ceed2d61d47b625c9912b5`).
- **YugabyteDB YSQL operational index (`schema=exception_replay_demo`)**:
  - `revisions_indexed=6`, `decisions_indexed=13`, `replays_indexed=13`, `ops_followup_open=3`.
  - Standalone `yb-affected --exception-id EXC-NB-402 --below-revision 2` returned `['DEC-RET-0001', 'DEC-RET-0002', 'DEC-RET-0003']` with exact `meko_artifact_sha256` and `meko_conversation_id` pointers.

## 4. Live Meko Hybrid Reranker Scores vs. Deterministic Typed Rejections

- **`DEC-RET-0002` (Impacted v1 → v2)**: `EXC-NB-402 v1` (`rerank_score=0.9999`, `superseded_revision`), `EXC-NB-402 v2` (`rerank_score=0.9998`, `lot_out_of_scope`); flipped `APPROVE_EXCEPTION_RETURN` (0% fee) → `STANDARD_POLICY_RETURN` (15% fee).
- **`DEC-RET-0004` (Near-Match SKU `BRG-4402-OPEN`)**: `EXC-NB-402 v2` (`rerank_score=0.9998`) → rejected as `sku_near_match_mismatch`.
- **`DEC-RET-0005` (Similar Unrelated Supplier `SUP-NORTHBAY-IND`)**: `EXC-NB-402 v2` (`rerank_score=0.9996`) → rejected as `supplier_similar_unrelated`.

## 5. Fail-Closed Dependency Failure Proof

Command:
```sh
PYTHONPATH=src python3 -m exception_replay.cli test-fault --decision-id DEC-RET-FAULT-01 --closed-port 17799
```
Result: `run_state="DEPENDENCY_FAILED"`, `outcome="HOLD_FOR_REVIEW"`, `applied_exception=null`.

## 6. Automated Test Suite (10 / 10 Passing)

Command:
```sh
YUGABYTE_YSQLSH=/path/to/yugabyte-2026.1.3.2/bin/ysqlsh YUGABYTE_HOST=127.0.0.1 YUGABYTE_PORT=15439 YUGABYTE_TEST_SCHEMA=exception_replay_test \
  python3 -m unittest tests/test_exception_replay.py -v
```

Result: **Ran 10 tests in 10.387s — OK**:
- Policy regression tests: unpromoted/unattributed approval hold, effective `v2` revocation retiring `v1` without fallback, pre-effective future `v2` not hiding live `v1`, contradictory duplicate revision hold, `v2` lot narrowing, near-match SKU/supplier rejection, missing/ambiguous/draft/expired/conflicting checks.
- Live Meko integration test: 13/3/5 gate, Meko server restart, post-restart `v2` enforcement, newly effective `v3` expansion restoring `DEC-RET-0002` (0% fee under `v3`) while preserving `v1` artifact, hardened Operator UI (HTTP 415/403/400 + zero `onclick=`), and fail-closed fault check.
- Live YugabyteDB YSQL integration tests (2): schema creation, snapshot sync, SQL affected-decision query, durable `mark_reconciled` transition, and two-batch `DISTINCT ON (decision_id)` live queue deduplication (preserving both historical replay batches while clearing resolved `DEC-RET-0002` and keeping today's follow-up queue at 3).
