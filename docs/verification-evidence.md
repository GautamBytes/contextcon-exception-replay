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
  1. The `supplier-policy-steward` uploads the base policy to the knowledge base, writes immutable revisions, and promotes approved memories.
  2. The `returns-intake-agent` captures synthetic replacement-part returns as immutable Meko artifacts.
  3. The `returns-evaluator-agent` opens a fresh MCP session and calls `context_search`, `memory_search`, and `artifact_get`. It verifies `promoted_memories` and records the decision artifacts.
  4. The `audit-replay-agent` calls `conversation_list` and the owner-scoped `conversation_get` to collect traces. It verifies artifact hashes, replays decisions under current policy, and saves the audit report.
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

## 6. Automated test results for Meko and YugabyteDB

All 17 tests passed with both services running. In Meko-only mode, 12 passed and 5 YugabyteDB tests were skipped.

Run the full suite with both services running.
```sh
YUGABYTE_YSQLSH=/path/to/yugabyte-2026.1.3.2/bin/ysqlsh YUGABYTE_HOST=127.0.0.1 YUGABYTE_PORT=15439 YUGABYTE_TEST_SCHEMA=exception_replay_test \
  PYTHONPATH=src python3 -m unittest tests/test_exception_replay.py -v
```

- **Policy, Governed Learning, Affirmative Bulletin Evidence & Offline Ablation unit regressions (10)**: unpromoted/unattributed approval hold, effective `v2` revocation retiring `v1` without fallback, pre-effective future `v2` not hiding live `v1`, contradictory duplicate revision hold, `v2` lot narrowing, near-match SKU/supplier rejection, missing/ambiguous/draft/expired/conflicting checks, governed learning fail-closed guardrails (including separate subtests for ambiguous part numbers `"4402 or 4403"` / `"Possibly part 4403"` and conflicting structured `supplier_id`/`sku` evidence in both semantic and exact-lookup modes), **bulletin evidence guardrails (fake reference, unrelated clause, prohibited or unclear mapping wording even when supplier & SKU appear, affirmative clause with separate exclusion of a different SKU still passing, mismatched SHA-256 hash, future-effective v2 not invalidating active v1 early, contradictory duplicate v1/v2 versions)**, and the reproducible synthetic baseline offline deterministic-guards ablation (`49/50`, `25/26`, `0/30` on curated negatives, sole miss `EVAL-020`).
- **Live Meko integration tests (2)**:
  1. 13/3/5 gate, Meko server restart, post-restart `v2` enforcement, newly effective `v3` expansion restoring `DEC-RET-0002` (0% fee under `v3`) while preserving `v1` artifact, expired `EXC-TP-220` labeled `EXPIRED` in report, hardened Operator UI (HTTP 415/403/400 + zero `onclick=`), live messy-intake hold → operator approval/promotion → fresh session held-out paraphrase resolution → near-match hold, and fail-closed fault check.
  2. **Bulletin-backed learning, affirmative clause gating, supersession, restart & replay**: messy return held → fake ref rejected (`missing_verified_bulletin_evidence`) → unrelated same-supplier notice rejected (`unrelated_bulletin_clause`) → **prohibitive bulletin (`SUP-XREF-PROHIB-01`, `"prohibits mapping ... to BRG-4402-SEAL"`) blocked from promotion (`prohibited_or_unclear_bulletin_clause`)** → bulletin `SUP-XREF-NB-4402 v1` indexed in Meko KB (`state=completed`, real `document_id`, SHA-256 artifact) & exact clause previewed → scoped learning promoted → fresh session resolves held-out paraphrase using both learning & v1 bulletin → bulletin `v2` supersedes `v1` → new return & replay at `v2` time go back to `HOLD_FOR_REVIEW` (`backing_bulletin_superseded`) → **full Meko server restart** → reopening earlier decision verifies original `v1` clause & SHA-256 (`all_sha256_verified=True`, `clause_in_artifact=True`) + HTTP `/api/learnings` rejects fake ref (400).
- **Live YugabyteDB YSQL integration tests (5)**:
  1. Parameterized schema creation, snapshot sync, SQL affected-decision query, durable `mark_reconciled` transition.
  2. Two-batch `DISTINCT ON (decision_id)` live queue deduplication.
  3. Selective-vs-full replay equivalence (`v2` narrowing & `v3` expansion catching `DEC-RET-0013` and unresolved raw holds, plus `full_fallback`).
  4. Crash/resume across the vulnerable Meko-write / SQL-ack boundary, wrong-workspace resume rejection, premature completion enforcement & live idempotent operator reconciliation.
  5. **Frozen bulletin evidence snapshot across YSQL crash/resume**: interrupted job freezes `frozen_bulletin_shas` (`[v1_sha]`), resumes against frozen `v1` even after post-crash `v2` activates, while a brand-new replay sees live `v2` and holds both returns (`backing_bulletin_superseded`).

## 7. Reproducible Baseline 50-Case Synthetic Evaluation & Offline Ablation (`eval-abc`)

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
- Meko gives agents shared access to approved mappings, their original SHA-256 artifacts, and the audit records. The offline comparison supplies the same mappings directly to the rules, and both runs scored `49/50`.
- `0/30` false approvals is an observed result on the **30 curated synthetic negative cases**; `3.5 min/hold` is an explicit **synthetic assumption**.
- Sole miss in both Arm C and the offline check: `EVAL-020` (`"ValveCraft 8810 brass check valve surplus stock return"`) triggered the cross-supplier `"surplus"` entity guard and held for review instead of resolving to `STANDARD_POLICY_RETURN` (retained intentionally with zero held-out tuning).

## 8. Real Headless Chrome Browser Verification (Clean Checkout + Affirmative Bulletin Gate + Human Copy + Restart + Reconciliation)

Verified live against isolated datapacks, fresh YSQL schemas, and ephemeral UI ports in headless Google Chrome (CDP) at both desktop (`1440×810`) and mobile (`390×844`, zero horizontal overflow across all 4 tabs):
- **Baseline + YSQL reconciliation**: Initial load shows `13 shown` and `● Meko · YSQL` (with runtime diagnostics cleanly tucked in the expandable Runtime drawer). Selecting `DEC-RET-0002` leads with `"Restocking fee changed from 0% to 15%"`, aligned `0% → 15% (+15% fee)` comparison, warm ivory superseded bulletin document, and live **Mark reconciled** updating YSQL follow-up count and persisting across reload with Meko trace `4. Operator Reconciliation` (`idempotent_retry=true` on retry).
- **Bulletin-backed governed learning + prohibited mapping block + v2 supersession + live Meko restart**:
  1. Logging **Messy dock note (hold)** produces `Needs human review` with `Missing evidence`.
  2. Indexing **Load prohibited example** (`SUP-XREF-PROHIB-01`, `"prohibits mapping ... to BRG-4402-SEAL"`) and clicking **Check this mapping** / **Approve and share mapping** fails closed (`Blocked` / `prohibited_or_unclear_bulletin_clause`) and cannot be promoted.
  3. Indexing **Load v1 example** (`SUP-XREF-NB-4402 v1`) binds its real KB `document_id` and SHA-256 artifact, verifies the exact verbatim clause on warm ivory (`BRG-4402-SEAL`, while separately excluding `BRG-4402-OPEN`), and promotes `MAP-NB-4402-WH01` to Meko Collective Memory.
  4. Logging **Different wording (paraphrase)** in a fresh session resolves to `0% fee waiver` citing `SUP-XREF-NB-4402 v1` (`Verified` stamp, highlighted clause, `5`–`6` SHA-256 artifacts verified).
  5. Uploading **Load v2 update** supersedes `v1`; replaying flags the decision back to review with `"Replay could not verify this clause under current policy"` while preserving original `v1` clause and SHA-256 intact across Meko restart.
