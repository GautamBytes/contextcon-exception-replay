# Exception Replay — Auditable Supplier Exception Evaluation & Replay on Meko MCP

**ContextCon Hackathon · Track: Best Auditability (and Best Use of Shared Memory)**

Exception Replay gives a small retailer's returns and supplier operations team a verifiable audit trail showing **exactly which live supplier exception revision an agent applied** to every replacement-part return—and lets an auditor **replay affected historical decisions** when a supplier narrows or corrects an exception, without mutating historical claims or evidence.

All data is synthetic (ordinary commercial replacement parts: bearings, valves, belts, ceramic fuses). There are **no real returns, no customer PII, no ERP writes, and no financial transfers**.

---

## Why Meko Is at the Core

Every persistent record lives inside a real local **Meko** instance (`yugabyte/meko` Apache 2.0 release `1.20261210.0`, SQLite 3.53.4 + `sqlite-vec` v0.1.9 + local `all-MiniLM-L6-v2` embedder + `ms-marco-MiniLM-L-6-v2` reranker) running on loopback `http://127.0.0.1:7791/mcp` with an isolated `--data-dir` (`.meko-data/`).

Four **independently started MCP agents** (separate sessions, separate `agent_id`s, zero hidden local JSON database) share a dedicated Meko datapack (`exception-replay-ops`):

1. **`supplier-policy-steward`** (Writer): Uploads the base returns policy (`policies/base-returns-policy.md`) via `knowledgebase_upload_file`, stores immutable supplier exception revisions (`v1`, `v2`) via SHA-256 content-addressed `artifact_put` + `memory_add`, and calls `memory_promote` **only** for human-approved revisions (unapproved drafts stay unpromoted).
2. **`returns-intake-agent`** (Intake): Captures synthetic replacement-part return requests with stable application-owned `decision_id`s (`DEC-RET-0001`..`DEC-RET-0013`), persisting immutable intake snapshots via `artifact_put`, `memory_add`, and `conversation_add_message`.
3. **`returns-evaluator-agent`** (Independent Reader/Evaluator): Opens a fresh MCP session, retrieves live context from Meko (`context_search`, `memory_search`, `conversation_list`, SHA-256-verified `artifact_get`), uses Meko hybrid reranker scores to surface candidates, and runs a **deterministic typed policy engine** that controls every outcome (`APPROVE_EXCEPTION_RETURN`, `STANDARD_POLICY_RETURN`, or fail-closed `HOLD_FOR_REVIEW`).
4. **`audit-replay-agent`** (Auditor & Replay Engine): Reconstructs full cross-agent Meko traces (`conversation_list` + per-owner `conversation_get` + SHA-256 `artifact_get` + `memory_get_by_id`), replays historical decisions against live approved `v2` revisions without altering historical `v1` artifacts, flags impacted decisions and stale evidence, and writes a Markdown Audit Report back into Meko via `artifact_put`.

---

## Quick Start (Zero Cloud Accounts, Zero Global Hooks)

### 1. Official Local Meko Binary (macOS Apple Silicon, isolated to this directory)

The project uses the official Apache 2.0 release `meko-v1.20261210.0` unpacked into `.meko-runtime/` (ignored by git) and an isolated data directory `.meko-data/` on loopback `127.0.0.1:7791`. No shell rc changes, launchd login agents, global hooks, or cloud keys are created.

If `.meko-runtime/` is not yet present on a fresh clone:

```sh
mkdir -p .meko-runtime
curl -fsSL -o .meko-runtime/SHA256SUMS \
  https://github.com/yugabyte/meko/releases/download/meko-v1.20261210.0/SHA256SUMS
curl -fsSL -o .meko-runtime/meko-1.20261210.0-darwin-arm64.tar.gz \
  https://github.com/yugabyte/meko/releases/download/meko-v1.20261210.0/meko-1.20261210.0-darwin-arm64.tar.gz
(cd .meko-runtime && grep ' meko-1.20261210.0-darwin-arm64.tar.gz$' SHA256SUMS | shasum -a 256 -c - && tar -xzf meko-1.20261210.0-darwin-arm64.tar.gz)
```

*(Or set `MEKO_BIN=/path/to/meko` if you already have an official local `meko` binary.)*

### 2. Run the Full End-to-End Multi-Agent Demo (13 Audited Decisions + Live Meko Restart + Replay)

Requires only Python 3.10+ (zero external `pip` dependencies):

```sh
PYTHONPATH=src python3 -m exception_replay.cli run-demo --reset --json-summary
```

This single command proves:
1. Local Meko startup on isolated `.meko-data/` (`127.0.0.1:7791`).
2. Base policy KB indexing (`knowledgebase_upload_file`) + `v1` exception seeding (`EXC-NB-402 v1`, `EXC-VC-881 v1`, unapproved draft `EXC-BL-310 v1`, expired `EXC-TP-220 v1`).
3. Independent intake and evaluation of **12 synthetic replacement-part returns** under `v1`.
4. Human-approved **`v2` narrowing corrections** (`EXC-NB-402 v2`: `LOT-2026-Q4-A` only; `EXC-VC-881 v2`: `LOT-VC-901` only).
5. **Full local Meko server restart** (`meko stop` → `meko start`, verified new PID and persisted SQLite bytes).
6. Post-restart fresh evaluation of **`DEC-RET-0013`** (`LOT-2026-Q4-B`), proving fresh runs immediately use `v2` (`STANDARD_POLICY_RETURN`) and ignore superseded `v1`.
7. Full replay of all 13 decisions, flagging the **3 impacted decisions** (`DEC-RET-0002`, `DEC-RET-0003`, `DEC-RET-0009`) while preserving historical `v1` artifacts untouched, plus saving a generated Audit Report into Meko.

### 3. Exact Replay, Audit, Fault-Test, and Operator UI Commands

```sh
# Exact standalone replay command (reads live from Meko, writes immutable replay comparisons):
PYTHONPATH=src python3 -m exception_replay.cli replay --reason "Audit replay after v2 lot narrowing"

# Reconstruct complete multi-agent Meko trace + SHA-256 verification for an impacted decision:
PYTHONPATH=src python3 -m exception_replay.cli audit --decision-id DEC-RET-0002

# Generate and print the Markdown Audit Report directly from live Meko traces:
PYTHONPATH=src python3 -m exception_replay.cli report --markdown-only

# Prove fail-closed HOLD_FOR_REVIEW on Meko dependency failure:
PYTHONPATH=src python3 -m exception_replay.cli test-fault --decision-id DEC-RET-FAULT-01 --closed-port 17799

# Launch the compact live Meko-backed Operator UI at http://127.0.0.1:8787:
PYTHONPATH=src python3 -m exception_replay.cli serve-ui --port 8787

# Run the full automated unit + live Meko integration test suite:
python3 -m unittest tests/test_exception_replay.py -v
```

---

## Audited Synthetic Decisions Matrix (13 Decisions)

| Decision ID | Supplier / SKU / Lot | Scenario | Initial Outcome | Replay (Live v2) | Delta Status |
|---|---|---|---|---|---|
| `DEC-RET-0001` | `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-2026-Q4-A` | Covered under v1 & v2 | `APPROVE_EXCEPTION_RETURN` (v1) | `APPROVE_EXCEPTION_RETURN` (v2) | `UNCHANGED_STILL_COVERED` (v1 stale) |
| `DEC-RET-0002` | `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-2026-Q4-B` | Narrowed out in v2 | `APPROVE_EXCEPTION_RETURN` (v1) | `STANDARD_POLICY_RETURN` | **`IMPACTED_OUTCOME_CHANGED`** |
| `DEC-RET-0003` | `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-2026-Q4-C` | Narrowed out in v2 | `APPROVE_EXCEPTION_RETURN` (v1) | `STANDARD_POLICY_RETURN` | **`IMPACTED_OUTCOME_CHANGED`** |
| `DEC-RET-0004` | `SUP-NORTHBAY` / `BRG-4402-OPEN` / `LOT-2026-Q4-A` | Near-match SKU (Meko score `0.9998`) | `STANDARD_POLICY_RETURN` | `STANDARD_POLICY_RETURN` | `UNCHANGED_OUT_OF_SCOPE` |
| `DEC-RET-0005` | `SUP-NORTHBAY-IND` / `BRG-4402-SEAL` / `LOT-2026-Q4-A` | Similar unrelated supplier (`0.9996`) | `STANDARD_POLICY_RETURN` | `STANDARD_POLICY_RETURN` | `UNCHANGED_OUT_OF_SCOPE` |
| `DEC-RET-0006` | `SUP-NORTHBAY` / `BRG-4402-SEAL` / *(missing)* | Missing lot code | `HOLD_FOR_REVIEW` | `HOLD_FOR_REVIEW` | `UNCHANGED_HOLD` |
| `DEC-RET-0007` | `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-...A / ...B mixed` | Ambiguous mixed carton | `HOLD_FOR_REVIEW` | `HOLD_FOR_REVIEW` | `UNCHANGED_HOLD` |
| `DEC-RET-0008` | `SUP-VALVECRAFT` / `VLV-8810-BRASS` / `LOT-VC-901` | Covered under v1 & v2 | `APPROVE_EXCEPTION_RETURN` (v1) | `APPROVE_EXCEPTION_RETURN` (v2) | `UNCHANGED_STILL_COVERED` (v1 stale) |
| `DEC-RET-0009` | `SUP-VALVECRAFT` / `VLV-8810-BRASS` / `LOT-VC-902` | Narrowed out in v2 | `APPROVE_EXCEPTION_RETURN` (v1) | `STANDARD_POLICY_RETURN` | **`IMPACTED_OUTCOME_CHANGED`** |
| `DEC-RET-0010` | `SUP-VALVECRAFT` / `VLV-8810-STEEL` / `LOT-VC-901` | Near-match SKU | `STANDARD_POLICY_RETURN` | `STANDARD_POLICY_RETURN` | `UNCHANGED_OUT_OF_SCOPE` |
| `DEC-RET-0011` | `SUP-BELTLINE` / `BLT-310-KEVLAR` / `LOT-BL-404` | Unapproved draft (unpromoted) | `HOLD_FOR_REVIEW` | `HOLD_FOR_REVIEW` | `UNCHANGED_HOLD` |
| `DEC-RET-0012` | `SUP-THERMAPRO` / `FUS-220-CERAMIC` / `LOT-TP-110` | Expired revision (`2026-11-30`) | `STANDARD_POLICY_RETURN` | `STANDARD_POLICY_RETURN` | `UNCHANGED_OUT_OF_SCOPE` |
| `DEC-RET-0013` | `SUP-NORTHBAY` / `BRG-4402-SEAL` / `LOT-2026-Q4-B` | Fresh run **after Meko restart** | `STANDARD_POLICY_RETURN` (v2) | `STANDARD_POLICY_RETURN` (v2) | `UNCHANGED_OUT_OF_SCOPE` |

---

## Verified Local Meko Platform Notes

Discovered directly against live `meko 1.20261210.0` (exact tool schemas saved in `docs/meko-local-mcp-tools.json`):
- **40 local MCP tools** are available out of the box (`memory_*`, `conversation_*`, `artifact_*`, `context_search`, `knowledgebase_*`, `datapack_*`, `project_*`). Cloud-only `selflearning_*` tools are not exposed locally, so deterministic replay and verification are implemented directly over Meko's immutable artifacts, memories, and conversation traces.
- `datapack_list` and `datapack_create` enforce a valid `conversation_id` at runtime (`conversation_id_required`), and `conversation_create` enforces `agent_id` ownership per `session_id`.
- `conversation_get` enforces `agent_id` ownership (`agent_id_mismatch` if another agent queries it directly); `AuditReplayAgent` discovers each conversation's owning `agent_id` via `conversation_list` and reconstructs multi-agent traces cleanly.
- Promoted memories (`memory_promote`) move into the datapack's shared knowledge layer and are returned in `context_search.results.knowledge_base` with hybrid `rerank_score` (from local `ms-marco-MiniLM-L-6-v2`) and `metadata_filters.memory_id`.

## Documentation & Evidence

- Architecture & dataflow: [docs/architecture.md](docs/architecture.md)
- Live verification logs, SHA-256 hashes, restart & fault evidence: [docs/verification-evidence.md](docs/verification-evidence.md)
- Captured local Meko 1.20261210.0 MCP tool schemas: [docs/meko-local-mcp-tools.json](docs/meko-local-mcp-tools.json)
- Initial real Meko persistence spike script: [scripts/spike_meko_mcp.py](scripts/spike_meko_mcp.py)

> **Submission Cutoff Reminder**: The official HackerEarth ContextCon page (last published Dec 11, 2026) lists submissions due **Jan 17, 2027 at 11:59 PM PT** (demo video under 5 minutes, public repo, documentation). Confirm the practical submission form cutoff in the HackerEarth portal before finalizing submission.
