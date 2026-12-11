"""Deterministic typed policy & revision-precedence engine for Exception Replay.

Semantic search (Meko `memory_search` / `context_search`) surfaces candidates and
provides retrieval scores for auditability, but ONLY strict typed matching over
immutable SHA-256-verified approved exception revisions controls outcomes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Iterable

from .models import (
    ApprovalStatus,
    CandidateEvaluation,
    DecisionOutcome,
    PolicyEvaluationResult,
    ReturnRequest,
    SupplierExceptionRevision,
)

BASE_RESTOCKING_FEE_PCT = 15
BASE_RETURN_WINDOW_DAYS = 30

AMBIGUOUS_LOT_MARKERS = ("/", ",", " or ", "mixed", "unknown", "tbd", "unreadable", "?", "multiple")
VALID_LOT_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9\-_]{2,40}$")


@dataclass(frozen=True)
class LoadedRevision:
    revision: SupplierExceptionRevision
    artifact_sha256: str
    memory_id: str | None
    conversation_id: str
    promoted: bool
    meko_search_score: float | None = None


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _similarity(a: str, b: str) -> float:
    return round(SequenceMatcher(None, a.upper(), b.upper()).ratio(), 3)


def validate_intake_evidence(request: ReturnRequest) -> tuple[bool, str | None, str]:
    """Fail-closed check for missing or ambiguous intake evidence."""
    if not request.supplier_id.strip():
        return False, "missing_supplier_id", "Supplier ID is missing; holding return for human review."
    if not request.sku.strip():
        return False, "missing_sku", "SKU is missing; holding return for human review."
    lot = request.lot_code.strip()
    if not lot:
        return (
            False,
            "missing_lot_code",
            "Manufacturing lot code is missing or unreadable on carton; holding for review.",
        )
    low = lot.lower()
    if any(marker in low for marker in AMBIGUOUS_LOT_MARKERS) or " " in lot:
        return (
            False,
            "ambiguous_lot_code",
            f"Lot code '{lot}' is ambiguous (mixed or multi-lot carton); holding for human review.",
        )
    if not VALID_LOT_PATTERN.match(lot.upper()):
        return (
            False,
            "malformed_lot_code",
            f"Lot code '{lot}' failed strict lot-identifier syntax check; holding for review.",
        )
    if request.quantity <= 0:
        return False, "invalid_quantity", "Quantity must be positive; holding for review."
    return True, None, "Intake evidence complete and unambiguous."


def latest_approved_revisions_by_exception(
    revisions: Iterable[LoadedRevision],
) -> dict[str, LoadedRevision]:
    """Return the highest-numbered APPROVED revision for each exception_id."""
    latest: dict[str, LoadedRevision] = {}
    for item in revisions:
        if item.revision.approval_status != ApprovalStatus.APPROVED.value:
            continue
        eid = item.revision.exception_id
        prev = latest.get(eid)
        if prev is None or item.revision.revision > prev.revision.revision:
            latest[eid] = item
    return latest


def evaluate_return_policy(
    request: ReturnRequest,
    loaded_revisions: list[LoadedRevision],
    *,
    evaluated_at: str,
) -> PolicyEvaluationResult:
    """Strictly evaluate a ReturnRequest against verified immutable revisions from Meko."""
    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    latest_approved = latest_approved_revisions_by_exception(loaded_revisions)

    # First check evidence completeness (fail-closed)
    valid, err_code, err_detail = validate_intake_evidence(request)
    if not valid:
        candidates = _annotate_all_candidates(
            request=request,
            loaded_revisions=loaded_revisions,
            latest_approved=latest_approved,
            eval_dt=eval_dt,
            force_rejection=("intake_evidence_incomplete", err_detail),
        )
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.HOLD_FOR_REVIEW.value,
            restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
            return_window_days=BASE_RETURN_WINDOW_DAYS,
            reason_code=err_code or "missing_evidence",
            summary=err_detail,
            applied_exception_id=None,
            applied_revision=None,
            applied_artifact_sha256=None,
            applied_memory_id=None,
            applied_approved_by=None,
            candidates=candidates,
        )

    req_supplier = request.supplier_id.strip().upper()
    req_sku = request.sku.strip().upper()
    req_lot = request.lot_code.strip().upper()

    candidates: list[CandidateEvaluation] = []
    matched_active: list[LoadedRevision] = []
    matched_unapproved_drafts: list[LoadedRevision] = []

    # Sort deterministically: highest exception_id/revision order, with scored candidates first
    ordered = sorted(
        loaded_revisions,
        key=lambda x: (
            -(x.meko_search_score if x.meko_search_score is not None else -1.0),
            x.revision.exception_id,
            -x.revision.revision,
        ),
    )

    for item in ordered:
        rev = item.revision
        cand_supplier = rev.supplier_id.strip().upper()
        cand_sku = rev.sku.strip().upper()
        cand_lots = [lt.strip().upper() for lt in rev.lot_scope]
        latest = latest_approved.get(rev.exception_id)

        # Compute near-match notes for audit clarity
        near_note: str | None = None
        req_first_tok = (request.supplier_name.split() or [""])[0].upper()
        cand_first_tok = (rev.supplier_name.split() or [""])[0].upper()
        if cand_supplier != req_supplier and (
            _similarity(cand_supplier, req_supplier) >= 0.70
            or _similarity(rev.supplier_name, request.supplier_name) >= 0.68
            or (len(req_first_tok) >= 5 and req_first_tok == cand_first_tok)
        ):
            near_note = (
                f"Similar unrelated supplier: request='{request.supplier_id}' "
                f"({request.supplier_name}) vs exception='{rev.supplier_id}' ({rev.supplier_name})"
            )
        elif cand_supplier == req_supplier and cand_sku != req_sku and _similarity(cand_sku, req_sku) >= 0.60:
            near_note = (
                f"Near-match SKU rejected: request='{request.sku}' vs exception='{rev.sku}' "
                f"(string similarity={_similarity(cand_sku, req_sku)})"
            )

        # 1. Check approval status
        if rev.approval_status == ApprovalStatus.REVOKED.value:
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="revoked_revision",
                    rejection_detail=f"{rev.exception_id} v{rev.revision} was revoked and cannot apply.",
                    near_match_note=near_note,
                )
            )
            continue

        if rev.approval_status != ApprovalStatus.APPROVED.value:
            exact_part_hit = cand_supplier == req_supplier and cand_sku == req_sku and req_lot in cand_lots
            if exact_part_hit:
                matched_unapproved_drafts.append(item)
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="unapproved_draft_revision",
                    rejection_detail=(
                        f"{rev.exception_id} v{rev.revision} has status='{rev.approval_status}' "
                        "(not human-approved / not promoted to shared policy)."
                    ),
                    near_match_note=near_note,
                )
            )
            continue

        # 2. Check superseded status (historical v1 preserved for audit, never applied once v2 approved)
        if latest is not None and rev.revision < latest.revision.revision:
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="superseded_revision",
                    rejection_detail=(
                        f"{rev.exception_id} v{rev.revision} is superseded by approved "
                        f"v{latest.revision.revision} (preserved in Meko for audit reconstruction only)."
                    ),
                    near_match_note=near_note,
                )
            )
            continue

        # 3. Exact supplier_id check
        if cand_supplier != req_supplier:
            code = "supplier_similar_unrelated" if near_note else "supplier_mismatch"
            detail = (
                near_note
                if near_note
                else f"Supplier mismatch: request='{request.supplier_id}' != exception='{rev.supplier_id}'."
            )
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code=code,
                    rejection_detail=detail,
                    near_match_note=near_note,
                )
            )
            continue

        # 4. Exact SKU check
        if cand_sku != req_sku:
            code = "sku_near_match_mismatch" if near_note else "sku_mismatch"
            detail = (
                near_note
                if near_note
                else f"SKU mismatch: request='{request.sku}' != exception='{rev.sku}'."
            )
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code=code,
                    rejection_detail=detail,
                    near_match_note=near_note,
                )
            )
            continue

        # 5. Exact lot_scope membership check
        if req_lot not in cand_lots:
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="lot_out_of_scope",
                    rejection_detail=(
                        f"Lot '{request.lot_code}' is not in {rev.exception_id} v{rev.revision} "
                        f"approved lot_scope {rev.lot_scope}."
                    ),
                    near_match_note=f"Exact supplier & SKU matched, but lot '{request.lot_code}' excluded by v{rev.revision} scope.",
                )
            )
            continue

        # 6. Effective window check
        eff_until = _parse_iso(rev.effective_until)
        eff_from = _parse_iso(rev.effective_from)
        if eff_until is not None and eval_dt > eff_until:
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="expired_revision",
                    rejection_detail=(
                        f"{rev.exception_id} v{rev.revision} expired on {rev.effective_until} "
                        f"(evaluated at {evaluated_at})."
                    ),
                    near_match_note=None,
                )
            )
            continue
        if eff_from is not None and eval_dt < eff_from:
            candidates.append(
                CandidateEvaluation(
                    exception_id=rev.exception_id,
                    revision=rev.revision,
                    supplier_id=rev.supplier_id,
                    sku=rev.sku,
                    lot_scope=rev.lot_scope,
                    approval_status=rev.approval_status,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="not_yet_effective",
                    rejection_detail=f"{rev.exception_id} v{rev.revision} is not effective until {rev.effective_from}.",
                    near_match_note=None,
                )
            )
            continue

        # Exact active approved match!
        matched_active.append(item)
        candidates.append(
            CandidateEvaluation(
                exception_id=rev.exception_id,
                revision=rev.revision,
                supplier_id=rev.supplier_id,
                sku=rev.sku,
                lot_scope=rev.lot_scope,
                approval_status=rev.approval_status,
                artifact_sha256=item.artifact_sha256,
                memory_id=item.memory_id,
                meko_search_score=item.meko_search_score,
                matched=True,
                rejection_code=None,
                rejection_detail=(
                    f"MATCHED active approved {rev.exception_id} v{rev.revision} "
                    f"(approved by {rev.approved_by}, bulletin {rev.bulletin_ref})."
                ),
                near_match_note=None,
            )
        )

    # Outcome determination (deterministic & fail-closed)
    if len(matched_active) > 1:
        ids = [f"{m.revision.exception_id} v{m.revision.revision}" for m in matched_active]
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.HOLD_FOR_REVIEW.value,
            restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
            return_window_days=BASE_RETURN_WINDOW_DAYS,
            reason_code="conflicting_active_exceptions",
            summary=f"Multiple active approved exceptions matched ({', '.join(ids)}); holding for review.",
            applied_exception_id=None,
            applied_revision=None,
            applied_artifact_sha256=None,
            applied_memory_id=None,
            applied_approved_by=None,
            candidates=candidates,
        )

    if len(matched_active) == 1:
        win = matched_active[0]
        rev = win.revision
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
            restocking_fee_pct=rev.restocking_fee_pct,
            return_window_days=rev.return_window_days,
            reason_code="approved_supplier_exception_applied",
            summary=(
                f"Applied live approved {rev.exception_id} v{rev.revision} ({rev.bulletin_ref}, "
                f"approved by {rev.approved_by}): {rev.restocking_fee_pct}% restocking fee, "
                f"{rev.return_window_days}-day window for {rev.supplier_id} / {rev.sku} / {request.lot_code}."
            ),
            applied_exception_id=rev.exception_id,
            applied_revision=rev.revision,
            applied_artifact_sha256=win.artifact_sha256,
            applied_memory_id=win.memory_id,
            applied_approved_by=rev.approved_by,
            candidates=candidates,
        )

    if matched_unapproved_drafts:
        draft = matched_unapproved_drafts[0].revision
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.HOLD_FOR_REVIEW.value,
            restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
            return_window_days=BASE_RETURN_WINDOW_DAYS,
            reason_code="unapproved_exception_pending_steward",
            summary=(
                f"Unapproved draft bulletin {draft.exception_id} v{draft.revision} matches "
                f"{draft.supplier_id} / {draft.sku} / {request.lot_code}, but lacks human ops approval; "
                "holding for review rather than auto-applying or silently rejecting."
            ),
            applied_exception_id=None,
            applied_revision=None,
            applied_artifact_sha256=None,
            applied_memory_id=None,
            applied_approved_by=None,
            candidates=candidates,
        )

    # Determine most informative fallback reason code from rejected candidates
    rejection_priority = [
        ("lot_out_of_scope", "lot_excluded_by_active_revision"),
        ("expired_revision", "matching_exception_expired"),
        ("sku_near_match_mismatch", "sku_near_match_not_covered"),
        ("supplier_similar_unrelated", "unrelated_similar_supplier"),
    ]
    reason_code = "no_matching_supplier_exception"
    summary = (
        f"No active approved supplier exception covers {request.supplier_id} / {request.sku} / "
        f"{request.lot_code}. Falling back to Base Policy BP-2026-04 "
        f"({BASE_RESTOCKING_FEE_PCT}% restocking fee, {BASE_RETURN_WINDOW_DAYS}-day window)."
    )
    for cand_code, out_code in rejection_priority:
        hit = next((c for c in candidates if c.rejection_code == cand_code), None)
        if hit is not None:
            reason_code = out_code
            summary = (
                f"{hit.rejection_detail} Falling back to Base Policy BP-2026-04 "
                f"({BASE_RESTOCKING_FEE_PCT}% restocking fee, {BASE_RETURN_WINDOW_DAYS}-day window)."
            )
            break

    return PolicyEvaluationResult(
        outcome=DecisionOutcome.STANDARD_POLICY_RETURN.value,
        restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
        return_window_days=BASE_RETURN_WINDOW_DAYS,
        reason_code=reason_code,
        summary=summary,
        applied_exception_id=None,
        applied_revision=None,
        applied_artifact_sha256=None,
        applied_memory_id=None,
        applied_approved_by=None,
        candidates=candidates,
    )


def _annotate_all_candidates(
    *,
    request: ReturnRequest,
    loaded_revisions: list[LoadedRevision],
    latest_approved: dict[str, LoadedRevision],
    eval_dt: datetime,
    force_rejection: tuple[str, str],
) -> list[CandidateEvaluation]:
    code, detail = force_rejection
    out: list[CandidateEvaluation] = []
    for item in loaded_revisions:
        rev = item.revision
        out.append(
            CandidateEvaluation(
                exception_id=rev.exception_id,
                revision=rev.revision,
                supplier_id=rev.supplier_id,
                sku=rev.sku,
                lot_scope=rev.lot_scope,
                approval_status=rev.approval_status,
                artifact_sha256=item.artifact_sha256,
                memory_id=item.memory_id,
                meko_search_score=item.meko_search_score,
                matched=False,
                rejection_code=code,
                rejection_detail=detail,
                near_match_note=None,
            )
        )
    return out
