# Exception Replay — Auditable Supplier Exception Evaluation & Replay on Meko MCP + YugabyteDB YSQL

**ContextCon Hackathon · Primary Theme: Best Auditability (and Best Use of Shared Memory)**

Exception Replay gives a small commercial parts retailer's returns and supplier operations staff a verifiable audit trail showing **exactly which live supplier exception revision an agent applied** to every replacement-part return—and lets an auditor **replay affected historical decisions** when a supplier narrows, expands, or revokes an exception, without mutating historical claims or SHA-256 evidence.

All data is synthetic (ordinary replacement parts: bearings, valves, belts, ceramic fuses). There are **no real returns, no customer PII, no ERP writes, and no financial transfers**.

---

## Architecture & Honest Platform Separation

1. **Meko (`127.0.0.1:7791/mcp`) — Mandatory Shared Context & Immutable Evidence Layer**:
   - Uses official Apache 2.0 local Meko (`yugabyte/meko` `1.20261210.0`) with isolated `--data-dir` (`.meko-data/`), running SQLite 3.53.4 + `sqlite-vec` v0.1.9 + local `Xenova/all-MiniLM-L6-v2` embeddings + `Xenova/ms-marco-MiniLM-L-6-v2` reranker. *(We do not equate local Meko's SQLite store with YugabyteDB; Meko Cloud runs on YugabyteDB and exposes cloud-only `amp_*` tools.)*
   - Four **independently started MCP agents** (separate sessions, separate `agent_id`s, separate Meko conversations, zero hidden local JSON database) share one datapack (`exception-replay-ops`):
     * `supplier-policy-steward`: Indexes `policies/base-returns-policy.md` into Meko KB (`knowledgebase_upload_file`), writes canonical immutable revisions via SHA-256 `artifact_put` + `memory_add`, and calls `memory_promote` **only** for human-approved revisions (verified against Meko's `promoted_memories` store).
     * `returns-intake-agent`: Captures synthetic replacement-part return requests with stable application-owned `decision_id`s (`DEC-RET-0001`..`DEC-RET-0013`) as immutable Meko artifacts and traces.
     * `returns-evaluator-agent`: Independently opens a fresh MCP session, retrieves live context (`context_search`, `memory_search`, `artifact_get` with SHA-256 check, `promoted_memories` check), and runs the **deterministic typed policy engine** (`src/exception_replay/policy.py`).
     * `audit-replay-agent`: Reconstructs full cross-agent Meko traces (`conversation_list` + per-owner `conversation_get` + SHA-256 `artifact_get`), replays historical decisions against the effective policy at the replay timestamp while preserving historical `v1` artifacts untouched, flags impacted/stale decisions, and stores a plain-English Markdown Audit Report back in Meko.
2. **Official Local YugabyteDB YSQL (Optional Operational Decision & Replay Index)**:
   - Connects over loopback to a local open-source YugabyteDB YSQL cluster (verified on native macOS ARM `PostgreSQL 15.12-YB-2026.1.3.2-b0` via `ysqlsh`, zero cloud account) using configurable env vars (`YUGABYTE_YSQLSH`, `YUGABYTE_HOST`, `YUGABYTE_PORT`, `YUGABYTE_SCHEMA`).
   - Projects durable relational tables (`exception_revisions_idx`, `decisions_idx`, `replay_outcomes_idx`) for SQL impact queries (`SELECT decision_id ... WHERE applied_exception_id = 'EXC-NB-402' AND applied_revision < 2`) and idempotent ops reconciliation keyed by primary key—while every evidence byte still resolves from Meko's SHA-256 artifacts.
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

# Fail-closed Meko dependency failure proof:
PYTHONPATH=src python3 -m exception_replay.cli test-fault --decision-id DEC-RET-FAULT-01 --closed-port 17799

# Hardened live Operator UI (http://127.0.0.1:8787, same-origin JSON writes, survives browser reload):
PYTHONPATH=src python3 -m exception_replay.cli serve-ui --port 8787

# Full automated test suite (policy regressions, live Meko, UI hardening, optional live YSQL):
python3 -m unittest tests/test_exception_replay.py -v
```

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
- Live verification evidence (Meko + YugabyteDB YSQL + restart + fault + tests): [docs/verification-evidence.md](docs/verification-evidence.md)
- Captured local Meko 1.20261210.0 MCP tool schemas: [docs/meko-local-mcp-tools.json](docs/meko-local-mcp-tools.json)
- Initial real Meko persistence spike: [scripts/spike_meko_mcp.py](scripts/spike_meko_mcp.py)

> **Submission Cutoff Reminder**: The live HackerEarth ContextCon page (last published Dec 11, 2026) lists submissions due **Jan 17, 2027 at 11:59 PM PT** (demo video under 5 minutes, public repo, docs). Confirm the practical portal cutoff before submitting.
