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

## 6. Automated Test Suite (14 / 14 Passing — Full Dual-Backend & Lightweight Meko-Only)

Command (full Meko + live YugabyteDB YSQL):
```sh
YUGABYTE_YSQLSH=/path/to/yugabyte-2026.1.3.2/bin/ysqlsh YUGABYTE_HOST=127.0.0.1 YUGABYTE_PORT=15439 YUGABYTE_TEST_SCHEMA=exception_replay_test \
  PYTHONPATH=src python3 -m unittest tests/test_exception_replay.py -v
```

- **Policy, Governed Learning & Offline Ablation unit regressions (9)**: unpromoted/unattributed approval hold, effective `v2` revocation retiring `v1` without fallback, pre-effective future `v2` not hiding live `v1`, contradictory duplicate revision hold, `v2` lot narrowing, near-match SKU/supplier rejection, missing/ambiguous/draft/expired/conflicting checks, governed learning fail-closed guardrails (**including separate subtests for ambiguous part numbers `"4402 or 4403"` / `"Possibly part 4403"` and conflicting structured `supplier_id`/`sku` evidence in both semantic and exact-lookup modes**), and the reproducible offline deterministic-guards ablation (`49/50`, `25/26`, `0/30` on curated negatives, sole miss `EVAL-020`).
- **Live Meko integration test (1)**: 13/3/5 gate, Meko server restart, post-restart `v2` enforcement, newly effective `v3` expansion restoring `DEC-RET-0002` (0% fee under `v3`) while preserving `v1` artifact, expired `EXC-TP-220` labeled `EXPIRED` in report, hardened Operator UI (HTTP 415/403/400 + zero `onclick=`), live messy-intake hold → operator approval/promotion (`MAP-NB-4402-WH01`) → fresh session held-out paraphrase resolution with audit trace & verified SHA-256 learning artifact → near-match hold, and fail-closed fault check.
- **Live YugabyteDB YSQL integration tests (4)**:
  1. Parameterized schema creation, snapshot sync, SQL affected-decision query, durable `mark_reconciled` transition.
  2. Two-batch `DISTINCT ON (decision_id)` live queue deduplication (preserving both historical replay batches while clearing resolved `DEC-RET-0002` and keeping today's follow-up queue at 3).
  3. **Selective-vs-full replay equivalence (`v2` narrowing & `v3` expansion)** via CLI/API `replay_with_ysql_checkpoint`: parameterized selective YSQL skipped unrelated ValveCraft/BeltLine/ThermaPro decisions while selecting `DEC-RET-0013` (previously `STANDARD_POLICY_RETURN`, `applied_exception_id=NULL`) and unresolved raw holds (`DEC-RET-RAW-14`), achieving **100% exact outcome equivalence** against full replay on `v2` narrowing (`["DEC-RET-0002", "DEC-RET-0003"]`) and `v3` expansion (`["DEC-RET-0003", "DEC-RET-0013"]` with `DEC-RET-0013` newly promoted to `APPROVE_EXCEPTION_RETURN` under `v3`), plus verified `full_fallback` when scope is broad or YSQL index is incomplete.
  4. **Crash/resume across the vulnerable Meko-write / SQL-ack boundary, wrong-workspace resume rejection, completion enforcement & live operator reconciliation**: injected a controlled crash after Meko write and before SQL ack on `DEC-RET-0002` of job `ybjob-crash-proof`, verified YSQL checkpoint `RUNNING` (`DEC-RET-0001=COMPLETED`, `0002=PENDING`, `0003=PENDING`), **verified resuming from a different datapack raises `ValueError` without mutating job state and `mark_replay_job_completed` raises `YugabyteIndexError` while items remain unacknowledged**, recorded a newer post-crash `v3` revision before resuming, and verified resume finished `COMPLETED` with `already_completed_count=1`, `reused_existing_meko_count=1`, `replayed_now_count=1`, frozen `v2` snapshot preserved (`impacted=["DEC-RET-0002", "DEC-RET-0003"]`), **zero duplicate Meko conversations**, **zero skipped decisions**, plus live `reconcile_decision_with_evidence` writing verifiable Meko `ops_reconciliation` artifacts and returning `idempotent_retry=True` on retry (both Python and `POST /api/reconcile` HTTP with 403 cross-origin check).

## 7. Reproducible 50-Case Synthetic Evaluation & Offline Ablation (`eval-abc`)

Commands:
```sh
PYTHONPATH=src python3 -m exception_replay.cli eval-abc > docs/eval-abc-results.json
PYTHONPATH=src python3 -m exception_replay.cli eval-abc --offline-only
```

Split: 6 separate seed holds created 8 governed mapping revisions (4 active approved/promoted including 1 conflicting warehouse pair, 1 expired, 1 revoked via `v2`, 1 unapproved draft). 50 held-out synthetic cases across 8 categories (zero held-out tuning). Saved artifact: [eval-abc-results.json](eval-abc-results.json).

| Arm | Exact Outcome Match | Correct Assisted Resolutions | Unnecessary Holds | False Approvals *(curated negatives)* | Total Manual Holds | Est. Reviewer Minutes *(assumption: 3.5 min/hold)* |
|---|---:|---:|---:|---:|---:|---:|
| **A** (Normalized exact lookup, same approved facts) | `26/50` | `2/26` | `24/26` | `0/30` | `48/50` | `168.0` |
| **B** (Current workflow, learned mappings disabled) | `24/50` | `0/26` | `26/26` | `0/30` | `50/50` | `175.0` |
| **C** (Full Meko workflow, governed learning enabled) | `49/50` | `25/26` | `1/26` | `0/30` | `25/50` | `87.5` |
| **Offline check** (Approved mappings offered directly to the same deterministic guards, Meko retrieval gate bypassed) | `49/50` | `25/26` | `1/26` | `0/30` | `25/50` | `87.5` |

Honest framing:
- Meko's contribution is **governed knowledge reuse across sessions** (durable shared memory, verified operator `memory_promote` gating, immutable SHA-256 artifacts, and cross-agent provenance)—not claiming Meko's retrieval gate outperformed the deterministic guards.
- `0/30` false approvals is an observed result on the **30 curated synthetic negative cases**; `3.5 min/hold` is an explicit **synthetic assumption**.
- Sole miss in both Arm C and the offline check: `EVAL-020` (`"ValveCraft 8810 brass check valve surplus stock return"`) triggered the cross-supplier `"surplus"` entity guard and held for review instead of resolving to `STANDARD_POLICY_RETURN` (retained intentionally with zero held-out tuning).

## 8. Real Headless Chrome Browser Verification (Reload + Learning + Reconciliation)

Verified live against an isolated datapack, fresh YSQL schema, and ephemeral UI port in headless Google Chrome (CDP):
- Initial load displayed `13 shown` and `● YugabyteDB YSQL :15439 · 13 indexed · 3 follow-up`.
- Selecting `DEC-RET-0002` and clicking **Mark Reconciled** updated the inspector to `Reconciled by Ops`, decremented the YSQL badge to `2 follow-up`, persisted across a full `Page.reload(ignoreCache=True)` with Meko trace `4. Operator Reconciliation`, and returned `idempotent_retry: true` on retry (`meko_reconciliation_sha256` preserved).
- Submitting **Preset: Messy Raw Note** produced `Held for Human Review` (`DEC-RET-RAW-HOLD*`); approving and promoting `MAP-NB-4402-WH01` via **Approve & Publish Learning to Meko** displayed `Active Promoted Learning` (`In Meko Collective Memory`); after a full `Page.reload(ignoreCache=True)`, submitting **Preset: Held-Out Paraphrase** (`DEC-RET-RAW-PARA*`) resolved to `Exception Waiver Approved · 0% Fee`, citing `Used MAP-NB-4402-WH01 v1` with `✓ 4 Meko SHA-256 Artifacts Verified`.
