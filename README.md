# Exception Replay

**ContextCon Hackathon · Primary Theme: Best Auditability (and Best Use of Shared Memory)**

Exception Replay shows parts retailers which supplier exception an agent applied to each return. When a supplier narrows, expands, or revokes an exception, auditors can replay affected decisions. The original decisions and their SHA-256 evidence remain available for review.

All data is synthetic (ordinary replacement parts: bearings, valves, belts, ceramic fuses). There are **no real returns, no customer PII, no ERP writes, and no financial transfers**.


## Judge preview

[Watch the 4:39 demo](https://gautambytes.github.io/contextcon-exception-replay/watch.html)

[Interactive preview (read-only capture of a real run)](https://gautambytes.github.io/contextcon-exception-replay/). Start with the fee change from 0% to 15%, then select **Shared learning: waiver to review hold**. The preview includes 15 synthetic returns, the original and superseding bulletin versions, and the audit report produced by the live run.

For a live demo with Meko only, install the local Meko binary using [step 1](#step-1-download--checksum-verify-official-local-meko-isolated-to-meko-runtime). From the repo root, run:

```sh
PYTHONPATH=src python3 -m exception_replay.cli --datapack exception-replay-judge --data-dir .meko-data/judge-preview run-demo --reset --meko-port 7798 --no-yugabyte && \
  env -u YUGABYTE_YSQLSH PYTHONPATH=src python3 -m exception_replay.cli --datapack exception-replay-judge --data-dir .meko-data/judge-preview serve-ui --meko-port 7798 --port 8787
```

Open [the local console](http://127.0.0.1:8787).

---

## Architecture & Honest Platform Separation

1. **Meko shared context and immutable evidence** (`127.0.0.1:7791/mcp`)
   - Uses official Apache 2.0 local Meko (`yugabyte/meko` `1.20261210.0`) with isolated `--data-dir` (`.meko-data/`), running SQLite 3.53.4 + `sqlite-vec` v0.1.9 + local `Xenova/all-MiniLM-L6-v2` embeddings + `Xenova/ms-marco-MiniLM-L-6-v2` reranker. *(We do not equate local Meko's SQLite store with YugabyteDB; Meko Cloud runs on YugabyteDB and exposes cloud-only `amp_*` tools.)*
   - Four **independently started MCP agents** (separate sessions, separate `agent_id`s, separate Meko conversations, zero hidden local JSON database) share one datapack (`exception-replay-ops`):
     * `supplier-policy-steward`: Indexes `policies/base-returns-policy.md` and **versioned supplier bulletins** (`upload-bulletin`) into Meko's Knowledge Base (`knowledgebase_upload_file`) + immutable SHA-256 artifacts (`artifact_put`), binding the real KB `document_id` and activating a bulletin version **only after indexing reaches `completed`**. Writes canonical immutable exception revisions and **bulletin-backed intake alias learnings** (`IntakeAliasMapping`), verifying via `knowledgebase_search` that the supporting clause comes from the active bound document, appears verbatim in the SHA-256 artifact, and **affirmatively supports** the exact supplier and SKU mapping (rejecting bulletins that prohibit, contradict, or leave the mapping unclear, while still allowing a clear mapping when the same bulletin separately excludes a different SKU) before calling `memory_promote`.
     * `returns-intake-agent`: Records synthetic replacement-part returns as immutable Meko artifacts and traces. Each return gets a stable `decision_id`, including returns with warehouse notes that lack supplier and part IDs.
     * `returns-evaluator-agent`: Independently opens a fresh MCP session, retrieves live approved intake learnings (`context_search`, `memory_search`, verified `promoted_memories`) to interpret raw intake phrases (never bypassing typed scope/part/lot policy), then retrieves exception revisions and runs the **deterministic typed policy engine** (`src/exception_replay/policy.py`).
     * `audit-replay-agent`: Reconstructs full cross-agent Meko traces (`conversation_list` + per-owner `conversation_get` + SHA-256 `artifact_get` across steward, intake, evaluator, learning, replay, and reconciliation), replays historical decisions against effective policy while preserving `v1` artifacts untouched, records attributable operator reconciliation evidence, and stores a plain-English Markdown Audit Report back in Meko.
2. **Official Local YugabyteDB YSQL (Optional Parameterized Operational Index, Selective Replay & Checkpointing)**:
   - Connects over loopback to a local open-source YugabyteDB YSQL cluster (verified on native macOS ARM `PostgreSQL 15.12-YB-2026.1.3.2-b0` via `ysqlsh`, zero cloud account) using configurable env vars (`YUGABYTE_YSQLSH`, `YUGABYTE_HOST`, `YUGABYTE_PORT`, `YUGABYTE_SCHEMA`).
   - Uses **100% parameterized YSQL** (`PREPARE`/`EXECUTE` with JSONB parameters) across `exception_revisions_idx`, `decisions_idx`, `replay_outcomes_idx`, `replay_jobs`, and `replay_job_items`:
     * **Selective replay candidate selection** (`yb-replay`) covering previously matched decisions, previously denied/held decisions newly eligible under `(supplier_id, sku)` (catching `DEC-RET-0013` on `v3` expansion), and unresolved raw-intake holds. The command falls back to full replay when it cannot establish the scope or confirm that the index is complete.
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

**Full Meko and local YugabyteDB YSQL mode.** Start an isolated cluster using the [YugabyteDB macOS quickstart](https://docs.yugabyte.com/stable/quick-start/macos/). In the local test, the cluster took about 90 seconds to start. Run the demo once `ysqlsh -c "SELECT version();"` succeeds.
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

# Index & activate a supplier bulletin in Meko KB + immutable SHA-256 artifact:
PYTHONPATH=src python3 -m exception_replay.cli upload-bulletin \
  --bulletin-id SUP-XREF-NB-4402 --version 1 \
  --supplier-id SUP-NORTHBAY --supplier-name "NorthBay Precision Components" --sku BRG-4402-SEAL \
  --title "NorthBay 4402 Nitrile Lip Cross-Reference v1" \
  --body '# Supplier Bulletin SUP-XREF-NB-4402 v1\n\nNorthBay Precision Components (SUP-NORTHBAY) confirms "NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL.'

# Preview & verify the exact supporting clause in Meko KB (diagnostic score; deterministic document/SHA/part checks):
PYTHONPATH=src python3 -m exception_replay.cli preview-evidence \
  --bulletin-id SUP-XREF-NB-4402 --version 1 \
  --source-phrase "NorthBay 4402 nitrile lip bearing" \
  --canonical-supplier-id SUP-NORTHBAY --canonical-sku BRG-4402-SEAL

# Approve & promote a bulletin-backed intake learning (rejects made-up/superseded/unrelated references):
PYTHONPATH=src python3 -m exception_replay.cli record-learning \
  --mapping-id MAP-NB-4402-WH01 --source-phrase "NorthBay 4402 nitrile lip bearing" \
  --canonical-supplier-id SUP-NORTHBAY --canonical-sku BRG-4402-SEAL \
  --bulletin-id SUP-XREF-NB-4402 --bulletin-version 1 --reason "Verified against Meko KB bulletin v1"

# Reproducible baseline 50-case synthetic evaluation (live Meko A/B/C + offline deterministic-guards check with retrieval bypassed):
PYTHONPATH=src python3 -m exception_replay.cli eval-abc

# Standalone baseline offline deterministic-guards ablation (<1s, retrieval gate bypassed):
PYTHONPATH=src python3 -m exception_replay.cli eval-abc --offline-only

# Fail-closed Meko dependency failure proof:
PYTHONPATH=src python3 -m exception_replay.cli test-fault --decision-id DEC-RET-FAULT-01 --closed-port 17799

# Hardened live Operator UI (http://127.0.0.1:8787, same-origin JSON writes, survives browser reload;
# deep ink-blue returns stage + warm ivory supplier bulletin viewer;
# note: the browser Replay button runs full replay, while YugabyteDB selective replay/resume runs via CLI `yb-replay`):
PYTHONPATH=src python3 -m exception_replay.cli serve-ui --port 8787

# Full automated test suite (17 tests: policy, governed learning, affirmative bulletin KB verification & supersession, offline ablation, live Meko, UI hardening, selective YSQL replay, frozen-evidence crash/resume & reconciliation):
PYTHONPATH=src python3 -m unittest tests/test_exception_replay.py -v
```

---

## Bulletin-Backed Governed Learning & Baseline 50-Case Synthetic Evaluation

When a warehouse return note uses unfamiliar supplier/part wording, intake records an explicit `HOLD_FOR_REVIEW` preserving the raw text. Every new learning approval through either the UI or CLI now requires a **verified Meko Knowledge Base supplier bulletin**:
1. The steward indexes the supplier bulletin in Meko KB (`knowledgebase_upload_file`) and stores its original bytes as an immutable SHA-256 artifact (`artifact_put`), activating the version **only after indexing reaches `completed`** and binding `(bulletin_id, version, document_id, artifact_sha256)`.
2. Before calling `memory_promote`, the app retrieves the source clause with Meko's `knowledgebase_search`. It checks the active `document_id`, compares the clause with the SHA-256-verified original, and requires an explicit mapping from the exact warehouse phrase to the exact SKU. References to a different part, conditional or prohibited mappings, mismatched hashes, and conflicting versions go to review. A correct clause can separately exclude another SKU.
3. A fresh session can use the shared mapping and its active bulletin to resolve a differently worded return. When a newer bulletin takes effect, new evaluations and replays hold the affected returns for review (`backing_bulletin_superseded`). The original decision, clause, and SHA-256 hash remain available across Meko restarts. YugabyteDB checkpoints retain `frozen_bulletin_shas` alongside the rules and mappings used by an interrupted replay.

**Synthetic baseline evaluation.** The 50-case baseline predates bulletin verification. Meko stores approved mappings, their approval records, and the evidence that each agent used. The offline comparison passes the same approved mappings directly to the deterministic checks (`eval-abc --offline-only`). Both runs match **`49/50`** expected outcomes and miss `EVAL-020`.

Reproducible baseline evaluation (`eval-abc`, [docs/eval-abc-results.json](docs/eval-abc-results.json)) over **50 held-out synthetic cases** (strictly separated from 6 seed holds with zero held-out tuning):

| Arm | Exact Outcome Match | Correct Assisted Resolutions | Unnecessary Holds | False Approvals *(on curated negatives)* | Total Manual Holds | Est. Reviewer Time *(assumption: 3.5 min/hold)* |
|---|---:|---:|---:|---:|---:|---:|
| **A**: Normalized exact lookup (same approved facts) | `26/50` | `2/26` | `24/26` | `0/30` | `48/50` | `168.0 min` |
| **B**: Current workflow with learned mappings disabled | `24/50` | `0/26` | `26/26` | `0/30` | `50/50` | `175.0 min` |
| **C**: Full Meko workflow (governed shared learning enabled) | `49/50` | `25/26` | `1/26` | `0/30` | `25/50` | `87.5 min` |
| **Offline check**: Approved mappings offered directly to the same deterministic guards (Meko retrieval gate bypassed) | `49/50` | `25/26` | `1/26` | `0/30` | `25/50` | `87.5 min` |

*Scope & caveats*:
- **`0/30` false approvals** is the observed result on the **30 curated synthetic negative cases** (near-matches, cross-supplier collisions, ambiguous/missing evidence, expired/revoked/draft/conflicting mappings), not a universal guarantee on arbitrary unseen text.
- **`3.5 minutes per hold`** is a documented **synthetic assumption** for manual triage effort, not a measured warehouse time study.
- **Sole miss (`EVAL-020`)**: Both Arm C and the offline deterministic-guards check conservatively held `"ValveCraft 8810 brass check valve surplus stock return"` because the `"surplus"` cross-supplier entity guard triggered instead of returning `STANDARD_POLICY_RETURN` (retained intentionally without tuning on the held-out set).

---

## Core Policy, Identity & Replay Trust-Boundary Guarantees
- **Verified promotion + approver metadata**: An `approved` revision or learning mapping only takes effect when Meko's `promoted_memories` store confirms promotion and valid `approved_by` / `approved_at` (plus `supplier_evidence_ref` for learnings) exist. Incomplete/partial publications fail closed (`HOLD_FOR_REVIEW`).
- **Effective-date precedence & no revocation fallback**: Pre-effective future revisions (`effective_from > evaluated_at`) never hide a currently active `v1`; effective `revoked` revisions retire older approvals permanently without fallback.
- **Contradictory duplicate revisions**: Conflicting artifacts sharing the same `(exception_id, revision)` deterministically trigger `HOLD_FOR_REVIEW`.
- **Ambiguous parts & conflicting intake identity regressions**: Separate unit regressions verify that intakes naming multiple part numbers (e.g., `"NB sealed 4402 or 4403 nitrile bearing"` or `"Possibly part 4403"` alongside an exact `raw_part_text`) or supplying structured `supplier_id`/`sku` that contradicts a learned mapping fail closed without overwriting intake identity in both semantic and exact-lookup modes.
- **Wrong-workspace resume & strict replay completion regressions**: Separate YugabyteDB integration regressions verify that attempting to resume a checkpointed replay job from a different datapack is rejected without mutating job state, and `mark_replay_job_completed` refuses to mark a job `COMPLETED` while any frozen candidate remains unacknowledged or lacks Meko replay evidence.
- **Consistent replay timing & path distinction**: Replay evaluates immutable original intake inputs against policy effective at the replay timestamp (preserving `v1` artifacts byte-for-byte). In the current build, the browser **Replay** button runs full replay (`AuditReplayAgent.replay_decisions`), while YugabyteDB selective replay, interruption checkpointing, and resume run via CLI `yb-replay` (`--resume-job-id`).
- **Hardened local Operator UI**: Browser writes enforce `Content-Type: application/json`, loopback same-origin (`Host`, `Origin`/`Referer`, `Sec-Fetch-Site`), strict ID/date/quantity validation, and delegated `data-*` click listeners (zero inline `onclick` interpolation).

## Documentation & Evidence
- Architecture & dataflow: [docs/architecture.md](docs/architecture.md)
- Live verification evidence (Meko + YugabyteDB YSQL + 50-case A/B/C eval + selective replay + crash/resume + browser checks): [docs/verification-evidence.md](docs/verification-evidence.md)
- Full 50-case held-out A/B/C evaluation output: [docs/eval-abc-results.json](docs/eval-abc-results.json)
- Captured local Meko 1.20261210.0 MCP tool schemas: [docs/meko-local-mcp-tools.json](docs/meko-local-mcp-tools.json)
- Initial real Meko persistence spike: [scripts/spike_meko_mcp.py](scripts/spike_meko_mcp.py)

> **Submission Cutoff Reminder**: The live HackerEarth ContextCon page (last published Dec 11, 2026) lists submissions due **Jan 17, 2027 at 11:59 PM PT** (demo video under 5 minutes, public repo, docs). Confirm the practical portal cutoff before submitting.
