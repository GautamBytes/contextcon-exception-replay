"""Typed domain models, run states, outcomes, and canonical hashing for Exception Replay."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class RunState(str, Enum):
    PENDING = "PENDING"
    INTAKE_CAPTURED = "INTAKE_CAPTURED"
    EVALUATED = "EVALUATED"
    REPLAYED = "REPLAYED"
    DEPENDENCY_FAILED = "DEPENDENCY_FAILED"


class DecisionOutcome(str, Enum):
    APPROVE_EXCEPTION_RETURN = "APPROVE_EXCEPTION_RETURN"
    STANDARD_POLICY_RETURN = "STANDARD_POLICY_RETURN"
    HOLD_FOR_REVIEW = "HOLD_FOR_REVIEW"


class ApprovalStatus(str, Enum):
    APPROVED = "approved"
    DRAFT = "draft_pending_ops"
    REVOKED = "revoked"


class ReplayDeltaStatus(str, Enum):
    IMPACTED_OUTCOME_CHANGED = "IMPACTED_OUTCOME_CHANGED"
    UNCHANGED_STILL_COVERED = "UNCHANGED_STILL_COVERED"
    UNCHANGED_OUT_OF_SCOPE = "UNCHANGED_OUT_OF_SCOPE"
    UNCHANGED_HOLD = "UNCHANGED_HOLD"
    DEPENDENCY_FAILED = "DEPENDENCY_FAILED"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True).encode("utf-8")


def sha256_json(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


@dataclass(frozen=True)
class SupplierExceptionRevision:
    exception_id: str
    revision: int
    supplier_id: str
    supplier_name: str
    sku: str
    part_description: str
    lot_scope: list[str]
    approval_status: str  # ApprovalStatus value
    action: str  # e.g. APPROVE_EXCEPTION_RETURN
    restocking_fee_pct: int
    return_window_days: int
    bulletin_ref: str
    reason: str
    approved_by: str | None
    approved_at: str | None
    effective_from: str
    effective_until: str
    supersedes_revision: int | None = None
    record_type: str = "supplier_exception_revision"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SupplierExceptionRevision":
        return cls(
            exception_id=str(data["exception_id"]),
            revision=int(data["revision"]),
            supplier_id=str(data["supplier_id"]),
            supplier_name=str(data["supplier_name"]),
            sku=str(data["sku"]),
            part_description=str(data.get("part_description", "")),
            lot_scope=[str(x) for x in data.get("lot_scope", [])],
            approval_status=str(data["approval_status"]),
            action=str(data.get("action", DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)),
            restocking_fee_pct=int(data.get("restocking_fee_pct", 0)),
            return_window_days=int(data.get("return_window_days", 60)),
            bulletin_ref=str(data.get("bulletin_ref", "")),
            reason=str(data.get("reason", "")),
            approved_by=data.get("approved_by"),
            approved_at=data.get("approved_at"),
            effective_from=str(data.get("effective_from", "")),
            effective_until=str(data.get("effective_until", "")),
            supersedes_revision=data.get("supersedes_revision"),
            record_type=str(data.get("record_type", "supplier_exception_revision")),
        )


@dataclass(frozen=True)
class ReturnRequest:
    decision_id: str
    request_id: str
    warehouse_code: str
    supplier_id: str
    supplier_name: str
    sku: str
    part_description: str
    lot_code: str
    quantity: int
    unit_cost_usd: float
    days_since_delivery: int
    intake_notes: str
    requested_at: str
    scenario_tag: str = ""
    record_type: str = "return_intake"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReturnRequest":
        return cls(
            decision_id=str(data["decision_id"]),
            request_id=str(data["request_id"]),
            warehouse_code=str(data.get("warehouse_code", "WH-MIDWEST-01")),
            supplier_id=str(data.get("supplier_id", "")),
            supplier_name=str(data.get("supplier_name", "")),
            sku=str(data.get("sku", "")),
            part_description=str(data.get("part_description", "")),
            lot_code=str(data.get("lot_code", "")),
            quantity=int(data.get("quantity", 1)),
            unit_cost_usd=float(data.get("unit_cost_usd", 0.0)),
            days_since_delivery=int(data.get("days_since_delivery", 0)),
            intake_notes=str(data.get("intake_notes", "")),
            requested_at=str(data.get("requested_at", utc_now_iso())),
            scenario_tag=str(data.get("scenario_tag", "")),
            record_type=str(data.get("record_type", "return_intake")),
        )


@dataclass
class CandidateEvaluation:
    exception_id: str
    revision: int
    supplier_id: str
    sku: str
    lot_scope: list[str]
    approval_status: str
    artifact_sha256: str
    memory_id: str | None
    meko_search_score: float | None
    matched: bool
    rejection_code: str | None
    rejection_detail: str
    near_match_note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PolicyEvaluationResult:
    outcome: str  # DecisionOutcome value
    restocking_fee_pct: int
    return_window_days: int
    reason_code: str
    summary: str
    applied_exception_id: str | None
    applied_revision: int | None
    applied_artifact_sha256: str | None
    applied_memory_id: str | None
    applied_approved_by: str | None
    candidates: list[CandidateEvaluation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["candidates"] = [c.to_dict() for c in self.candidates]
        return d
