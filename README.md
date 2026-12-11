# Exception Replay — Auditable Supplier Exception Evaluation & Replay on Meko MCP + YugabyteDB YSQL

**ContextCon Hackathon · Primary Theme: Best Auditability (and Best Use of Shared Memory)**

Exception Replay gives a small commercial parts retailer's returns and supplier operations staff a verifiable audit trail showing **exactly which live supplier exception revision an agent applied** to every replacement-part return—and lets an auditor **replay affected historical decisions** when a supplier narrows, expands, or revokes an exception, without mutating historical claims or SHA-256 evidence.

All data is synthetic (ordinary replacement parts: bearings, valves, belts, ceramic fuses). There are **no real returns, no customer PII, no ERP writes, and no financial transfers**.

---

## Architecture & Honest Platform Separation

1. **Meko (`127.0.0.1:7791/mcp`) — Mandatory Shared Context & Immutable Evidence Layer**:
   - Uses official Apache 2.0 local Meko (`yugabyte/meko` `1.20261210.0`) with isolated `--data-dir` (`.meko-data/`), running SQLite 3.53.4 + `sqlite-vec` v0.1.9 + local `Xenova/all-MiniLM-L6-v2` embeddings + `Xenova/ms-marco-MiniLM-L-6-v2` reranker. *(We do not equate local Meko's SQLite store with YugabyteDB; Meko Cloud runs on YugabyteDB and exposes cloud-only `amp_*` tools.)*
   - Four **independently started MCP agents** (separate sessions, separate `agent_id`s, separate Meko conversations, zero hidden local JSON database) share one datapack (`exception-replay-ops`):
     * `supplier-policy-steward`: Indexes `policies/base-returns-policy.md` into Meko KB (`knowledgebase_upload_file`), writes canonical immutable revisions and **human-approved scoped intake alias learnings** (`IntakeAliasMapping`) via SHA-256 `artifact_put` + `memory_add`, and calls `memory_promote` **only** after explicit operator approval (verified against Meko's `promoted_memories` store).
     * `returns-intake-agent`: Captures synthetic replacement-part return requests—including messy raw warehouse notes without canonical IDs—with stable application-owned `decision_id`s (`DEC-RET-0001`..`DEC-RET-0013`) as immutable Meko artifacts and traces.
     * `returns-evaluator-agent`: Independently opens a fresh MCP session, retrieves live approved intake learnings (`context_search`, `memory_search`, verified `promoted_memories`) to interpret raw intake phrases (never bypassing typed scope/part/lot policy), then retrieves exception revisions and runs the **deterministic typed policy engine** (`src/exception_replay/policy.py`).
     * `audit-replay-agent`: Reconstructs full cross-agent Meko traces (`conversation_list` + per-owner `conversation_get` + SHA-256 `artifact_get` across steward, intake, evaluator, learning, replay, and reconciliation), replays historical decisions against effective policy while preserving `v1` artifacts untouched, records attributable operator reconciliation evidence, and stores a plain-English Markdown Audit Report back in Meko.
2. **Official Local YugabyteDB YSQL (Optional Parameterized Operational Index, Selective Replay & Checkpointing)**:
   - Connects over loopback to a local open-source YugabyteDB YSQL cluster (verified on native macOS ARM `PostgreSQL 15.12-YB-2026.1.3.2-b0` via `ysqlsh`, zero cloud account) using configurable env vars (`YUGABYTE_YSQLSH`, `YUGABYTE_HOST`, `YUGABYTE_PORT`, `YUGABYTE_SCHEMA`).
   - Uses **100% parameterized YSQL** (`PREPARE`/`EXECUTE` with JSONB parameters) across `exception_revisions_idx`, `decisions_idx`, `replay_outcomes_idx`, `replay_jobs`, and `replay_job_items`:
     * **Selective replay candidate selection** (`yb-replay`) covering previously matched decisions, previously denied/held decisions newly eligible under `(supplier_id, sku)` (catching `DEC-RET-0013` on `v3` expansion), and unresolved raw-intake holds—with automatic fallback to full replay whenever scope or index completeness is uncertain.
     * **Durable crash/resume checkpoints** freezing rule SHAs, mapping SHAs, candidate set, and `replayed_at`, recovering idempotently even across a mid-batch crash right after writing a Meko result and before acknowledging it in SQL (zero duplicate Meko evidence, zero skipped decisions).
     * **Live operator reconciliation** (`reconcile` / UI `Mark Reconciled`) against the latest per-decision follow-up state with attributable Meko SHA-256 evidence and idempotent retry handling.
   - **Lightweight local mode preserved**: When `YUGABYTE_YSQLSH` is unset (or `--no-yugabyte` is passed), the complete Meko workflow runs standalone with zero external database setup.
3. **Agent Execution vs. Deterministic Policy Logic**:
   - **Independent agent executions / Meko conversations**: Policy publication, return intake, return evaluation, and audit replay each execute as separate MCP sessions with distinct `agent_id`s and Meko conversations (also runnable as standalone CLI OS processes).
   - **Local retrieval vs. deterministic policy**: Meko's local embedding + cross-encoder reranker surfaces candidates and scores (`0.999+` even on near-matches); deterministic Python policy rules control every outcome (`APPROVE_EXCEPTION_RETURN`, `STANDARD_POLICY_RETURN`, or fail-closed `HOLD_FOR_REVIEW`). **No external LLM API key is required or called in the default no-key local demo.**

---

## Fresh Checkout Quick Start (Zero Cloud Accounts, Zero Global Hooks)

Requires only **Python 3.10+** (zero `pip` dependencies).

### Step 1: Download & Checksum-Verify Official Local Meko (Isolated to `.meko-runtime/`)

```sh
mkdir -p .meko-runtime
curl -fsSL -o .meko-runtime/SHA256SUMS \
  https://github.com/yugabyte/meko/releases/download/meko-v1.20261210.0/SHA256SUMS
curl -fsSL -o .meko-runtime/meko-1.20261210.0-darwin-arm64.tar.gz \
  https://github.com/yugabyte/meko/releases/download/meko-v1.20261210.0/meko-1.20261210.0-darwin-arm64.tar.gz
(cd .meko-runtime && grep ' meko-1.20261210.0-darwin-arm64.tar.gz$' SHA256SUMS | shasum -a 256 -c - && tar -xzf meko-1.20261210.0-darwin-arm64.tar.gz)
```

*(Or set `MEKO_BIN=/path/to/meko` and optionally `MEKO_DATA_DIR=/path/to/isolated-data`.)*

### Step 2: Run the Full Multi-Agent Demo (13 Audited Decisions + Meko Restart + Replay)

**Lightweight Meko-only local mode**:
```sh
PYTHONPATH=src python3 -m exception_replay.cli run-demo --reset --no-yugabyte --json-summary
```

**Full Meko + Official Local YugabyteDB YSQL mode** (after starting an isolated local YugabyteDB cluster per `https://docs.yugabyte.com/stable/quick-start/macos/` and waiting until `ysqlsh -c "SELECT version();"` succeeds — startup takes ~90 seconds):
```sh
YUGABYTE_YSQLSH=/path/to/yugabyte/bin/ysqlsh \
YUGABYTE_HOST=127.0.0.1 \
YUGABYTE_PORT=5433 \
YUGABYTE_SCHEMA=exception_replay_demo \
PYTHONPATH=src python3 -m exception_replay.cli run-demo --reset --require-yugabyte --json-summary
```

### Step 3: Exact Replay, Audit, YSQL Query, Fault-Test, Operator UI, and Test Commands

```sh
# Standalone replay against current effective policy in Meko:
PYTHONPATH=src python3 -m exception_replay.cli replay --reason "Audit replay after policy correction"

# Reconstruct multi-agent Meko trace + SHA-256 verification for an impacted decision:
PYTHONPATH=src python3 -m exception_replay.cli audit --decision-id DEC-RET-0002

# Generate plain-English Markdown audit report from live Meko traces:
PYTHONPATH=src python3 -m exception_replay.cli report --markdown-only

# Query YugabyteDB YSQL operational index for decisions affected by EXC-NB-402 < v2:
YUGABYTE_YSQLSH=/path/to/yugabyte/bin/ysqlsh YUGABYTE_PORT=5433 YUGABYTE_SCHEMA=exception_replay_demo \
  PYTHONPATH=src python3 -m exception_replay.cli yb-affected --exception-id EXC-NB-402 --below-revision 2

# Parameterized YugabyteDB selective replay with durable checkpoint (and resume via --resume-job-id):
YUGABYTE_YSQLSH=/path/to/yugabyte/bin/ysqlsh YUGABYTE_PORT=5433 YUGABYTE_SCHEMA=exception_replay_demo \
  PYTHONPATH=src python3 -m exception_replay.cli yb-replay --exception-id EXC-NB-402 --supplier-id SUP-NORTHBAY --sku BRG-4402-SEAL

# Reconcile an impacted decision in YugabyteDB YSQL + write attributable Meko evidence (idempotent on retry):
YUGABYTE_YSQLSH=/path/to/yugabyte/bin/ysqlsh YUGABYTE_PORT=5433 YUGABYTE_SCHEMA=exception_replay_demo \
  PYTHONPATH=src python3 -m exception_replay.cli reconcile --decision-id DEC-RET-0002 --note "Credit memo reconciled"

# Reproducible 50-case held-out A/B/C evaluation of governed shared learning (no LLM keys):
PYTHONPATH=src python3 -m exception_replay.cli eval-abc

# Fail-closed Meko dependency failure proof:
PYTHONPATH=src python3 -m exception_replay.cli test-fault --decision-id DEC-RET-FAULT-01 --closed-port 17799

# Hardened live Operator UI (http://127.0.0.1:8787, same-origin JSON writes, survives browser reload):
PYTHONPATH=src python3 -m exception_replay.cli serve-ui --port 8787

# Full automated test suite (13 tests: policy, governed learning, live Meko, UI hardening, selective YSQL replay, crash/resume & reconciliation):
python3 -m unittest tests/test_exception_replay.py -v
```

---

## Governed Shared Learning & Fair 50-Case Held-Out A/B/C Evaluation

When a warehouse return note uses unfamiliar supplier/part wording, intake records an explicit `HOLD_FOR_REVIEW` preserving the raw text. After an operator approves a scoped `IntakeAliasMapping` (supplier, warehouse scope, canonical SKU, validity window, verifiable `supplier_evidence_ref`) and promotes it to Meko Collective Memory, fresh independent sessions retrieve and apply that learning to held-out paraphrases while still enforcing exact authenticated part/lot/policy rules (conflicting, near-match, cross-supplier, expired, unapproved, or revoked mappings fail closed).

Reproducible evaluation (`eval-abc`, [docs/eval-abc-results.json](docs/eval-abc-results.json)) over **50 held-out cases** (strictly separated from 6 seed holds with zero held-out tuning; synthetic manual triage baseline `3.5 min/hold`):

| Arm | Exact Outcome Match | Correct Assisted Resolutions | Unnecessary Holds | False Approvals | Total Manual Holds | Est. Reviewer Time |
|---|---:|---:|---:|---:|---:|---:|
| **A**: Deterministic normalized exact lookup (same approved facts) | `26/50` | `2/26` | `24/26` | `0/30` | `48/50` | `168.0 min` |
| **B**: Current workflow with learned mappings disabled | `24/50` | `0/26` | `26/26` | `0/30` | `50/50` | `175.0 min` |
| **C**: Meko Collective Memory governed learning enabled | `49/50` | `25/26` | `1/26` | `0/30` | `25/50` | `87.5 min` |

*Honest reporting note*: Arm C has 1 conservative miss (`EVAL-020`: `"ValveCraft 8810 brass check valve surplus stock return"` triggered the cross-supplier `"surplus"` entity guard and held for review instead of returning `STANDARD_POLICY_RETURN`—retained intentionally without tuning on the held-out set).*

---

## Core Policy & Trust-Boundary Guarantees
- **Verified promotion + approver metadata**: An `approved` revision only authorizes waivers when Meko's `promoted_memories` store confirms promotion and both `approved_by` and `approved_at` are valid. Incomplete/partial publications fail closed (`HOLD_FOR_REVIEW`).
- **Effective-date precedence**: Pre-effective future revisions (`effective_from > evaluated_at`) never hide or retire a currently active `v1` revision early.
- **No fallback behind revocations**: Effective `revoked` revisions immediately retire older approvals without falling back to `v1`.
- **Contradictory duplicate revisions**: Conflicting artifacts sharing the same `(exception_id, revision)` deterministically trigger `HOLD_FOR_REVIEW`.
- **Consistent replay timing**: Replay evaluates original immutable intake inputs against policy effective at the replay timestamp (so a newly effective `v3` expanding scope works consistently while historical `v1` artifacts stay byte-identical).
- **Hardened local Operator UI**: Browser writes enforce `Content-Type: application/json`, loopback same-origin (`Host`, `Origin`/`Referer`, `Sec-Fetch-Site`), strict ID/date/quantity validation, and delegated `data-decision-id` click listeners (zero inline `onclick` interpolation).

## Documentation & Evidence
- Architecture & dataflow: [docs/architecture.md](docs/architecture.md)
- Live verification evidence (Meko + YugabyteDB YSQL + 50-case A/B/C eval + selective replay + crash/resume + browser checks): [docs/verification-evidence.md](docs/verification-evidence.md)
- Full 50-case held-out A/B/C evaluation output: [docs/eval-abc-results.json](docs/eval-abc-results.json)
- Captured local Meko 1.20261210.0 MCP tool schemas: [docs/meko-local-mcp-tools.json](docs/meko-local-mcp-tools.json)
- Initial real Meko persistence spike: [scripts/spike_meko_mcp.py](scripts/spike_meko_mcp.py)

> **Submission Cutoff Reminder**: The live HackerEarth ContextCon page (last published Dec 11, 2026) lists submissions due **Jan 17, 2027 at 11:59 PM PT** (demo video under 5 minutes, public repo, docs). Confirm the practical portal cutoff before submitting.
