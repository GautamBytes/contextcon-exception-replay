"""Optional official YugabyteDB YSQL operational index, selective replay & checkpoint store.

Uses real PostgreSQL/YSQL `PREPARE` / `EXECUTE` parameterized statements fed via base64-encoded
JSONB bindings (`convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb`) so ZERO
user or domain strings are ever interpolated into SQL.

Capabilities:
1. Durable relational index tables (`exception_revisions_idx`, `decisions_idx`, `replay_outcomes_idx`).
2. Sound selective replay candidate queries covering previously matched decisions, previously
   denied/held decisions matching `(supplier_id, sku)` (including newly eligible v3 recoveries
   like `DEC-RET-0013`), and unresolved raw-intake holds—with automatic fallback to full replay
   whenever scope or index completeness is uncertain.
3. Durable `replay_jobs` and `replay_job_items` checkpointing storing frozen rule/mapping SHA-256
   manifests and frozen candidate lists for idempotent crash/resume across the Meko-write / SQL-ack
   boundary.
4. Latest-state operator reconciliation (`reconcile_latest_followup`) linked to an immutable Meko
   reconciliation evidence artifact and idempotent on retry.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .meko_client import project_root

SCHEMA_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


class YugabyteIndexError(RuntimeError):
    """Raised when YugabyteDB YSQL index operations fail."""


@dataclass(frozen=True)
class YugabyteConfig:
    ysqlsh: str
    host: str = "127.0.0.1"
    port: int = 5433
    user: str = "yugabyte"
    database: str = "yugabyte"
    schema: str = "exception_replay"

    @classmethod
    def from_env(
        cls,
        *,
        ysqlsh: str | None = None,
        host: str | None = None,
        port: int | None = None,
        user: str | None = None,
        database: str | None = None,
        schema: str | None = None,
    ) -> "YugabyteConfig | None":
        resolved_bin = ysqlsh or os.environ.get("YUGABYTE_YSQLSH")
        if not resolved_bin:
            rt = project_root() / ".yugabyte-runtime"
            if rt.is_dir():
                for cand in sorted(rt.glob("yugabyte-*/bin/ysqlsh"), reverse=True):
                    if cand.is_file():
                        resolved_bin = str(cand)
                        break
        if not resolved_bin:
            resolved_bin = shutil.which("ysqlsh")
        if not resolved_bin or not Path(resolved_bin).is_file():
            return None
        sc = (schema or os.environ.get("YUGABYTE_SCHEMA") or "exception_replay").strip().lower()
        if not SCHEMA_NAME_RE.match(sc):
            raise YugabyteIndexError(f"Invalid YugabyteDB schema identifier: '{sc}'")
        return cls(
            ysqlsh=resolved_bin,
            host=host or os.environ.get("YUGABYTE_HOST") or "127.0.0.1",
            port=int(port or os.environ.get("YUGABYTE_PORT") or 5433),
            user=user or os.environ.get("YUGABYTE_USER") or "yugabyte",
            database=database or os.environ.get("YUGABYTE_DB") or "yugabyte",
            schema=sc,
        )


def _b64_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


class YugabyteOperationalIndex:
    """Parameterized YugabyteDB YSQL operational index & durable replay checkpoint store."""

    def __init__(self, config: YugabyteConfig) -> None:
        if not SCHEMA_NAME_RE.match(config.schema):
            raise YugabyteIndexError(f"Invalid schema name: {config.schema}")
        self.config = config

    def _run_sql(
        self,
        sql: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 25.0,
    ) -> str:
        cmd = [
            self.config.ysqlsh,
            "-h",
            self.config.host,
            "-p",
            str(self.config.port),
            "-U",
            self.config.user,
            "-d",
            self.config.database,
            "-X",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
            "-tA",
        ]
        # Pass structured parameters as base64-encoded JSON via libpq -v binding (zero SQL interpolation).
        # Avoid ARG_MAX issues for very large payloads by writing a psql \set only from base64 ASCII if needed.
        stdin_prefix = ""
        if params is not None:
            b64 = _b64_json(params)
            if len(b64) < 32768:
                cmd.extend(["-v", f"payload_b64={b64}"])
            else:
                stdin_prefix = f"\\set payload_b64 '{b64}'\n"
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_prefix + sql,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except Exception as exc:
            raise YugabyteIndexError(
                f"Failed executing ysqlsh against {self.config.host}:{self.config.port}: {exc}"
            ) from exc
        if proc.returncode != 0:
            raise YugabyteIndexError(
                f"YSQL error (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:500]}"
            )
        return proc.stdout.strip()

    def _exec_prepared(self, body_sql: str, params: dict[str, Any], *, timeout: float = 25.0) -> str:
        """Execute a real PostgreSQL/YSQL PREPARE/EXECUTE statement with a single JSONB parameter $1."""
        script = (
            f"PREPARE yb_stmt (jsonb) AS {body_sql};\n"
            "EXECUTE yb_stmt(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);\n"
            "DEALLOCATE yb_stmt;\n"
        )
        return self._run_sql(script, params=params, timeout=timeout)

    def _query_json_rows(self, select_sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        wrapped = f"SELECT COALESCE(json_agg(t), '[]'::json)::text FROM ({select_sql}) AS t"
        out = self._exec_prepared(wrapped, params)
        if not out:
            return []
        return json.loads(out)

    def wait_until_ready(self, timeout_seconds: float = 10.0) -> str:
        """Wait for an actual successful SQL query (`SELECT version()`), not just launcher status."""
        deadline = time.time() + timeout_seconds
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                ver = self._run_sql("SELECT version();", timeout=5.0)
                if ver:
                    return ver.splitlines()[-1].strip()
            except YugabyteIndexError as exc:
                last_err = exc
            time.sleep(0.5)
        raise YugabyteIndexError(
            f"YugabyteDB YSQL not ready at {self.config.host}:{self.config.port}: {last_err}"
        )

    def ensure_schema(self) -> None:
        sc = self.config.schema
        ddl = f"""
        CREATE SCHEMA IF NOT EXISTS {sc};

        CREATE TABLE IF NOT EXISTS {sc}.exception_revisions_idx (
            datapack_id TEXT NOT NULL,
            exception_id TEXT NOT NULL,
            revision INT NOT NULL,
            meko_artifact_sha256 TEXT NOT NULL,
            supplier_id TEXT NOT NULL,
            sku TEXT NOT NULL,
            approval_status TEXT NOT NULL,
            promoted BOOLEAN NOT NULL,
            approved_by TEXT,
            effective_from TEXT,
            effective_until TEXT,
            lot_scope JSONB NOT NULL,
            meko_memory_id TEXT,
            meko_conversation_id TEXT,
            indexed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (datapack_id, exception_id, revision, meko_artifact_sha256)
        );

        CREATE TABLE IF NOT EXISTS {sc}.decisions_idx (
            datapack_id TEXT NOT NULL,
            decision_id TEXT NOT NULL,
            run_label TEXT NOT NULL,
            request_id TEXT NOT NULL,
            supplier_id TEXT NOT NULL,
            sku TEXT NOT NULL,
            lot_code TEXT NOT NULL,
            raw_intake_text TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL,
            restocking_fee_pct INT NOT NULL,
            reason_code TEXT NOT NULL,
            applied_exception_id TEXT,
            applied_revision INT,
            applied_artifact_sha256 TEXT,
            meko_artifact_sha256 TEXT NOT NULL,
            meko_memory_id TEXT,
            meko_conversation_id TEXT,
            evaluated_at TEXT,
            indexed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (datapack_id, decision_id, run_label)
        );

        ALTER TABLE {sc}.decisions_idx
            ADD COLUMN IF NOT EXISTS raw_intake_text TEXT NOT NULL DEFAULT '';

        CREATE INDEX IF NOT EXISTS idx_decisions_applied_rule
            ON {sc}.decisions_idx (datapack_id, applied_exception_id, applied_revision);

        CREATE INDEX IF NOT EXISTS idx_decisions_supplier_sku
            ON {sc}.decisions_idx (datapack_id, supplier_id, sku);

        CREATE TABLE IF NOT EXISTS {sc}.replay_outcomes_idx (
            datapack_id TEXT NOT NULL,
            replay_batch_id TEXT NOT NULL,
            decision_id TEXT NOT NULL,
            before_outcome TEXT NOT NULL,
            after_outcome TEXT NOT NULL,
            delta_status TEXT NOT NULL,
            impacted BOOLEAN NOT NULL,
            stale_evidence BOOLEAN NOT NULL,
            restocking_fee_delta_pct INT NOT NULL,
            reconciliation_state TEXT NOT NULL,
            reconciliation_note TEXT,
            reconciled_by TEXT,
            meko_reconciliation_sha256 TEXT,
            meko_reconciliation_conversation_id TEXT,
            meko_before_sha256 TEXT,
            meko_replay_sha256 TEXT NOT NULL,
            meko_replay_conversation_id TEXT,
            replayed_at TEXT,
            indexed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (datapack_id, replay_batch_id, decision_id)
        );

        ALTER TABLE {sc}.replay_outcomes_idx
            ADD COLUMN IF NOT EXISTS reconciled_by TEXT;
        ALTER TABLE {sc}.replay_outcomes_idx
            ADD COLUMN IF NOT EXISTS meko_reconciliation_sha256 TEXT;
        ALTER TABLE {sc}.replay_outcomes_idx
            ADD COLUMN IF NOT EXISTS meko_reconciliation_conversation_id TEXT;

        CREATE TABLE IF NOT EXISTS {sc}.replay_jobs (
            job_id TEXT PRIMARY KEY,
            datapack_id TEXT NOT NULL,
            scope_mode TEXT NOT NULL,
            target_exception_id TEXT,
            target_supplier_id TEXT,
            target_sku TEXT,
            reason TEXT NOT NULL,
            frozen_replayed_at TEXT NOT NULL,
            frozen_rule_shas JSONB NOT NULL,
            frozen_mapping_shas JSONB NOT NULL,
            frozen_bulletin_shas JSONB NOT NULL DEFAULT '[]'::jsonb,
            frozen_candidate_ids JSONB NOT NULL,
            status TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        ALTER TABLE {sc}.replay_jobs
            ADD COLUMN IF NOT EXISTS frozen_bulletin_shas JSONB NOT NULL DEFAULT '[]'::jsonb;

        CREATE TABLE IF NOT EXISTS {sc}.replay_job_items (
            job_id TEXT NOT NULL,
            decision_id TEXT NOT NULL,
            datapack_id TEXT NOT NULL,
            status TEXT NOT NULL,
            meko_replay_sha256 TEXT,
            meko_conversation_id TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (job_id, decision_id)
        );
        """
        self._run_sql(ddl, timeout=30.0)

    def reset_datapack(self, datapack_id: str) -> None:
        sc = self.config.schema
        self.ensure_schema()
        script = f"""
        BEGIN;
        PREPARE d1 (jsonb) AS DELETE FROM {sc}.replay_job_items WHERE datapack_id = $1->>'datapack_id';
        PREPARE d2 (jsonb) AS DELETE FROM {sc}.replay_jobs WHERE datapack_id = $1->>'datapack_id';
        PREPARE d3 (jsonb) AS DELETE FROM {sc}.replay_outcomes_idx WHERE datapack_id = $1->>'datapack_id';
        PREPARE d4 (jsonb) AS DELETE FROM {sc}.decisions_idx WHERE datapack_id = $1->>'datapack_id';
        PREPARE d5 (jsonb) AS DELETE FROM {sc}.exception_revisions_idx WHERE datapack_id = $1->>'datapack_id';
        EXECUTE d1(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE d2(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE d3(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE d4(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE d5(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        DEALLOCATE ALL;
        COMMIT;
        """
        self._run_sql(script, params={"datapack_id": datapack_id})

    def sync_from_meko_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Idempotently project live Meko records into YSQL using parameterized JSONB batch upserts."""
        self.ensure_schema()
        sc = self.config.schema
        dp_id = str(snapshot["datapack_id"])

        rev_rows = [
            {
                "datapack_id": dp_id,
                "exception_id": r["exception_id"],
                "revision": int(r["revision"]),
                "meko_artifact_sha256": r["artifact_sha256"],
                "supplier_id": r["supplier_id"],
                "sku": r["sku"],
                "approval_status": r["approval_status"],
                "promoted": bool(r.get("promoted", False)),
                "approved_by": r.get("approved_by"),
                "effective_from": r.get("effective_from"),
                "effective_until": r.get("effective_until"),
                "lot_scope": r.get("lot_scope") or [],
                "meko_memory_id": r.get("memory_id"),
                "meko_conversation_id": r.get("conversation_id"),
            }
            for r in (snapshot.get("revisions") or [])
        ]

        dec_rows = []
        for d in snapshot.get("decisions") or []:
            req = d.get("request") or {}
            raw_req = d.get("raw_request") or req
            app = d.get("applied_exception") or {}
            dec_rows.append(
                {
                    "datapack_id": dp_id,
                    "decision_id": d["decision_id"],
                    "run_label": d.get("run_label") or "default",
                    "request_id": req.get("request_id") or "",
                    "supplier_id": req.get("supplier_id") or "",
                    "sku": req.get("sku") or "",
                    "lot_code": req.get("lot_code") or "",
                    "raw_intake_text": raw_req.get("raw_intake_text") or req.get("intake_notes") or "",
                    "outcome": d["outcome"],
                    "restocking_fee_pct": int(d.get("restocking_fee_pct", 15)),
                    "reason_code": d.get("reason_code") or "",
                    "applied_exception_id": app.get("exception_id"),
                    "applied_revision": int(app["revision"]) if app.get("revision") is not None else None,
                    "applied_artifact_sha256": app.get("artifact_sha256"),
                    "meko_artifact_sha256": d["decision_artifact_sha256"],
                    "meko_memory_id": d.get("decision_memory_id"),
                    "meko_conversation_id": d.get("evaluator_conversation_id"),
                    "evaluated_at": d.get("evaluated_at"),
                }
            )

        rep_rows = []
        for rep in snapshot.get("replays") or []:
            before = rep.get("before") or {}
            after = rep.get("after") or {}
            impacted = bool(rep.get("impacted", False))
            rep_rows.append(
                {
                    "datapack_id": dp_id,
                    "replay_batch_id": rep["replay_batch_id"],
                    "decision_id": rep["decision_id"],
                    "before_outcome": before.get("outcome") or "",
                    "after_outcome": after.get("outcome") or "",
                    "delta_status": rep.get("delta_status") or "",
                    "impacted": impacted,
                    "stale_evidence": bool(rep.get("stale_evidence_detected", False)),
                    "restocking_fee_delta_pct": int(rep.get("restocking_fee_delta_pct", 0)),
                    "reconciliation_state": "OPS_FOLLOWUP_REQUIRED" if impacted else "RECONCILED_NO_ACTION",
                    "meko_before_sha256": before.get("decision_artifact_sha256"),
                    "meko_replay_sha256": rep.get("replay_artifact_sha256") or "",
                    "meko_replay_conversation_id": rep.get("replay_conversation_id"),
                    "replayed_at": rep.get("replayed_at"),
                }
            )

        script = f"""
        BEGIN;
        PREPARE p_rev (jsonb) AS
          INSERT INTO {sc}.exception_revisions_idx (
              datapack_id, exception_id, revision, meko_artifact_sha256,
              supplier_id, sku, approval_status, promoted, approved_by,
              effective_from, effective_until, lot_scope,
              meko_memory_id, meko_conversation_id
          )
          SELECT
              x->>'datapack_id', x->>'exception_id', (x->>'revision')::int, x->>'meko_artifact_sha256',
              x->>'supplier_id', x->>'sku', x->>'approval_status', (x->>'promoted')::boolean,
              x->>'approved_by', x->>'effective_from', x->>'effective_until', COALESCE(x->'lot_scope', '[]'::jsonb),
              x->>'meko_memory_id', x->>'meko_conversation_id'
          FROM jsonb_array_elements($1->'revisions') AS x
          ON CONFLICT (datapack_id, exception_id, revision, meko_artifact_sha256)
          DO UPDATE SET
              approval_status = EXCLUDED.approval_status,
              promoted = EXCLUDED.promoted,
              indexed_at = now();

        PREPARE p_dec (jsonb) AS
          INSERT INTO {sc}.decisions_idx (
              datapack_id, decision_id, run_label, request_id,
              supplier_id, sku, lot_code, raw_intake_text,
              outcome, restocking_fee_pct, reason_code,
              applied_exception_id, applied_revision, applied_artifact_sha256,
              meko_artifact_sha256, meko_memory_id, meko_conversation_id, evaluated_at
          )
          SELECT
              x->>'datapack_id', x->>'decision_id', x->>'run_label', x->>'request_id',
              x->>'supplier_id', x->>'sku', x->>'lot_code', COALESCE(x->>'raw_intake_text', ''),
              x->>'outcome', (x->>'restocking_fee_pct')::int, x->>'reason_code',
              x->>'applied_exception_id',
              CASE WHEN x->>'applied_revision' IS NULL THEN NULL ELSE (x->>'applied_revision')::int END,
              x->>'applied_artifact_sha256',
              x->>'meko_artifact_sha256', x->>'meko_memory_id', x->>'meko_conversation_id', x->>'evaluated_at'
          FROM jsonb_array_elements($1->'decisions') AS x
          ON CONFLICT (datapack_id, decision_id, run_label)
          DO UPDATE SET
              outcome = EXCLUDED.outcome,
              raw_intake_text = EXCLUDED.raw_intake_text,
              meko_artifact_sha256 = EXCLUDED.meko_artifact_sha256,
              indexed_at = now();

        PREPARE p_rep (jsonb) AS
          INSERT INTO {sc}.replay_outcomes_idx (
              datapack_id, replay_batch_id, decision_id,
              before_outcome, after_outcome, delta_status,
              impacted, stale_evidence, restocking_fee_delta_pct,
              reconciliation_state, meko_before_sha256, meko_replay_sha256,
              meko_replay_conversation_id, replayed_at
          )
          SELECT
              x->>'datapack_id', x->>'replay_batch_id', x->>'decision_id',
              x->>'before_outcome', x->>'after_outcome', x->>'delta_status',
              (x->>'impacted')::boolean, (x->>'stale_evidence')::boolean,
              (x->>'restocking_fee_delta_pct')::int, x->>'reconciliation_state',
              x->>'meko_before_sha256', x->>'meko_replay_sha256',
              x->>'meko_replay_conversation_id', x->>'replayed_at'
          FROM jsonb_array_elements($1->'replays') AS x
          ON CONFLICT (datapack_id, replay_batch_id, decision_id)
          DO UPDATE SET
              delta_status = EXCLUDED.delta_status,
              meko_replay_sha256 = EXCLUDED.meko_replay_sha256,
              indexed_at = now();

        EXECUTE p_rev(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE p_dec(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE p_rep(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        DEALLOCATE ALL;
        COMMIT;
        """
        self._run_sql(
            script,
            params={"revisions": rev_rows, "decisions": dec_rows, "replays": rep_rows},
            timeout=30.0,
        )
        return self.summary(dp_id)

    def upsert_single_replay_outcome(self, datapack_id: str, rep: dict[str, Any]) -> None:
        """Persist one replay outcome row and acknowledge its replay_job_items checkpoint atomically."""
        sc = self.config.schema
        before = rep.get("before") or {}
        after = rep.get("after") or {}
        impacted = bool(rep.get("impacted", False))
        params = {
            "datapack_id": datapack_id,
            "replay_batch_id": rep["replay_batch_id"],
            "decision_id": rep["decision_id"],
            "before_outcome": before.get("outcome") or "",
            "after_outcome": after.get("outcome") or "",
            "delta_status": rep.get("delta_status") or "",
            "impacted": impacted,
            "stale_evidence": bool(rep.get("stale_evidence_detected", False)),
            "restocking_fee_delta_pct": int(rep.get("restocking_fee_delta_pct", 0)),
            "reconciliation_state": "OPS_FOLLOWUP_REQUIRED" if impacted else "RECONCILED_NO_ACTION",
            "meko_before_sha256": before.get("decision_artifact_sha256"),
            "meko_replay_sha256": rep.get("replay_artifact_sha256") or "",
            "meko_replay_conversation_id": rep.get("replay_conversation_id"),
            "replayed_at": rep.get("replayed_at"),
        }
        script = f"""
        BEGIN;
        PREPARE u_rep (jsonb) AS
          INSERT INTO {sc}.replay_outcomes_idx (
              datapack_id, replay_batch_id, decision_id,
              before_outcome, after_outcome, delta_status,
              impacted, stale_evidence, restocking_fee_delta_pct,
              reconciliation_state, meko_before_sha256, meko_replay_sha256,
              meko_replay_conversation_id, replayed_at
          )
          SELECT $1->>'datapack_id', $1->>'replay_batch_id', $1->>'decision_id',
                 $1->>'before_outcome', $1->>'after_outcome', $1->>'delta_status',
                 ($1->>'impacted')::boolean, ($1->>'stale_evidence')::boolean,
                 ($1->>'restocking_fee_delta_pct')::int, $1->>'reconciliation_state',
                 $1->>'meko_before_sha256', $1->>'meko_replay_sha256',
                 $1->>'meko_replay_conversation_id', $1->>'replayed_at'
          FROM {sc}.replay_job_items AS item
          WHERE item.job_id = $1->>'replay_batch_id'
            AND item.decision_id = $1->>'decision_id'
            AND item.datapack_id = $1->>'datapack_id'
          ON CONFLICT (datapack_id, replay_batch_id, decision_id)
          DO UPDATE SET
              delta_status = EXCLUDED.delta_status,
              meko_replay_sha256 = EXCLUDED.meko_replay_sha256,
              indexed_at = now();

        PREPARE u_item (jsonb) AS
          UPDATE {sc}.replay_job_items
          SET status = 'COMPLETED',
              meko_replay_sha256 = $1->>'meko_replay_sha256',
              meko_conversation_id = $1->>'meko_replay_conversation_id',
              updated_at = now()
          WHERE job_id = $1->>'replay_batch_id'
            AND decision_id = $1->>'decision_id'
            AND datapack_id = $1->>'datapack_id';

        EXECUTE u_rep(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE u_item(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        DEALLOCATE ALL;
        COMMIT;
        """
        self._run_sql(script, params=params)

    def select_replay_candidates(
        self,
        datapack_id: str,
        *,
        exception_id: str | None = None,
        supplier_id: str | None = None,
        sku: str | None = None,
        expected_decision_count: int | None = None,
    ) -> dict[str, Any]:
        """Select replay candidate decision_ids via parameterized YSQL.

        Includes:
        1. Previously matched decisions (`applied_exception_id = $exception_id`),
        2. Previously denied or held decisions matching `(supplier_id, sku)` (catching
           newly in-scope v3 recoveries like `DEC-RET-0013`),
        3. Unresolved raw-intake holds (`supplier_id = '' OR sku = ''`) that may newly resolve.

        Falls back automatically to `scope_mode='full_fallback'` if target scope is absent
        or if YSQL decision count does not match the live Meko decision count.
        """
        sc = self.config.schema
        self.ensure_schema()
        all_rows = self._query_json_rows(
            f"""
            SELECT DISTINCT decision_id
            FROM {sc}.decisions_idx
            WHERE datapack_id = $1->>'datapack_id'
            ORDER BY decision_id ASC
            """,
            {"datapack_id": datapack_id},
        )
        all_ids = [r["decision_id"] for r in all_rows]

        if expected_decision_count is not None and len(all_ids) < expected_decision_count:
            return {
                "scope_mode": "full_fallback",
                "fallback_reason": f"ysql_index_incomplete ({len(all_ids)} < {expected_decision_count})",
                "candidate_ids": None,
                "indexed_total": len(all_ids),
            }

        if not (exception_id and supplier_id and sku):
            return {
                "scope_mode": "full_fallback",
                "fallback_reason": "broad_or_uncertain_scope",
                "candidate_ids": all_ids,
                "indexed_total": len(all_ids),
            }

        sel_rows = self._query_json_rows(
            f"""
            SELECT DISTINCT decision_id
            FROM {sc}.decisions_idx
            WHERE datapack_id = $1->>'datapack_id'
              AND (
                  applied_exception_id = $1->>'exception_id'
                  OR (UPPER(supplier_id) = UPPER($1->>'supplier_id') AND UPPER(sku) = UPPER($1->>'sku'))
                  OR (
                      outcome = 'HOLD_FOR_REVIEW'
                      AND (
                          supplier_id = ''
                          OR sku = ''
                          OR UPPER(supplier_id) = UPPER($1->>'supplier_id')
                      )
                  )
              )
            ORDER BY decision_id ASC
            """,
            {
                "datapack_id": datapack_id,
                "exception_id": exception_id,
                "supplier_id": supplier_id,
                "sku": sku,
            },
        )
        sel_ids = [r["decision_id"] for r in sel_rows]
        return {
            "scope_mode": "selective_ysql",
            "fallback_reason": None,
            "candidate_ids": sel_ids,
            "indexed_total": len(all_ids),
            "skipped_count": max(0, len(all_ids) - len(sel_ids)),
        }

    def create_replay_job(
        self,
        *,
        job_id: str,
        datapack_id: str,
        scope_mode: str,
        target_exception_id: str | None,
        target_supplier_id: str | None,
        target_sku: str | None,
        reason: str,
        frozen_replayed_at: str,
        frozen_rule_shas: list[str],
        frozen_mapping_shas: list[str],
        frozen_candidate_ids: list[str],
        frozen_bulletin_shas: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist a durable replay job checkpoint with frozen rule/evidence SHAs and candidate IDs."""
        sc = self.config.schema
        self.ensure_schema()
        params = {
            "job_id": job_id,
            "datapack_id": datapack_id,
            "scope_mode": scope_mode,
            "target_exception_id": target_exception_id,
            "target_supplier_id": target_supplier_id,
            "target_sku": target_sku,
            "reason": reason,
            "frozen_replayed_at": frozen_replayed_at,
            "frozen_rule_shas": sorted(set(frozen_rule_shas)),
            "frozen_mapping_shas": sorted(set(frozen_mapping_shas)),
            "frozen_bulletin_shas": sorted(set(frozen_bulletin_shas or [])),
            "frozen_candidate_ids": list(frozen_candidate_ids),
            "items": [{"job_id": job_id, "decision_id": did, "datapack_id": datapack_id} for did in frozen_candidate_ids],
        }
        script = f"""
        BEGIN;
        PREPARE p_job (jsonb) AS
          INSERT INTO {sc}.replay_jobs (
              job_id, datapack_id, scope_mode,
              target_exception_id, target_supplier_id, target_sku,
              reason, frozen_replayed_at, frozen_rule_shas, frozen_mapping_shas,
              frozen_bulletin_shas, frozen_candidate_ids, status
          ) VALUES (
              $1->>'job_id', $1->>'datapack_id', $1->>'scope_mode',
              $1->>'target_exception_id', $1->>'target_supplier_id', $1->>'target_sku',
              $1->>'reason', $1->>'frozen_replayed_at',
              $1->'frozen_rule_shas', $1->'frozen_mapping_shas',
              $1->'frozen_bulletin_shas', $1->'frozen_candidate_ids', 'RUNNING'
          );

        PREPARE p_items (jsonb) AS
          INSERT INTO {sc}.replay_job_items (job_id, decision_id, datapack_id, status)
          SELECT x->>'job_id', x->>'decision_id', x->>'datapack_id', 'PENDING'
          FROM jsonb_array_elements($1->'items') AS x;

        EXECUTE p_job(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        EXECUTE p_items(convert_from(decode(:'payload_b64', 'base64'), 'UTF8')::jsonb);
        DEALLOCATE ALL;
        COMMIT;
        """
        self._run_sql(script, params=params)
        return self.get_replay_job(job_id) or {}

    def get_replay_job(self, job_id: str) -> dict[str, Any] | None:
        sc = self.config.schema
        self.ensure_schema()
        jobs = self._query_json_rows(
            f"""
            SELECT job_id, datapack_id, scope_mode, target_exception_id, target_supplier_id,
                   target_sku, reason, frozen_replayed_at, frozen_rule_shas, frozen_mapping_shas,
                   frozen_bulletin_shas, frozen_candidate_ids, status, created_at, updated_at
            FROM {sc}.replay_jobs
            WHERE job_id = $1->>'job_id'
            """,
            {"job_id": job_id},
        )
        if not jobs:
            return None
        items = self._query_json_rows(
            f"""
            SELECT decision_id, status, meko_replay_sha256, meko_conversation_id, updated_at
            FROM {sc}.replay_job_items
            WHERE job_id = $1->>'job_id'
            ORDER BY decision_id ASC
            """,
            {"job_id": job_id},
        )
        return {**jobs[0], "items": items}

    def mark_replay_job_completed(self, job_id: str, *, datapack_id: str) -> dict[str, Any]:
        sc = self.config.schema
        updated_job_id = self._exec_prepared(
            f"""
            UPDATE {sc}.replay_jobs AS job
            SET status = 'COMPLETED', updated_at = now()
            WHERE job.job_id = $1->>'job_id'
              AND job.datapack_id = $1->>'datapack_id'
              AND NOT EXISTS (
                  SELECT 1
                  FROM jsonb_array_elements_text(job.frozen_candidate_ids) AS frozen(decision_id)
                  LEFT JOIN {sc}.replay_job_items AS item
                    ON item.job_id = job.job_id
                   AND item.datapack_id = job.datapack_id
                   AND item.decision_id = frozen.decision_id
                  WHERE item.status IS DISTINCT FROM 'COMPLETED'
                     OR NULLIF(item.meko_replay_sha256, '') IS NULL
              )
            RETURNING job.job_id
            """,
            {"job_id": job_id, "datapack_id": datapack_id},
        )
        job = self.get_replay_job(job_id)
        if updated_job_id != job_id or not job or job["datapack_id"] != datapack_id:
            raise YugabyteIndexError(f"Replay job '{job_id}' has unacknowledged decisions or a different owner.")
        return job

    def query_affected_decisions(
        self,
        datapack_id: str,
        exception_id: str,
        *,
        below_revision: int,
    ) -> list[dict[str, Any]]:
        """Parameterized SQL query finding historical decisions citing an older revision."""
        sc = self.config.schema
        return self._query_json_rows(
            f"""
            SELECT decision_id, run_label, supplier_id, sku, lot_code, outcome,
                   applied_exception_id, applied_revision,
                   meko_artifact_sha256, meko_conversation_id
            FROM {sc}.decisions_idx
            WHERE datapack_id = $1->>'datapack_id'
              AND applied_exception_id = $1->>'exception_id'
              AND applied_revision < ($1->>'below_revision')::int
            ORDER BY decision_id
            """,
            {
                "datapack_id": datapack_id,
                "exception_id": exception_id,
                "below_revision": int(below_revision),
            },
        )

    def query_ops_followup_queue(self, datapack_id: str) -> list[dict[str, Any]]:
        """Return one latest actionable follow-up row per decision_id."""
        sc = self.config.schema
        return self._query_json_rows(
            f"""
            WITH latest_per_decision AS (
                SELECT DISTINCT ON (decision_id)
                    replay_batch_id, decision_id, before_outcome, after_outcome,
                    delta_status, impacted, restocking_fee_delta_pct,
                    reconciliation_state, reconciliation_note, reconciled_by,
                    meko_reconciliation_sha256, meko_reconciliation_conversation_id,
                    meko_before_sha256, meko_replay_sha256, replayed_at, indexed_at
                FROM {sc}.replay_outcomes_idx
                WHERE datapack_id = $1->>'datapack_id'
                ORDER BY decision_id ASC, replayed_at DESC, indexed_at DESC, replay_batch_id DESC
            )
            SELECT replay_batch_id, decision_id, before_outcome, after_outcome,
                   delta_status, restocking_fee_delta_pct, reconciliation_state,
                   reconciliation_note, reconciled_by,
                   meko_reconciliation_sha256, meko_reconciliation_conversation_id,
                   meko_before_sha256, meko_replay_sha256
            FROM latest_per_decision
            WHERE impacted = TRUE
              AND reconciliation_state = 'OPS_FOLLOWUP_REQUIRED'
            ORDER BY decision_id ASC
            """,
            {"datapack_id": datapack_id},
        )

    def get_latest_replay_state(self, datapack_id: str, decision_id: str) -> dict[str, Any] | None:
        sc = self.config.schema
        rows = self._query_json_rows(
            f"""
            SELECT replay_batch_id, decision_id, before_outcome, after_outcome,
                   delta_status, impacted, restocking_fee_delta_pct,
                   reconciliation_state, reconciliation_note, reconciled_by,
                   meko_reconciliation_sha256, meko_reconciliation_conversation_id,
                   meko_before_sha256, meko_replay_sha256, replayed_at
            FROM {sc}.replay_outcomes_idx
            WHERE datapack_id = $1->>'datapack_id'
              AND decision_id = $1->>'decision_id'
            ORDER BY replayed_at DESC, indexed_at DESC, replay_batch_id DESC
            LIMIT 1
            """,
            {"datapack_id": datapack_id, "decision_id": decision_id},
        )
        return rows[0] if rows else None

    def get_all_latest_replay_states(self, datapack_id: str) -> dict[str, dict[str, Any]]:
        sc = self.config.schema
        rows = self._query_json_rows(
            f"""
            SELECT DISTINCT ON (decision_id)
                replay_batch_id, decision_id, reconciliation_state, reconciliation_note,
                reconciled_by, meko_reconciliation_sha256, meko_reconciliation_conversation_id,
                impacted, replayed_at
            FROM {sc}.replay_outcomes_idx
            WHERE datapack_id = $1->>'datapack_id'
            ORDER BY decision_id ASC, replayed_at DESC, indexed_at DESC, replay_batch_id DESC
            """,
            {"datapack_id": datapack_id},
        )
        return {str(r["decision_id"]): r for r in rows}

    def mark_reconciled(
        self,
        *,
        datapack_id: str,
        replay_batch_id: str,
        decision_id: str,
        note: str,
        reconciled_by: str = "ops-director-priya",
        meko_reconciliation_sha256: str | None = None,
        meko_reconciliation_conversation_id: str | None = None,
    ) -> dict[str, Any]:
        sc = self.config.schema
        params = {
            "datapack_id": datapack_id,
            "replay_batch_id": replay_batch_id,
            "decision_id": decision_id,
            "note": note[:300],
            "reconciled_by": reconciled_by[:80],
            "meko_reconciliation_sha256": meko_reconciliation_sha256,
            "meko_reconciliation_conversation_id": meko_reconciliation_conversation_id,
        }
        self._exec_prepared(
            f"""
            UPDATE {sc}.replay_outcomes_idx
            SET reconciliation_state = 'RECONCILED_BY_OPS',
                reconciliation_note = COALESCE(reconciliation_note, $1->>'note'),
                reconciled_by = COALESCE(reconciled_by, $1->>'reconciled_by'),
                meko_reconciliation_sha256 = COALESCE(meko_reconciliation_sha256, $1->>'meko_reconciliation_sha256'),
                meko_reconciliation_conversation_id = COALESCE(
                    meko_reconciliation_conversation_id,
                    $1->>'meko_reconciliation_conversation_id'
                ),
                indexed_at = now()
            WHERE datapack_id = $1->>'datapack_id'
              AND replay_batch_id = $1->>'replay_batch_id'
              AND decision_id = $1->>'decision_id'
            """,
            params,
        )
        rows = self._query_json_rows(
            f"""
            SELECT replay_batch_id, decision_id, reconciliation_state, reconciliation_note,
                   reconciled_by, meko_reconciliation_sha256, meko_reconciliation_conversation_id,
                   meko_replay_sha256
            FROM {sc}.replay_outcomes_idx
            WHERE datapack_id = $1->>'datapack_id'
              AND replay_batch_id = $1->>'replay_batch_id'
              AND decision_id = $1->>'decision_id'
            """,
            params,
        )
        return rows[0] if rows else {}

    def summary(self, datapack_id: str) -> dict[str, Any]:
        sc = self.config.schema
        ver = self.wait_until_ready(timeout_seconds=5.0)
        counts = self._query_json_rows(
            f"""
            WITH latest_per_decision AS (
                SELECT DISTINCT ON (decision_id)
                    decision_id, impacted, reconciliation_state
                FROM {sc}.replay_outcomes_idx
                WHERE datapack_id = $1->>'datapack_id'
                ORDER BY decision_id ASC, replayed_at DESC, indexed_at DESC, replay_batch_id DESC
            )
            SELECT
                (SELECT count(*) FROM {sc}.exception_revisions_idx WHERE datapack_id = $1->>'datapack_id') AS revisions_indexed,
                (SELECT count(*) FROM {sc}.decisions_idx WHERE datapack_id = $1->>'datapack_id') AS decisions_indexed,
                (SELECT count(*) FROM {sc}.replay_outcomes_idx WHERE datapack_id = $1->>'datapack_id') AS replays_indexed,
                (SELECT count(*) FROM latest_per_decision WHERE impacted = TRUE AND reconciliation_state = 'OPS_FOLLOWUP_REQUIRED') AS ops_followup_open,
                (SELECT count(*) FROM latest_per_decision WHERE reconciliation_state = 'RECONCILED_BY_OPS') AS ops_reconciled_count,
                (SELECT count(*) FROM {sc}.replay_jobs WHERE datapack_id = $1->>'datapack_id') AS replay_jobs_count
            """,
            {"datapack_id": datapack_id},
        )
        row = counts[0] if counts else {}
        return {
            "enabled": True,
            "host": self.config.host,
            "port": self.config.port,
            "database": self.config.database,
            "schema": self.config.schema,
            "version": ver,
            **row,
        }
