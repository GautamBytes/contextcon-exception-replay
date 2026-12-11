# Verification Evidence (Real Local Meko 1.20261210.0)

All evidence below was captured from live execution on macOS (Apple Silicon `darwin/arm64`, Python 3.14.7) against the official Apache 2.0 release `meko-v1.20261210.0` running on loopback `http://127.0.0.1:7791/mcp` with isolated `--data-dir` (`.meko-data/`). No bearer tokens or credentials are logged.

## 1. Official Binary & Checksum Verification

- Release: `https://github.com/yugabyte/meko/releases/tag/meko-v1.20261210.0` (commit `2a0363c`)
- Artifact: `meko-1.20261210.0-darwin-arm64.tar.gz` — verified `OK` against official `SHA256SUMS`
- Engine: Go 1.26.0, SQLite 3.53.4, `sqlite-vec` v0.1.9, Schema 16
- Local context engine: `Xenova/all-MiniLM-L6-v2` (384 dims) + `Xenova/ms-marco-MiniLM-L-6-v2` reranker (`transformers.js`, `usage_stats.sends: false`)
- Live `tools/list` output captured in [meko-local-mcp-tools.json](meko-local-mcp-tools.json) (40 MCP tools).

## 2. Initial Cross-Process & Cross-Restart MCP Spike

Script: `scripts/spike_meko_mcp.py`

- **Writer process** (`supplier-policy-writer`, Meko PID `59886`):
  - `artifact_put` (`EXC-NB-402-v1.json`): `artifact_id=3ac3de21-3036-434f-95bc-a7151fd57631`, `content_hash=d1d58c2ebeb8e1e01ec076f693808998a13edc7bc7da83067e802e7e425e78cc` (exact SHA-256 match)
  - `memory_add`: `id=d67757be-76dc-405e-8d10-8eaa597d8d93`
  - `conversation_add_message`: `message_id=454097a0a58e178222ed722dd13f9167`
- **Full Meko server restart**: `meko stop` → `meko start` (new PID `59931`, context engine ready in `0.2s`, persisted storage confirmed: 509 B artifacts, 532 B memories, 477 B conversations).
- **Separate reader process** (`returns-evaluator-agent`):
  - `memory_search` hit `d67757be-76dc-405e-8d10-8eaa597d8d93` (`score=0.6455`)
  - `artifact_get` returned byte-identical `EXC-NB-402-v1.json` matching SHA-256
  - `memory_promote` succeeded locally (`inserted_ids=["d67757be-76dc-405e-8d10-8eaa597d8d93"]`)
  - Confirmed `conversation_get` enforces `agent_id` ownership (`agent_id_mismatch` when queried with a non-owner `agent_id`; owner discovered via `conversation_list`).

## 3. Full End-to-End 13-Decision Demo & Replay Run

Command:
```sh
PYTHONPATH=src python3 -m exception_replay.cli run-demo --reset --json-summary
```

Observed results:
- **Datapack**: `exception-replay-ops` (`688edb50-0880-45cf-9738-fd918bc68c9f`)
- **Base Policy KB**: `policies/base-returns-policy.md` indexed (`state=completed`)
- **v1 Revisions Recorded**:
  - `EXC-NB-402 v1` (`approved`, `promoted=True`, `sha256=1bcd21219053b4...`)
  - `EXC-VC-881 v1` (`approved`, `promoted=True`, `sha256=0d8567a796851f...`)
  - `EXC-BL-310 v1` (`draft_pending_ops`, `promoted=False`, `sha256=553d345a2fddc7...`)
  - `EXC-TP-220 v1` (`approved`, expired `2026-11-30`, `promoted=True`, `sha256=de61eab213798f...`)
- **v2 Narrowing Corrections Recorded**:
  - `EXC-NB-402 v2` (lots `['LOT-2026-Q4-A']`, `approved_by=ops-director-priya`, `promoted=True`, `sha256=cc47d907a59a31...`)
  - `EXC-VC-881 v2` (lots `['LOT-VC-901']`, `approved_by=ops-director-priya`, `promoted=True`, `sha256=93e777928fdf79...`)
- **Full Meko Server Restart**: `old_pid=60467` → `new_pid=60573`, `223,963` bytes persisted on disk.
- **Post-Restart Fresh Run (`DEC-RET-0013`, `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-2026-Q4-B`)**:
  - Outcome: `STANDARD_POLICY_RETURN` (`fee=15%`, `reason_code=lot_excluded_by_active_revision`, `artifact_sha256=0b39b7468fceb379a9b00386724b3d59a5f50115683e2dd09dcb6dad154aaf79`)
- **Replay Summary (`batch_id=replay-61d70b5d`)**:
  - `total_replayed`: `13`
  - `impacted_count`: `3` (`['DEC-RET-0002', 'DEC-RET-0003', 'DEC-RET-0009']`)
  - `stale_evidence_count`: `5` (all historical `v1` claims preserved intact with original SHA-256 hashes)
- **Generated Audit Report Stored in Meko**: `AUDIT-20261211-192516` (`sha256=51548b6cdc010aaa50110be1ce89ac2a84bdba7f4438cef7e95d92a9f66186b2`)

## 4. Live Meko Hybrid Reranker Scores vs. Typed Policy Rejection Proof

Captured from live `AuditReplayAgent.reconstruct_decision_audit(...)`:
- **`DEC-RET-0002` (Impacted v1 → v2)**:
  - `EXC-NB-402 v1`: Meko `rerank_score=0.9999` → `superseded_revision` (preserved for audit reconstruction only)
  - `EXC-NB-402 v2`: Meko `rerank_score=0.9998` → `lot_out_of_scope` (`LOT-2026-Q4-B` excluded from `['LOT-2026-Q4-A']`)
  - Outcome changed: `APPROVE_EXCEPTION_RETURN` (0% fee) → `STANDARD_POLICY_RETURN` (15% fee)
- **`DEC-RET-0004` (Near-Match SKU `BRG-4402-OPEN` vs `BRG-4402-SEAL`)**:
  - `EXC-NB-402 v2`: Meko `rerank_score=0.9998` → rejected as `sku_near_match_mismatch` (`similarity=0.769`)
- **`DEC-RET-0005` (Similar Unrelated Supplier `SUP-NORTHBAY-IND` vs `SUP-NORTHBAY`)**:
  - `EXC-NB-402 v2`: Meko `rerank_score=0.9996` → rejected as `supplier_similar_unrelated`

## 5. Fail-Closed Dependency Failure Proof

Command:
```sh
PYTHONPATH=src python3 -m exception_replay.cli test-fault --decision-id DEC-RET-FAULT-01 --closed-port 17799
```

Observed output:
```json
{
  "decision_id": "DEC-RET-FAULT-01",
  "run_state": "DEPENDENCY_FAILED",
  "outcome": "HOLD_FOR_REVIEW",
  "reason_code": "meko_dependency_failure_fail_closed",
  "applied_exception": null,
  "dependency_error": "Meko MCP unreachable at http://127.0.0.1:17799/mcp: <urlopen error [Errno 61] Connection refused>"
}
```

## 6. Automated Test Suite Results

Command:
```sh
python3 -m unittest tests/test_exception_replay.py -v
```

Result: **4 / 4 tests passed (`OK`) in 7.161s**, covering unit policy rules, live Meko reload, live Meko restart, stale/superseded evidence preservation, near-match rejections, live Operator UI HTTP endpoints (`/`, `/api/snapshot`, `/api/decision/DEC-RET-0002`), and fail-closed dependency fault handling.
