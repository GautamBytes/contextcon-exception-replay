# Exception Replay — Technical Architecture

## System Overview

Exception Replay separates **context retrieval** (handled by Meko's hybrid semantic + keyword + reranker engine) from **policy authorization** (handled by a deterministic, strictly typed policy engine over SHA-256-verified immutable artifacts).

```mermaid
flowchart LR
    Steward["Agent 1: supplier-policy-steward"] -->|"artifact_put + memory_add + memory_promote + KB upload"| Meko[("Local Meko MCP\n127.0.0.1:7791/mcp\nSQLite + sqlite-vec\nDatapack: exception-replay-ops")]
    Intake["Agent 2: returns-intake-agent"] -->|"artifact_put + memory_add + conversation trace"| Meko
    Meko -->|"context_search + memory_search + SHA-256 artifact_get"| Eval["Agent 3: returns-evaluator-agent"]
    Eval -->|"deterministic typed policy → immutable decision artifact + trace"| Meko
    Meko -->|"conversation_list + owner conversation_get + artifact_get"| Audit["Agent 4: audit-replay-agent"]
    Audit -->|"before/after replay artifacts + Audit Report MD"| Meko
    Meko <-->|"Live read/write API"| UI["Compact Operator UI\n127.0.0.1:8787"]
```

## Key Auditability Invariants

1. **No Hidden Database / No Mocked JSON Store**: Every supplier exception revision, intake request, decision record, replay comparison, and audit report is persisted inside Meko (`artifact_put` + `memory_add` + `conversation_add_message`). Stopping and restarting Meko preserves every record on disk (`.meko-data/meko.db`).
2. **Cryptographic Content Verification**: Every JSON payload written via `artifact_put` is canonicalized (`sort_keys=True`) and hashed with SHA-256 before upload; every `artifact_get` recomputes SHA-256 locally and raises `MekoIntegrityError` on any mismatch.
3. **Immutable History & Explicit Superseding**: Recording `EXC-NB-402 v2` never edits or deletes `EXC-NB-402 v1` or historical `v1` decisions. Fresh evaluations enforce latest-approved-revision precedence (`v2` supersedes `v1`), while `AuditReplayAgent` preserves the exact historical `v1` artifact hash alongside the replayed `v2` delta.
4. **Governance Boundary via `memory_promote`**: Only human-approved supplier exceptions (`approval_status="approved"`) are promoted via `memory_promote` into the datapack's shared knowledge layer. Unapproved drafts (`draft_pending_ops`) stay unpromoted and trigger fail-closed `HOLD_FOR_REVIEW`.
5. **Semantic Ranking vs. Typed Policy Control**: Meko's local `all-MiniLM-L6-v2` embedder and `ms-marco-MiniLM-L-6-v2` reranker surface near-matches (e.g., `BRG-4402-OPEN` vs `BRG-4402-SEAL` at rerank score `0.9998`, `SUP-NORTHBAY-IND` vs `SUP-NORTHBAY` at `0.9996`), and the typed policy engine explicitly records why each high-scoring candidate was rejected (`sku_near_match_mismatch`, `supplier_similar_unrelated`, `lot_out_of_scope`, `superseded_revision`, `expired_revision`).
6. **Fail-Closed Dependency Handling**: If Meko is stopped or unreachable, `ReturnsEvaluatorAgent` returns `run_state="DEPENDENCY_FAILED"` and `outcome="HOLD_FOR_REVIEW"` with `applied_exception=None` and zero fabricated evidence.
