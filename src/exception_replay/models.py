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
class SupplierBulletinVersion:
    """Immutable supplier bulletin indexed in Meko Knowledge Base + stored as SHA-256 artifact."""

    bulletin_id: str
    version: int
    supplier_id: str
    supplier_name: str
    sku: str
    title: str
    filename: str
    document_id: str  # Real Meko KB document_id UUID bound after indexing completes
    document_key: str  # Meko KB document_key returned by upload
    artifact_sha256: str  # SHA-256 of immutable original bulletin text bytes
    effective_from: str
    effective_until: str
    uploaded_by: str
    uploaded_at: str
    supersedes_version: int | None = None
    notes: str = ""
    record_type: str = "supplier_bulletin"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SupplierBulletinVersion":
        return cls(
            bulletin_id=str(data["bulletin_id"]),
            version=int(data["version"]),
            supplier_id=str(data["supplier_id"]),
            supplier_name=str(data.get("supplier_name", "")),
            sku=str(data["sku"]),
            title=str(data.get("title", "")),
            filename=str(data.get("filename", "")),
            document_id=str(data.get("document_id", "")),
            document_key=str(data.get("document_key", "")),
            artifact_sha256=str(data.get("artifact_sha256", "")),
            effective_from=str(data.get("effective_from", "")),
            effective_until=str(data.get("effective_until", "")),
            uploaded_by=str(data.get("uploaded_by", "")),
            uploaded_at=str(data.get("uploaded_at", "")),
            supersedes_version=int(data["supersedes_version"]) if data.get("supersedes_version") is not None else None,
            notes=str(data.get("notes", "")),
            record_type=str(data.get("record_type", "supplier_bulletin")),
        )


@dataclass(frozen=True)
class IntakeAliasMapping:
    """Human-approved, scoped intake disambiguation learning stored in Meko Collective Memory.

    Only helps interpret unstructured warehouse/supplier intake notes into canonical
    (supplier_id, sku); never authorizes a return waiver on its own.
    """

    mapping_id: str
    revision: int
    source_phrase: str
    warehouse_scope: list[str]
    canonical_supplier_id: str
    canonical_supplier_name: str
    canonical_sku: str
    canonical_part_description: str
    supplier_evidence_ref: str
    approval_status: str  # ApprovalStatus value
    reason: str
    approved_by: str | None
    approved_at: str | None
    effective_from: str
    effective_until: str
    required_qualifiers: list[str] = field(default_factory=list)
    forbidden_qualifiers: list[str] = field(default_factory=list)
    supplier_aliases: list[str] = field(default_factory=list)
    source_decision_id: str | None = None
    supersedes_revision: int | None = None
    evidence_bulletin_id: str | None = None
    evidence_bulletin_version: int | None = None
    evidence_document_id: str | None = None
    evidence_artifact_sha256: str | None = None
    evidence_clause_excerpt: str = ""
    evidence_kb_score: float | None = None  # Diagnostic only
    record_type: str = "intake_alias_mapping"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IntakeAliasMapping":
        return cls(
            mapping_id=str(data["mapping_id"]),
            revision=int(data["revision"]),
            source_phrase=str(data["source_phrase"]),
            warehouse_scope=[str(x) for x in data.get("warehouse_scope", ["*"])],
            canonical_supplier_id=str(data["canonical_supplier_id"]),
            canonical_supplier_name=str(data.get("canonical_supplier_name", "")),
            canonical_sku=str(data["canonical_sku"]),
            canonical_part_description=str(data.get("canonical_part_description", "")),
            supplier_evidence_ref=str(data.get("supplier_evidence_ref", "")),
            approval_status=str(data["approval_status"]),
            reason=str(data.get("reason", "")),
            approved_by=data.get("approved_by"),
            approved_at=data.get("approved_at"),
            effective_from=str(data.get("effective_from", "")),
            effective_until=str(data.get("effective_until", "")),
            required_qualifiers=[str(x) for x in data.get("required_qualifiers", [])],
            forbidden_qualifiers=[str(x) for x in data.get("forbidden_qualifiers", [])],
            supplier_aliases=[str(x) for x in data.get("supplier_aliases", [])],
            source_decision_id=data.get("source_decision_id"),
            supersedes_revision=data.get("supersedes_revision"),
            evidence_bulletin_id=data.get("evidence_bulletin_id"),
            evidence_bulletin_version=(
                int(data["evidence_bulletin_version"])
                if data.get("evidence_bulletin_version") is not None
                else None
            ),
            evidence_document_id=data.get("evidence_document_id"),
            evidence_artifact_sha256=data.get("evidence_artifact_sha256"),
            evidence_clause_excerpt=str(data.get("evidence_clause_excerpt", "")),
            evidence_kb_score=(
                float(data["evidence_kb_score"]) if data.get("evidence_kb_score") is not None else None
            ),
            record_type=str(data.get("record_type", "intake_alias_mapping")),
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
    raw_intake_text: str = ""
    raw_supplier_text: str = ""
    raw_part_text: str = ""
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
            raw_intake_text=str(data.get("raw_intake_text", "")),
            raw_supplier_text=str(data.get("raw_supplier_text", "")),
            raw_part_text=str(data.get("raw_part_text", "")),
            record_type=str(data.get("record_type", "return_intake")),
        )


@dataclass
class MappingCandidateEvaluation:
    mapping_id: str
    revision: int
    source_phrase: str
    warehouse_scope: list[str]
    canonical_supplier_id: str
    canonical_sku: str
    approval_status: str
    promoted: bool
    supplier_evidence_ref: str
    artifact_sha256: str
    memory_id: str | None
    meko_search_score: float | None
    matched: bool
    rejection_code: str | None
    rejection_detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LearningResolutionResult:
    mode: str  # already_canonical | meko_learning_applied | exact_lookup_applied | learning_disabled | unresolved_hold
    resolved: bool
    reason_code: str
    summary: str
    raw_phrase: str
    resolved_supplier_id: str | None = None
    resolved_supplier_name: str | None = None
    resolved_sku: str | None = None
    resolved_part_description: str | None = None
    applied_mapping_id: str | None = None
    applied_mapping_revision: int | None = None
    applied_artifact_sha256: str | None = None
    applied_memory_id: str | None = None
    applied_approved_by: str | None = None
    applied_supplier_evidence_ref: str | None = None
    applied_meko_score: float | None = None
    applied_evidence_bulletin_id: str | None = None
    applied_evidence_bulletin_version: int | None = None
    applied_evidence_document_id: str | None = None
    applied_evidence_artifact_sha256: str | None = None
    applied_evidence_clause_excerpt: str = ""
    applied_evidence_kb_score: float | None = None
    candidates: list[MappingCandidateEvaluation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["candidates"] = [c.to_dict() for c in self.candidates]
        return d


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
