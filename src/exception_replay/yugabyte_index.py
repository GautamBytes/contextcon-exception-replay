"""Optional official YugabyteDB YSQL operational decision & replay index.

Role separation:
- Meko (`127.0.0.1:7791/mcp`) remains the immutable source-of-truth context layer
  (datapack knowledge base, promoted memories, SHA-256 artifacts, multi-agent traces).
- Local YugabyteDB YSQL (PostgreSQL-compatible distributed SQL, e.g. native macOS ARM
  yugabyte-2026.x via `ysqlsh`) provides an optional operational SQL index for fast
  impact queries (`SELECT decision_id ... WHERE applied_exception_id = ...`), durable
  idempotent replay reconciliation keyed by `(datapack_id, replay_batch_id, decision_id)`,
  and resume tracking—while every piece of evidence still points to Meko's SHA-256 hash.

All connection settings are configurable via environment variables or constructor args:
- `YUGABYTE_YSQLSH` (path to `ysqlsh`, or found on PATH / `.yugabyte-runtime/`)
- `YUGABYTE_HOST` (default `127.0.0.1`)
- `YUGABYTE_PORT` (default `5433`)
- `YUGABYTE_USER` (default `yugabyte`)
- `YUGABYTE_DB` (default `yugabyte`)
- `YUGABYTE_SCHEMA` (default `exception_replay`)
"""

from __future__ import annotations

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


def _sql_lit(val: Any) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val).replace("'", "''")
    return f"'{s}'"


def _sql_jsonb(val: Any) -> str:
    raw = json.dumps(val, sort_keys=True).replace("'", "''")
    return f"'{raw}'::jsonb"


class YugabyteOperationalIndex:
    """Durable operational SQL index in YugabyteDB YSQL pointing back to Meko evidence."""

    def __init__(self, config: YugabyteConfig) -> None:
        if not SCHEMA_NAME_RE.match(config.schema):
            raise YugabyteIndexError(f"Invalid schema name: {config.schema}")
        self.config = config

    def _run_sql(self, sql: str, *, timeout: float = 20.0) -> str:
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
        try:
            proc = subprocess.run(
                cmd,
                input=sql,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except Exception as exc:
            raise YugabyteIndexError(f"Failed executing ysqlsh against {self.config.host}:{self.config.port}: {exc}") from exc
        if proc.returncode != 0:
            raise YugabyteIndexError(
                f"YSQL error (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:400]}"
            )
        return proc.stdout.strip()

    def _query_json_rows(self, select_sql: str) -> list[dict[str, Any]]:
        wrapped = (
            "SELECT COALESCE(json_agg(t), '[]'::json)::text "
            f"FROM ({select_sql}) AS t;"
        )
        out = self._run_sql(wrapped)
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

        CREATE INDEX IF NOT EXISTS idx_decisions_applied_rule
            ON {sc}.decisions_idx (datapack_id, applied_exception_id, applied_revision);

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
            meko_before_sha256 TEXT,
            meko_replay_sha256 TEXT NOT NULL,
            meko_replay_conversation_id TEXT,
            replayed_at TEXT,
            indexed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (datapack_id, replay_batch_id, decision_id)
        );
        """
        self._run_sql(ddl)

    def reset_datapack(self, datapack_id: str) -> None:
        sc = self.config.schema
        self.ensure_schema()
        dp = _sql_lit(datapack_id)
        self._run_sql(
            f"DELETE FROM {sc}.replay_outcomes_idx WHERE datapack_id = {dp};\n"
            f"DELETE FROM {sc}.decisions_idx WHERE datapack_id = {dp};\n"
            f"DELETE FROM {sc}.exception_revisions_idx WHERE datapack_id = {dp};\n"
        )

    def sync_from_meko_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Idempotently project live Meko artifacts/decisions/replays into YugabyteDB YSQL."""
        self.ensure_schema()
        sc = self.config.schema
        dp_id = str(snapshot["datapack_id"])
        stmts: list[str] = ["BEGIN;"]

        for r in snapshot.get("revisions") or []:
            stmts.append(
                f"""
                INSERT INTO {sc}.exception_revisions_idx (
                    datapack_id, exception_id, revision, meko_artifact_sha256,
                    supplier_id, sku, approval_status, promoted, approved_by,
                    effective_from, effective_until, lot_scope,
                    meko_memory_id, meko_conversation_id
                ) VALUES (
                    {_sql_lit(dp_id)}, {_sql_lit(r['exception_id'])}, {int(r['revision'])},
                    {_sql_lit(r['artifact_sha256'])}, {_sql_lit(r['supplier_id'])}, {_sql_lit(r['sku'])},
                    {_sql_lit(r['approval_status'])}, {_sql_lit(bool(r.get('promoted', False)))},
                    {_sql_lit(r.get('approved_by'))}, {_sql_lit(r.get('effective_from'))},
                    {_sql_lit(r.get('effective_until'))}, {_sql_jsonb(r.get('lot_scope') or [])},
                    {_sql_lit(r.get('memory_id'))}, {_sql_lit(r.get('conversation_id'))}
                )
                ON CONFLICT (datapack_id, exception_id, revision, meko_artifact_sha256)
                DO UPDATE SET
                    approval_status = EXCLUDED.approval_status,
                    promoted = EXCLUDED.promoted,
                    indexed_at = now();
                """
            )

        for d in snapshot.get("decisions") or []:
            req = d.get("request") or {}
            app = d.get("applied_exception") or {}
            stmts.append(
                f"""
                INSERT INTO {sc}.decisions_idx (
                    datapack_id, decision_id, run_label, request_id,
                    supplier_id, sku, lot_code, outcome, restocking_fee_pct, reason_code,
                    applied_exception_id, applied_revision, applied_artifact_sha256,
                    meko_artifact_sha256, meko_memory_id, meko_conversation_id, evaluated_at
                ) VALUES (
                    {_sql_lit(dp_id)}, {_sql_lit(d['decision_id'])}, {_sql_lit(d.get('run_label') or 'default')},
                    {_sql_lit(req.get('request_id') or '')}, {_sql_lit(req.get('supplier_id') or '')},
                    {_sql_lit(req.get('sku') or '')}, {_sql_lit(req.get('lot_code') or '')},
                    {_sql_lit(d['outcome'])}, {int(d.get('restocking_fee_pct', 15))},
                    {_sql_lit(d.get('reason_code') or '')},
                    {_sql_lit(app.get('exception_id'))},
                    {int(app['revision']) if app.get('revision') is not None else 'NULL'},
                    {_sql_lit(app.get('artifact_sha256'))},
                    {_sql_lit(d['decision_artifact_sha256'])},
                    {_sql_lit(d.get('decision_memory_id'))},
                    {_sql_lit(d.get('evaluator_conversation_id'))},
                    {_sql_lit(d.get('evaluated_at'))}
                )
                ON CONFLICT (datapack_id, decision_id, run_label)
                DO UPDATE SET
                    outcome = EXCLUDED.outcome,
                    meko_artifact_sha256 = EXCLUDED.meko_artifact_sha256,
                    indexed_at = now();
                """
            )

        for rep in snapshot.get("replays") or []:
            before = rep.get("before") or {}
            after = rep.get("after") or {}
            impacted = bool(rep.get("impacted", False))
            rec_state = "OPS_FOLLOWUP_REQUIRED" if impacted else "RECONCILED_NO_ACTION"
            stmts.append(
                f"""
                INSERT INTO {sc}.replay_outcomes_idx (
                    datapack_id, replay_batch_id, decision_id,
                    before_outcome, after_outcome, delta_status,
                    impacted, stale_evidence, restocking_fee_delta_pct,
                    reconciliation_state, meko_before_sha256, meko_replay_sha256,
                    meko_replay_conversation_id, replayed_at
                ) VALUES (
                    {_sql_lit(dp_id)}, {_sql_lit(rep['replay_batch_id'])}, {_sql_lit(rep['decision_id'])},
                    {_sql_lit(before.get('outcome') or '')}, {_sql_lit(after.get('outcome') or '')},
                    {_sql_lit(rep.get('delta_status') or '')},
                    {_sql_lit(impacted)}, {_sql_lit(bool(rep.get('stale_evidence_detected', False)))},
                    {int(rep.get('restocking_fee_delta_pct', 0))},
                    {_sql_lit(rec_state)},
                    {_sql_lit(before.get('decision_artifact_sha256'))},
                    {_sql_lit(rep.get('replay_artifact_sha256') or '')},
                    {_sql_lit(rep.get('replay_conversation_id'))},
                    {_sql_lit(rep.get('replayed_at'))}
                )
                ON CONFLICT (datapack_id, replay_batch_id, decision_id)
                DO UPDATE SET
                    delta_status = EXCLUDED.delta_status,
                    meko_replay_sha256 = EXCLUDED.meko_replay_sha256,
                    indexed_at = now();
                """
            )

        stmts.append("COMMIT;")
        self._run_sql("\n".join(stmts), timeout=30.0)
        return self.summary(dp_id)

    def query_affected_decisions(
        self,
        datapack_id: str,
        exception_id: str,
        *,
        below_revision: int,
    ) -> list[dict[str, Any]]:
        """SQL query over YugabyteDB YSQL finding historical decisions citing an older revision."""
        sc = self.config.schema
        return self._query_json_rows(
            f"""
            SELECT decision_id, run_label, supplier_id, sku, lot_code, outcome,
                   applied_exception_id, applied_revision,
                   meko_artifact_sha256, meko_conversation_id
            FROM {sc}.decisions_idx
            WHERE datapack_id = {_sql_lit(datapack_id)}
              AND applied_exception_id = {_sql_lit(exception_id)}
              AND applied_revision < {int(below_revision)}
            ORDER BY decision_id
            """
        )

    def query_ops_followup_queue(self, datapack_id: str) -> list[dict[str, Any]]:
        """Return one latest actionable follow-up row per decision_id.

        Preserves all historical replay batches in `replay_outcomes_idx`, while ensuring
        a newer replay batch that resolves a previously impacted decision supersedes
        older open follow-up rows in today's live work queue.
        """
        sc = self.config.schema
        return self._query_json_rows(
            f"""
            WITH latest_per_decision AS (
                SELECT DISTINCT ON (decision_id)
                    replay_batch_id, decision_id, before_outcome, after_outcome,
                    delta_status, impacted, restocking_fee_delta_pct,
                    reconciliation_state, reconciliation_note,
                    meko_before_sha256, meko_replay_sha256, replayed_at, indexed_at
                FROM {sc}.replay_outcomes_idx
                WHERE datapack_id = {_sql_lit(datapack_id)}
                ORDER BY decision_id ASC, replayed_at DESC, indexed_at DESC, replay_batch_id DESC
            )
            SELECT replay_batch_id, decision_id, before_outcome, after_outcome,
                   delta_status, restocking_fee_delta_pct, reconciliation_state,
                   reconciliation_note, meko_before_sha256, meko_replay_sha256
            FROM latest_per_decision
            WHERE impacted = TRUE
              AND reconciliation_state = 'OPS_FOLLOWUP_REQUIRED'
            ORDER BY decision_id ASC
            """
        )

    def mark_reconciled(
        self,
        *,
        datapack_id: str,
        replay_batch_id: str,
        decision_id: str,
        note: str,
    ) -> dict[str, Any]:
        sc = self.config.schema
        self._run_sql(
            f"""
            UPDATE {sc}.replay_outcomes_idx
            SET reconciliation_state = 'RECONCILED_BY_OPS',
                reconciliation_note = {_sql_lit(note[:300])},
                indexed_at = now()
            WHERE datapack_id = {_sql_lit(datapack_id)}
              AND replay_batch_id = {_sql_lit(replay_batch_id)}
              AND decision_id = {_sql_lit(decision_id)};
            """
        )
        rows = self._query_json_rows(
            f"""
            SELECT replay_batch_id, decision_id, reconciliation_state, reconciliation_note, meko_replay_sha256
            FROM {sc}.replay_outcomes_idx
            WHERE datapack_id = {_sql_lit(datapack_id)}
              AND replay_batch_id = {_sql_lit(replay_batch_id)}
              AND decision_id = {_sql_lit(decision_id)}
            """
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
                WHERE datapack_id = {_sql_lit(datapack_id)}
                ORDER BY decision_id ASC, replayed_at DESC, indexed_at DESC, replay_batch_id DESC
            )
            SELECT
                (SELECT count(*) FROM {sc}.exception_revisions_idx WHERE datapack_id = {_sql_lit(datapack_id)}) AS revisions_indexed,
                (SELECT count(*) FROM {sc}.decisions_idx WHERE datapack_id = {_sql_lit(datapack_id)}) AS decisions_indexed,
                (SELECT count(*) FROM {sc}.replay_outcomes_idx WHERE datapack_id = {_sql_lit(datapack_id)}) AS replays_indexed,
                (SELECT count(*) FROM latest_per_decision WHERE impacted = TRUE AND reconciliation_state = 'OPS_FOLLOWUP_REQUIRED') AS ops_followup_open
            """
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
