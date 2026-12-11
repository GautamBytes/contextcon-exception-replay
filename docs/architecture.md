# Exception Replay — Technical Architecture

## System Overview

Exception Replay cleanly separates three responsibilities:
1. **Shared Context & Immutable Evidence (Local Meko MCP, SQLite + `sqlite-vec`)**: Datapacks, Base Policy Knowledge Base, promoted collective memories, SHA-256 content-addressed JSON/Markdown artifacts, and multi-agent conversation traces.
2. **Deterministic Policy Authorization (`src/exception_replay/policy.py`)**: Strict typed rules governing outcomes (`APPROVE_EXCEPTION_RETURN`, `STANDARD_POLICY_RETURN`, fail-closed `HOLD_FOR_REVIEW`), independent of raw semantic similarity scores.
3. **Operational Decision, Selective Replay & Reconciliation Index (Optional Local YugabyteDB YSQL, PostgreSQL 15.12-YB)**: Parameterized relational tables (`exception_revisions_idx`, `decisions_idx`, `replay_outcomes_idx`, `replay_jobs`, `replay_job_items`) for selective replay candidate discovery, frozen-snapshot crash/resume checkpointing, and idempotent operator reconciliation, with every row pointing back to Meko's SHA-256 artifact hashes.

```mermaid
flowchart LR
    Steward["Agent 1: supplier-policy-steward"] -->|"artifact_put + memory_add + verified memory_promote + KB"| Meko[("Local Meko MCP\n127.0.0.1:7791/mcp\nSQLite + sqlite-vec")]
    Intake["Agent 2: returns-intake-agent"] -->|"artifact_put + memory_add + trace"| Meko
    Meko -->|"context_search + memory_search + promoted_memories + SHA-256 artifact_get"| Eval["Agent 3: returns-evaluator-agent"]
    Eval -->|"deterministic typed policy → immutable decision artifact + trace"| Meko
    Meko -->|"conversation_list + owner conversation_get + artifact_get"| Audit["Agent 4: audit-replay-agent"]
    Audit -->|"before/after replay artifacts + Audit Report MD"| Meko
    Audit -.->|"optional durable SQL projection (ysqlsh)"| YB[("Local YugabyteDB YSQL\nPostgreSQL 15.12-YB\nOperational Index")]
    Meko <-->|"Live hardened JSON/same-origin API"| UI["Compact Operator UI\n127.0.0.1:8787"]
    YB -.->|"affected IDs + ops follow-up counts"| UI
```

## Key Trust-Boundary & Auditability Invariants

1. **Meko as Sole Context Source of Truth**: No hidden JSON database or mocked seed state. All 4 agents run as separate MCP sessions with distinct `agent_id`s and survive both browser reloads and full Meko server restarts.
2. **Verified Promotion & Safe Publication (`memory_promote`)**: `SupplierPolicyStewardAgent` writes `record_type="supplier_exception_revision_pending"` until `artifact_put`, `memory_add`, and verified `memory_promote` all succeed. On read, `_load_all_revisions_from_meko` checks Meko's real `promoted_memories` response key (and fails closed on unrecognized response shapes; beyond the 20-item unpaged window, verifies explicit steward promotion receipts + promoted KB lookup).
3. **Effective-Date Governance & No Revocation Fallback**: Only revisions with `effective_from <= evaluated_at` govern at `evaluated_at`. Future-scheduled revisions (`not_yet_effective`) never hide a still-effective `v1`; effective `revoked` revisions retire older approvals permanently with no fallback.
4. **Contradictory Duplicate Detection**: Conflicting artifacts for the same `(exception_id, revision)` are detected deterministically and fail closed to `HOLD_FOR_REVIEW`.
5. **Consistent Replay Semantics**: `AuditReplayAgent.replay_decisions` evaluates immutable original intake records against policy effective at the replay timestamp (`replayed_at`), preserving every historical `v1` artifact hash intact while accurately reflecting `v2` narrowings, revocations, or `v3` expansions.
6. **Governed Shared Learning Boundary (`IntakeAliasMapping`)**: Operator-approved mappings promoted to Meko Collective Memory only interpret messy raw intake text into canonical `(supplier_id, sku)` candidates; deterministic part-number, qualifier, cross-supplier, warehouse-scope, expiry, revocation, and conflict checks run before typed policy evaluation, and waivers still require exact authenticated lot/policy eligibility.
7. **Parameterized YSQL Selective Replay & Vulnerable-Boundary Recovery**: All YSQL queries execute via `PREPARE`/`EXECUTE` with JSONB payloads (zero string-interpolated literals). Selective candidate SQL catches previously matched decisions, previously denied/held decisions newly eligible under `(supplier_id, sku)` (e.g., `DEC-RET-0013` on `v3` expansion), and unresolved raw-intake holds, falling back automatically to full replay whenever scope or index completeness is uncertain. Checkpointed jobs freeze rule/mapping SHAs, candidate IDs, and `replayed_at`, and check Meko before writing on resume so a mid-batch crash after Meko write and before SQL ack recovers idempotently with zero duplicate Meko evidence and zero skipped decisions.
8. **Hardened Local Browser UI**: `POST` endpoints (`/api/replay`, `/api/report`, `/api/revisions`, `/api/learnings`, `/api/reconcile`, `/api/returns`) enforce `Content-Type: application/json`, loopback same-origin headers, strict ID/date/quantity validation, and delegated `data-*` click listeners (zero inline `onclick` interpolation).
