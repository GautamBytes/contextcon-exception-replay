"""Deterministic typed policy & revision-precedence engine for Exception Replay.

Semantic search (Meko `memory_search` / `context_search`) surfaces candidates and
provides retrieval scores for auditability, but ONLY strict typed matching over
immutable SHA-256-verified, promoted, human-approved, effective revisions controls outcomes.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Iterable

from .models import (
    ApprovalStatus,
    CandidateEvaluation,
    DecisionOutcome,
    IntakeAliasMapping,
    LearningResolutionResult,
    MappingCandidateEvaluation,
    PolicyEvaluationResult,
    ReturnRequest,
    SupplierBulletinVersion,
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


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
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


def verify_approved_publication(item: LoadedRevision) -> tuple[bool, str | None]:
    """Require verified promotion, approver metadata, and valid approval timestamp."""
    rev = item.revision
    if rev.approval_status != ApprovalStatus.APPROVED.value:
        return False, "not_approved"
    if not item.promoted:
        return False, "unpromoted_approved_revision"
    if not (rev.approved_by and rev.approved_by.strip()):
        return False, "missing_approver_metadata"
    if _parse_iso(rev.approved_at) is None:
        return False, "missing_or_invalid_approved_at"
    if not item.artifact_sha256 or not item.artifact_sha256.strip():
        return False, "missing_artifact_sha256"
    if rev.effective_from and _parse_iso(rev.effective_from) is None:
        return False, "invalid_effective_from"
    if rev.effective_until and _parse_iso(rev.effective_until) is None:
        return False, "invalid_effective_until"
    return True, None


def find_contradictory_revision_keys(
    revisions: Iterable[LoadedRevision],
) -> set[tuple[str, int]]:
    """Detect duplicate (exception_id, revision) pairs with conflicting artifact hashes or fields."""
    hashes_by_key: dict[tuple[str, int], set[str]] = defaultdict(set)
    fingerprints_by_key: dict[tuple[str, int], set[tuple[object, ...]]] = defaultdict(set)
    for item in revisions:
        rev = item.revision
        key = (rev.exception_id, rev.revision)
        hashes_by_key[key].add(item.artifact_sha256.strip())
        fingerprints_by_key[key].add(
            (
                rev.supplier_id.strip().upper(),
                rev.sku.strip().upper(),
                tuple(sorted(x.strip().upper() for x in rev.lot_scope)),
                rev.approval_status,
                rev.action,
                rev.restocking_fee_pct,
                rev.return_window_days,
                rev.effective_from,
                rev.effective_until,
                rev.approved_by,
            )
        )
    return {
        k
        for k in hashes_by_key
        if len(hashes_by_key[k]) > 1 or len(fingerprints_by_key[k]) > 1
    }


def _is_effective_at(rev: SupplierExceptionRevision, eval_dt: datetime) -> bool:
    eff_from = _parse_iso(rev.effective_from)
    if eff_from is not None and eval_dt < eff_from:
        return False
    return True


def effective_governing_revisions(
    revisions: Iterable[LoadedRevision],
    *,
    evaluated_at: str | None = None,
) -> dict[str, LoadedRevision]:
    """Return the highest-numbered effective governing revision (verified approved or revoked) per exception_id.

    - Pre-effective revisions (`effective_from > eval_dt`) do NOT supersede still-effective older revisions.
    - Effective revocations (`approval_status == 'revoked'` and `effective_from <= eval_dt`) DO govern and
      retire older approvals without falling back to them.
    - Unpromoted or incomplete 'approved' publications and contradictory duplicate revisions NEVER govern as active.
    """
    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    rev_list = list(revisions)
    contradictory = find_contradictory_revision_keys(rev_list)

    governing: dict[str, LoadedRevision] = {}
    for item in rev_list:
        rev = item.revision
        if (rev.exception_id, rev.revision) in contradictory:
            continue
        if not _is_effective_at(rev, eval_dt):
            continue
        is_valid_approved, _ = verify_approved_publication(item)
        is_effective_revocation = rev.approval_status == ApprovalStatus.REVOKED.value
        if not (is_valid_approved or is_effective_revocation):
            continue
        prev = governing.get(rev.exception_id)
        if prev is None or rev.revision > prev.revision.revision:
            governing[rev.exception_id] = item
    return governing


def latest_approved_revisions_by_exception(
    revisions: Iterable[LoadedRevision],
    *,
    evaluated_at: str | None = None,
) -> dict[str, LoadedRevision]:
    """Return the currently governing verified-approved revision per exception_id (excluding revoked ones)."""
    governing = effective_governing_revisions(revisions, evaluated_at=evaluated_at)
    return {
        eid: item
        for eid, item in governing.items()
        if item.revision.approval_status == ApprovalStatus.APPROVED.value
    }


def evaluate_return_policy(
    request: ReturnRequest,
    loaded_revisions: list[LoadedRevision],
    *,
    evaluated_at: str,
) -> PolicyEvaluationResult:
    """Strictly evaluate a ReturnRequest against verified immutable revisions from Meko."""
    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    contradictory_keys = find_contradictory_revision_keys(loaded_revisions)
    governing = effective_governing_revisions(loaded_revisions, evaluated_at=evaluated_at)

    # 1. Fail-closed check for intake evidence completeness
    valid, err_code, err_detail = validate_intake_evidence(request)
    if not valid:
        candidates = _annotate_all_candidates(
            loaded_revisions=loaded_revisions,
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
    matched_incomplete_publications: list[tuple[LoadedRevision, str]] = []
    matched_contradictory: list[LoadedRevision] = []
    matched_revoked: list[LoadedRevision] = []

    ordered = sorted(
        loaded_revisions,
        key=lambda x: (
            -(x.meko_search_score if x.meko_search_score is not None else -1.0),
            x.revision.exception_id,
            -x.revision.revision,
            x.artifact_sha256,
        ),
    )

    for item in ordered:
        rev = item.revision
        cand_supplier = rev.supplier_id.strip().upper()
        cand_sku = rev.sku.strip().upper()
        cand_lots = [lt.strip().upper() for lt in rev.lot_scope]
        exact_supplier_sku = cand_supplier == req_supplier and cand_sku == req_sku
        exact_part_lot = exact_supplier_sku and req_lot in cand_lots
        gov = governing.get(rev.exception_id)

        # Near-match diagnostics for audit clarity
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

        # Check A: Contradictory duplicate (exception_id, revision) with conflicting content/hash
        if (rev.exception_id, rev.revision) in contradictory_keys:
            if exact_supplier_sku:
                matched_contradictory.append(item)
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
                    rejection_code="contradictory_duplicate_revision",
                    rejection_detail=(
                        f"Contradictory duplicate artifacts detected for {rev.exception_id} v{rev.revision}; "
                        "cannot authorize exception deterministically."
                    ),
                    near_match_note=near_note,
                )
            )
            continue

        # Check B: Pre-effective revisions (effective_from > eval_dt) never apply and never hide older v1
        eff_from = _parse_iso(rev.effective_from)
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
                    rejection_detail=(
                        f"{rev.exception_id} v{rev.revision} ({rev.approval_status}) is scheduled for "
                        f"{rev.effective_from} (after evaluation time {evaluated_at}); does not retire earlier live revision."
                    ),
                    near_match_note=near_note,
                )
            )
            continue

        # Check C: Effective revocation
        if rev.approval_status == ApprovalStatus.REVOKED.value:
            if exact_supplier_sku:
                matched_revoked.append(item)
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
                    rejection_detail=(
                        f"{rev.exception_id} v{rev.revision} revoked this exception effective {rev.effective_from or 'immediately'}; "
                        "cannot apply or fall back to older approval."
                    ),
                    near_match_note=near_note,
                )
            )
            continue

        # Check D: Draft / non-approved status
        if rev.approval_status != ApprovalStatus.APPROVED.value:
            if exact_part_lot:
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

        # Check E: Verified promotion + approver metadata required for any APPROVED revision
        pub_ok, pub_err = verify_approved_publication(item)
        if not pub_ok:
            if exact_supplier_sku:
                matched_incomplete_publications.append((item, pub_err or "incomplete_publication"))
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
                    rejection_code=pub_err or "incomplete_publication",
                    rejection_detail=(
                        f"{rev.exception_id} v{rev.revision} marked 'approved' failed publication trust check "
                        f"({pub_err}): verified promotion and approver metadata are required."
                    ),
                    near_match_note=near_note,
                )
            )
            continue

        # Check F: Superseded by a higher effective governing revision (approved OR revoked)
        if gov is not None and rev.revision < gov.revision.revision:
            if gov.revision.approval_status == ApprovalStatus.REVOKED.value:
                if exact_part_lot:
                    matched_revoked.append(gov)
                rej_code = "superseded_by_revocation"
                rej_detail = (
                    f"{rev.exception_id} v{rev.revision} was retired by effective revocation "
                    f"v{gov.revision.revision} (preserved in Meko for audit reconstruction only; no fallback)."
                )
            else:
                rej_code = "superseded_revision"
                rej_detail = (
                    f"{rev.exception_id} v{rev.revision} is superseded by effective approved "
                    f"v{gov.revision.revision} (preserved in Meko for audit reconstruction only)."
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
                    rejection_code=rej_code,
                    rejection_detail=rej_detail,
                    near_match_note=near_note,
                )
            )
            continue

        # Check G: Exact supplier_id match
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

        # Check H: Exact SKU match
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

        # Check I: Exact lot_scope membership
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

        # Check J: Expiry window
        eff_until = _parse_iso(rev.effective_until)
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

        # Exact active, verified, promoted, effective approved match!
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
                    f"MATCHED active promoted {rev.exception_id} v{rev.revision} "
                    f"(approved by {rev.approved_by}, bulletin {rev.bulletin_ref})."
                ),
                near_match_note=None,
            )
        )

    # Fail-closed holds take precedence over authorizing an exception if integrity/trust checks failed
    if matched_contradictory:
        bad_ids = sorted({f"{m.revision.exception_id} v{m.revision.revision}" for m in matched_contradictory})
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.HOLD_FOR_REVIEW.value,
            restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
            return_window_days=BASE_RETURN_WINDOW_DAYS,
            reason_code="contradictory_duplicate_revision",
            summary=(
                f"Contradictory duplicate revisions detected for {', '.join(bad_ids)} covering "
                f"{request.supplier_id} / {request.sku}; holding fail-closed for human review."
            ),
            applied_exception_id=None,
            applied_revision=None,
            applied_artifact_sha256=None,
            applied_memory_id=None,
            applied_approved_by=None,
            candidates=candidates,
        )

    if matched_incomplete_publications:
        bad_item, bad_reason = matched_incomplete_publications[0]
        bad_rev = bad_item.revision
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.HOLD_FOR_REVIEW.value,
            restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
            return_window_days=BASE_RETURN_WINDOW_DAYS,
            reason_code="incomplete_exception_publication",
            summary=(
                f"{bad_rev.exception_id} v{bad_rev.revision} for {bad_rev.supplier_id} / {bad_rev.sku} "
                f"failed publication trust check ({bad_reason}); holding fail-closed for human review "
                "instead of authorizing an unpromoted or unattributed revision."
            ),
            applied_exception_id=None,
            applied_revision=None,
            applied_artifact_sha256=None,
            applied_memory_id=None,
            applied_approved_by=None,
            candidates=candidates,
        )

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

    if matched_revoked:
        revk = matched_revoked[0].revision
        return PolicyEvaluationResult(
            outcome=DecisionOutcome.STANDARD_POLICY_RETURN.value,
            restocking_fee_pct=BASE_RESTOCKING_FEE_PCT,
            return_window_days=BASE_RETURN_WINDOW_DAYS,
            reason_code="matching_exception_revoked",
            summary=(
                f"{revk.exception_id} was revoked by v{revk.revision} ({revk.bulletin_ref}); "
                "older approvals are retired without fallback. Falling back to Base Policy BP-2026-04 "
                f"({BASE_RESTOCKING_FEE_PCT}% restocking fee, {BASE_RETURN_WINDOW_DAYS}-day window)."
            ),
            applied_exception_id=None,
            applied_revision=None,
            applied_artifact_sha256=None,
            applied_memory_id=None,
            applied_approved_by=None,
            candidates=candidates,
        )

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
    loaded_revisions: list[LoadedRevision],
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


# ---------------------------------------------------------------------------
# Governed Intake Alias Learning Resolution (Meko Collective Memory -> Typed Intake)
# ---------------------------------------------------------------------------

MEKO_LEARNING_MIN_SCORE = 0.45

_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")
_PART_NUM_RE = re.compile(r"\b(\d{3,5})\b")
_SUPPLIER_COLLISION_WORDS = (
    "fasteners",
    "marine",
    "distributors",
    "distributor",
    "wholesale",
    "supply co",
    "logistics",
    "hardware",
    "surplus",
    "imports",
    "aftermarket",
)
_KNOWN_SUPPLIER_TOKENS = (
    "northbay",
    "north bay",
    "valvecraft",
    "valve craft",
    "beltline",
    "belt line",
    "thermapro",
    "therma pro",
    "apex",
    "summit",
    "meridian",
    "ironworks",
)


@dataclass(frozen=True)
class LoadedSupplierBulletin:
    bulletin: SupplierBulletinVersion
    artifact_sha256: str
    artifact_text: str
    conversation_id: str
    indexing_completed: bool = True


def strip_meko_chunk_headers(chunk_text: str) -> str:
    """Strip leading Meko Markdown chunker headers ('Document: ...' / 'Section: ...') to get raw clause text."""
    lines = (chunk_text or "").splitlines()
    idx = 0
    while idx < len(lines):
        s = lines[idx].strip()
        if not s or s.startswith("Document:") or s.startswith("Section:"):
            idx += 1
            continue
        break
    return "\n".join(lines[idx:]).strip()


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def clause_exists_in_artifact(clause_text: str, artifact_text: str) -> bool:
    """Return True iff the stripped KB clause appears verbatim (modulo whitespace) in the verified artifact."""
    clause = _collapse_ws(strip_meko_chunk_headers(clause_text))
    art = _collapse_ws(artifact_text)
    if not clause or len(clause) < 12 or not art:
        return False
    return clause in art


_EXPLICIT_SKU_RE = re.compile(r"\b[A-Z]{2,6}-\d{3,5}-[A-Z0-9-]+\b")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+|\n+")
_PROHIBITIVE_OR_UNCLEAR_RE = re.compile(
    r"\b("
    r"prohibit(?:s|ed|ing)?|forbid(?:s|den|ding)?|disallow(?:s|ed|ing)?|ban(?:s|ned|ning)?|"
    r"do\s+not\s+map|don'?t\s+map|does\s+not\s+map|doesn'?t\s+map|"
    r"cannot\s+(?:be\s+)?map(?:ped)?|can'?t\s+(?:be\s+)?map(?:ped)?|"
    r"must\s+not\s+(?:be\s+)?map(?:ped)?|never\s+map(?:ped)?|not\s+(?:be\s+)?mapped|"
    r"not\s+(?:valid|eligible|approved|confirmed|authorized|supported)|"
    r"den(?:y|ies|ied|ying)|(?:not\s+true|false|untrue|incorrect)\s+that|"
    r"no\s+longer\s+maps?|invalid(?:ate[sd]?)?|revok(?:e[sd]?|ing)|rescind(?:s|ed|ing)?|"
    r"supersed(?:e[sd]?|ing)|suspend(?:s|ed|ing)?|reject(?:s|ed|ing)?|"
    r"unclear|ambiguous|unconfirmed|cannot\s+confirm|can'?t\s+confirm|"
    r"pending\s+(?:engineering|ops|review|confirmation)|under\s+review|"
    r"requires?\s+(?:explicit|manual|engineering|further|additional)\b[^.;]*\b(?:confirmation|review|verification|approval)|"
    r"requires?\s+(?:confirmation|manual\s+review)\s+before\s+mapping|"
    r"manual\s+review\s+required"
    r")\b",
    re.I,
)
_TARGET_EXCLUDED_RE = re.compile(r"\b(exclud(?:e[sd]?|ing)|not\s+covered|not\s+included)\b", re.I)
_AFFIRMATIVE_MAPPING_RE = re.compile(
    r"\b("
    r"maps?\s+(?:strictly\s+|directly\s+|exclusively\s+|specifically\s+)?to|"
    r"(?:is\s+)?mapped\s+(?:strictly\s+|directly\s+|exclusively\s+)?to|"
    r"corresponds?\s+(?:strictly\s+|directly\s+)?to|"
    r"cross[\s-]?references?\s+(?:strictly\s+|directly\s+)?to|"
    r"refers?\s+(?:strictly\s+|directly\s+)?to|"
    r"identifies?\s+(?:as|strictly\s+as)|"
    r"designates?\s+(?:as|strictly\s+as)|"
    r"(?:is\s+)?(?:(?:an?|the)\s+)?(?:alias|shorthand)\s+for|"
    r"(?:is\s+)?equivalent\s+to|equals"
    r")\b",
    re.I,
)
_QUOTED_MAPPING_SOURCE_RE = re.compile(r"""(?:"([^"]+)"|“([^”]+)”|'([^']+)'|‘([^’]+)’)\s*$""")
_UNQUOTED_MAPPING_SOURCE_LABEL_RE = re.compile(r"\b(?:warehouse\s+shorthand|confirms?(?:\s+that)?)\s+", re.I)
_MAPPING_DESTINATION_LABEL_RE = re.compile(r"""^\s*(?:(?:the\s+)?(?:canonical\s+)?sku\s*[:#]?\s*)?["'“‘]?\s*""", re.I)
_CONDITIONAL_MAPPING_RE = re.compile(r"\b(?:if|unless|provided\s+that|subject\s+to|only\s+when)\b", re.I)


def clause_supports_mapping(clause_text: str, mapping: IntakeAliasMapping) -> tuple[bool, str | None, str]:
    """Deterministically verify that a retrieved bulletin clause affirmatively supports the mapping."""
    clause = strip_meko_chunk_headers(clause_text)
    if not clause or len(clause) < 12:
        return False, "unrelated_bulletin_clause", "Retrieved bulletin clause is empty or too short to support mapping."

    norm_clause = normalize_phrase(clause)
    clause_tokens = set(norm_clause.split())
    canon_sup_id = mapping.canonical_supplier_id.strip().upper()
    canon_sku = mapping.canonical_sku.strip().upper()
    source_phrase = normalize_phrase(mapping.source_phrase)
    destination_re = re.compile(rf"{re.escape(canon_sku)}(?![A-Z0-9_-])", re.I)

    # 1. Clause must reference the canonical supplier (by ID, name, or declared alias)
    allowed_sup_cues = {
        normalize_phrase(c)
        for c in [mapping.canonical_supplier_name, mapping.canonical_supplier_id, *mapping.supplier_aliases]
        if c and c.strip()
    }
    first_word = (normalize_phrase(mapping.canonical_supplier_name).split() or [""])[0]
    if first_word:
        allowed_sup_cues.add(first_word)

    explicit_sup_ids = set(re.findall(r"\bSUP-[A-Z0-9-]+\b", clause.upper()))
    if explicit_sup_ids and canon_sup_id not in explicit_sup_ids:
        return (
            False,
            "unrelated_bulletin_clause",
            f"Bulletin clause cites supplier ID(s) {sorted(explicit_sup_ids)}, not canonical '{canon_sup_id}'.",
        )

    has_supplier = False
    for cue in allowed_sup_cues:
        if not cue:
            continue
        if (" " in cue and cue in norm_clause) or (cue in clause_tokens) or (len(cue) >= 5 and cue in norm_clause):
            has_supplier = True
            break
    if not has_supplier:
        return (
            False,
            "unrelated_bulletin_clause",
            f"Bulletin clause does not name supplier {mapping.canonical_supplier_name} ({canon_sup_id}).",
        )

    # 2. Evaluate sentence-by-sentence: reject prohibitions/contradictions/uncertainty targeting this mapping
    #    and require explicit affirmative mapping wording for canonical_sku (while allowing separate exclusions of other SKUs).
    canon_nums = _extract_part_numbers(canon_sku)

    def _has_req_qual_in(text_norm: str, toks: set[str]) -> bool:
        if not mapping.required_qualifiers:
            return True
        return any(
            (
                normalize_phrase(q) in text_norm
                if " " in normalize_phrase(q)
                else (normalize_phrase(q) in toks or (len(normalize_phrase(q)) >= 4 and normalize_phrase(q) in text_norm))
            )
            for q in mapping.required_qualifiers
            if normalize_phrase(q)
        )

    raw_sentences = [
        s.strip()
        for s in _SENTENCE_SPLIT_RE.split(clause)
        if s.strip() and not s.strip().startswith("#")
    ]
    has_target_mention = False
    has_affirmative_support = False

    for sent in raw_sentences:
        sent_upper = sent.upper()
        sent_skus = set(_EXPLICIT_SKU_RE.findall(sent_upper))
        other_skus = {s for s in sent_skus if s != canon_sku}
        mentions_target_sku = bool(canon_sku and canon_sku in sent_upper)
        mentions_other_only = bool(other_skus) and not mentions_target_sku

        sent_norm = normalize_phrase(sent)
        sent_tokens = set(sent_norm.split())
        sent_nums = _extract_part_numbers(sent)
        mentions_target_part = (
            (not mentions_other_only)
            and bool(canon_nums and (canon_nums & sent_nums))
            and _has_req_qual_in(sent_norm, sent_tokens)
        )
        targets_canon = mentions_target_sku or mentions_target_part
        if targets_canon:
            has_target_mention = True

        # Strip explicit exclusions of a *different* SKU inside an otherwise affirmative sentence
        # (e.g., "maps strictly to BRG-4402-SEAL, excluding BRG-4402-OPEN").
        sent_for_target = sent
        for osku in other_skus:
            sent_for_target = re.sub(
                rf"\b(?:and\s+)?(?:excluding|excludes?|except|not)\s+(?:[A-Za-z0-9-]+\s+){{0,3}}{re.escape(osku)}\b",
                "",
                sent_for_target,
                flags=re.I,
            )

        mentions_mapping_concept = bool(
            re.search(r"\b(map(?:s|ped|ping)?|shorthand|alias|cross[\s-]?reference)\b", sent_for_target, re.I)
        )
        if not mentions_other_only and (targets_canon or mentions_mapping_concept):
            if _PROHIBITIVE_OR_UNCLEAR_RE.search(sent_for_target):
                return (
                    False,
                    "prohibited_or_unclear_bulletin_clause",
                    f"Bulletin wording prohibits, contradicts, or leaves mapping to '{canon_sku}' unclear: \"{sent[:140]}\"",
                )
            if targets_canon and _TARGET_EXCLUDED_RE.search(sent_for_target):
                return (
                    False,
                    "prohibited_or_unclear_bulletin_clause",
                    f"Bulletin wording excludes '{canon_sku}' rather than confirming the mapping: \"{sent[:140]}\"",
                )

        for relation in _AFFIRMATIVE_MAPPING_RE.finditer(sent_for_target):
            source = sent_for_target[: relation.start()].rstrip()
            quoted_source = _QUOTED_MAPPING_SOURCE_RE.search(source)
            if quoted_source:
                source = next(part for part in quoted_source.groups() if part is not None)
            else:
                source = _UNQUOTED_MAPPING_SOURCE_LABEL_RE.split(source)[-1]
            if not source_phrase or normalize_phrase(source) != source_phrase:
                continue

            destination = _MAPPING_DESTINATION_LABEL_RE.sub("", sent_for_target[relation.end() :], count=1)
            target = destination_re.match(destination) if canon_sku else None
            other_target = _EXPLICIT_SKU_RE.match(destination.upper())
            tail = destination[target.end() :].lstrip("\"'”’, \t") if target else ""
            if (
                (other_target and not target)
                or re.match(r"(?:and|or)\b|/", tail, re.I)
                or _CONDITIONAL_MAPPING_RE.search(sent_for_target)
            ):
                return (
                    False,
                    "prohibited_or_unclear_bulletin_clause",
                    f"Bulletin wording does not give an unconditional mapping from '{mapping.source_phrase}' to '{canon_sku}': \"{sent[:140]}\"",
                )
            if target:
                has_affirmative_support = True

    if not has_target_mention:
        return (
            False,
            "unrelated_bulletin_clause",
            f"Bulletin clause does not cite canonical SKU '{canon_sku}' or matching part/qualifier evidence.",
        )
    if not has_affirmative_support:
        return (
            False,
            "prohibited_or_unclear_bulletin_clause",
            f"Bulletin clause does not directly map '{mapping.source_phrase}' to '{canon_sku}'.",
        )

    return True, None, f"Verified bulletin clause affirmatively supports {canon_sup_id} / {canon_sku}."


def find_contradictory_bulletin_keys(
    bulletins: Iterable[LoadedSupplierBulletin],
) -> set[tuple[str, int]]:
    hashes_by_key: dict[tuple[str, int], set[str]] = defaultdict(set)
    fingerprints: dict[tuple[str, int], set[tuple[object, ...]]] = defaultdict(set)
    for item in bulletins:
        b = item.bulletin
        key = (b.bulletin_id.strip().upper(), int(b.version))
        hashes_by_key[key].add(item.artifact_sha256.strip().lower())
        fingerprints[key].add(
            (
                b.document_id.strip(),
                b.supplier_id.strip().upper(),
                b.sku.strip().upper(),
                b.effective_from,
                b.effective_until,
                b.artifact_sha256.strip().lower(),
            )
        )
    return {k for k in hashes_by_key if len(hashes_by_key[k]) > 1 or len(fingerprints[k]) > 1}


def effective_governing_bulletins(
    bulletins: Iterable[LoadedSupplierBulletin],
    *,
    evaluated_at: str | None = None,
) -> dict[str, LoadedSupplierBulletin]:
    """Return the highest-version effective, verified, non-contradictory bulletin per bulletin_id."""
    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    blist = list(bulletins)
    contradictory = find_contradictory_bulletin_keys(blist)
    governing: dict[str, LoadedSupplierBulletin] = {}
    for item in blist:
        b = item.bulletin
        bid = b.bulletin_id.strip().upper()
        if (bid, int(b.version)) in contradictory:
            continue
        if not item.indexing_completed or not b.document_id.strip():
            continue
        if item.artifact_sha256.strip().lower() != b.artifact_sha256.strip().lower():
            continue
        eff_from = _parse_iso(b.effective_from)
        if eff_from is not None and eval_dt < eff_from:
            continue
        prev = governing.get(bid)
        if prev is None or int(b.version) > int(prev.bulletin.version):
            governing[bid] = item
    return governing


def verify_mapping_bulletin_evidence(
    mapping: IntakeAliasMapping,
    loaded_bulletins: Iterable[LoadedSupplierBulletin],
    *,
    evaluated_at: str,
    require_bulletin: bool = False,
) -> tuple[bool, str | None, str]:
    """Verify a mapping's bound Meko KB supplier bulletin version, SHA-256 artifact, and clause."""
    bid_raw = (mapping.evidence_bulletin_id or "").strip()
    bver = mapping.evidence_bulletin_version
    if not bid_raw or bver is None:
        if require_bulletin:
            return (
                False,
                "missing_verified_bulletin_evidence",
                "Approved learning requires a verified Meko KB supplier bulletin ID and version.",
            )
        return True, None, "Legacy mapping without bulletin binding (baseline compatibility)."

    bid = bid_raw.upper()
    blist = list(loaded_bulletins)
    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    contradictory = find_contradictory_bulletin_keys(blist)

    # Check if the cited version OR any effective version >= cited version has contradictory duplicates
    for item in blist:
        b = item.bulletin
        if b.bulletin_id.strip().upper() != bid:
            continue
        eff_from = _parse_iso(b.effective_from)
        is_eff = eff_from is None or eval_dt >= eff_from
        if (bid, int(b.version)) in contradictory and (int(b.version) == int(bver) or (is_eff and int(b.version) > int(bver))):
            return (
                False,
                "contradictory_duplicate_bulletin",
                f"Contradictory duplicate artifacts exist for supplier bulletin {bid} v{b.version}; holding fail-closed.",
            )

    matched = next(
        (
            item
            for item in blist
            if item.bulletin.bulletin_id.strip().upper() == bid and int(item.bulletin.version) == int(bver)
        ),
        None,
    )
    if matched is None:
        return (
            False,
            "missing_verified_bulletin_evidence",
            f"Supplier bulletin {bid} v{bver} was not found in active Meko KB bulletins.",
        )

    b = matched.bulletin
    if not matched.indexing_completed or not b.document_id.strip():
        return (
            False,
            "missing_verified_bulletin_evidence",
            f"Supplier bulletin {bid} v{bver} has not completed Meko KB indexing.",
        )

    # Verify bound document_id and cryptographic SHA-256 against actual artifact text bytes
    expected_sha = (mapping.evidence_artifact_sha256 or "").strip().lower()
    actual_sha = hashlib.sha256(matched.artifact_text.encode("utf-8")).hexdigest().lower()
    if (
        not expected_sha
        or expected_sha != matched.artifact_sha256.strip().lower()
        or expected_sha != b.artifact_sha256.strip().lower()
        or expected_sha != actual_sha
        or (mapping.evidence_document_id or "").strip() != b.document_id.strip()
    ):
        return (
            False,
            "bulletin_artifact_hash_mismatch",
            f"Supplier bulletin {bid} v{bver} failed SHA-256 or KB document_id binding check.",
        )

    eff_from = _parse_iso(b.effective_from)
    if eff_from is not None and eval_dt < eff_from:
        return (
            False,
            "bulletin_not_yet_effective",
            f"Supplier bulletin {bid} v{bver} is not effective until {b.effective_from}.",
        )
    eff_until = _parse_iso(b.effective_until)
    if eff_until is not None and eval_dt > eff_until:
        return (
            False,
            "bulletin_expired",
            f"Supplier bulletin {bid} v{bver} expired on {b.effective_until}.",
        )

    # Supersession check: if a higher effective governing version exists, fail closed!
    governing = effective_governing_bulletins(blist, evaluated_at=evaluated_at)
    gov = governing.get(bid)
    if gov is None or int(gov.bulletin.version) > int(bver):
        newer = f"v{gov.bulletin.version}" if gov is not None else "newer version"
        return (
            False,
            "backing_bulletin_superseded",
            f"Backing supplier bulletin {bid} v{bver} was superseded by {newer} (effective {gov.bulletin.effective_from if gov else 'now'}); re-review required.",
        )

    # Verify the cited clause verbatim in the SHA-256 artifact AND affirmative support across both clause and full bulletin
    clause = mapping.evidence_clause_excerpt or ""
    if not clause_exists_in_artifact(clause, matched.artifact_text):
        return (
            False,
            "unrelated_bulletin_clause",
            f"Cited clause does not appear verbatim in SHA-verified bulletin {bid} v{bver}.",
        )
    sup_ok, sup_code, sup_detail = clause_supports_mapping(clause, mapping)
    if not sup_ok:
        return False, sup_code or "unrelated_bulletin_clause", sup_detail
    doc_ok, doc_code, doc_detail = clause_supports_mapping(matched.artifact_text, mapping)
    if not doc_ok:
        return False, doc_code or "prohibited_or_unclear_bulletin_clause", doc_detail

    return True, None, f"Verified active bulletin {bid} v{bver} (doc={b.document_id}, sha={expected_sha[:12]}...)."


@dataclass(frozen=True)
class LoadedAliasMapping:
    mapping: IntakeAliasMapping
    artifact_sha256: str
    memory_id: str | None
    conversation_id: str
    promoted: bool
    meko_search_score: float | None = None


def normalize_phrase(text: str) -> str:
    return _NORMALIZE_RE.sub(" ", (text or "").lower()).strip()


def _raw_intake_phrase(request: ReturnRequest) -> str:
    parts = [
        request.raw_supplier_text.strip(),
        request.raw_part_text.strip(),
        request.raw_intake_text.strip(),
    ]
    joined = " | ".join(p for p in parts if p)
    if joined:
        return joined
    fallback = " | ".join(
        p
        for p in [
            request.supplier_name.strip(),
            request.part_description.strip(),
            request.intake_notes.strip(),
        ]
        if p
    )
    return fallback


def verify_approved_mapping_publication(item: LoadedAliasMapping) -> tuple[bool, str | None]:
    m = item.mapping
    if m.approval_status != ApprovalStatus.APPROVED.value:
        return False, "not_approved"
    if not item.promoted:
        return False, "unpromoted_mapping"
    if not (m.approved_by and m.approved_by.strip()):
        return False, "missing_approver_metadata"
    if _parse_iso(m.approved_at) is None:
        return False, "missing_or_invalid_approved_at"
    if not (m.supplier_evidence_ref and m.supplier_evidence_ref.strip()):
        return False, "missing_supplier_evidence_ref"
    if not (m.canonical_supplier_id.strip() and m.canonical_sku.strip()):
        return False, "incomplete_canonical_target"
    if not item.artifact_sha256 or not item.artifact_sha256.strip():
        return False, "missing_artifact_sha256"
    if m.effective_from and _parse_iso(m.effective_from) is None:
        return False, "invalid_effective_from"
    if m.effective_until and _parse_iso(m.effective_until) is None:
        return False, "invalid_effective_until"
    return True, None


def find_contradictory_mapping_keys(
    mappings: Iterable[LoadedAliasMapping],
) -> set[tuple[str, int]]:
    hashes_by_key: dict[tuple[str, int], set[str]] = defaultdict(set)
    fingerprints: dict[tuple[str, int], set[tuple[object, ...]]] = defaultdict(set)
    for item in mappings:
        m = item.mapping
        key = (m.mapping_id, m.revision)
        hashes_by_key[key].add(item.artifact_sha256.strip())
        fingerprints[key].add(
            (
                normalize_phrase(m.source_phrase),
                tuple(sorted(w.upper() for w in m.warehouse_scope)),
                m.canonical_supplier_id.strip().upper(),
                m.canonical_sku.strip().upper(),
                m.approval_status,
                m.effective_from,
                m.effective_until,
                m.supplier_evidence_ref.strip(),
            )
        )
    return {k for k in hashes_by_key if len(hashes_by_key[k]) > 1 or len(fingerprints[k]) > 1}


def effective_governing_mappings(
    mappings: Iterable[LoadedAliasMapping],
    *,
    evaluated_at: str | None = None,
) -> dict[str, LoadedAliasMapping]:
    """Return the highest-numbered effective governing mapping (verified approved or revoked) per mapping_id."""
    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    mlist = list(mappings)
    contradictory = find_contradictory_mapping_keys(mlist)
    governing: dict[str, LoadedAliasMapping] = {}
    for item in mlist:
        m = item.mapping
        if (m.mapping_id, m.revision) in contradictory:
            continue
        eff_from = _parse_iso(m.effective_from)
        if eff_from is not None and eval_dt < eff_from:
            continue
        ok, _ = verify_approved_mapping_publication(item)
        is_revoked = m.approval_status == ApprovalStatus.REVOKED.value
        if not (ok or is_revoked):
            continue
        prev = governing.get(m.mapping_id)
        if prev is None or m.revision > prev.mapping.revision:
            governing[m.mapping_id] = item
    return governing


def _extract_part_numbers(text: str) -> set[str]:
    # Strip known lot/year numbers (2025, 2026, 2027) and RMA/warehouse codes so only part codes remain
    cleaned = re.sub(r"\b202[0-9]\b", " ", text)
    cleaned = re.sub(r"\bLOT-[A-Z0-9-]+\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\bRMA-[A-Z0-9-]+\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\bWH-[A-Z0-9-]+\b", " ", cleaned, flags=re.I)
    return set(_PART_NUM_RE.findall(cleaned))


def _mapping_identity_conflict(
    request: ReturnRequest, mapping: IntakeAliasMapping, raw_part_numbers: set[str]
) -> tuple[str, str] | None:
    supplied_identity = (request.supplier_id.strip().upper(), request.sku.strip().upper())
    mapped_identity = (mapping.canonical_supplier_id.strip().upper(), mapping.canonical_sku.strip().upper())
    if any(supplied and supplied != mapped for supplied, mapped in zip(supplied_identity, mapped_identity)):
        return "conflicting_structured_identity", "The learned mapping contradicts supplied supplier or SKU evidence."

    mapped_part_numbers = _extract_part_numbers(mapping.canonical_sku)
    if raw_part_numbers & mapped_part_numbers and raw_part_numbers - mapped_part_numbers:
        return "ambiguous_part_numbers", f"Intake names multiple possible parts: {', '.join(sorted(raw_part_numbers))}."
    return None


def _check_semantic_safety_guards(raw_text: str, mapping: IntakeAliasMapping) -> tuple[bool, str | None, str]:
    """Deterministic safety guardrails preventing near-match or cross-supplier mapping leakage."""
    norm_raw = normalize_phrase(raw_text)
    raw_tokens = set(norm_raw.split())
    norm_canon_sup = normalize_phrase(mapping.canonical_supplier_name)
    norm_canon_sku = normalize_phrase(mapping.canonical_sku)

    # 1. Cross-supplier entity collision check (e.g. "NorthBay Industrial Fasteners" vs "NorthBay Precision Components")
    for word in _SUPPLIER_COLLISION_WORDS:
        if word in norm_raw and word not in norm_canon_sup:
            return (
                False,
                "cross_supplier_collision",
                f"Raw intake contains conflicting supplier entity cue '{word}' not belonging to {mapping.canonical_supplier_name}.",
            )

    # Reject explicit different supplier ID mention (e.g., SUP-NORTHBAY-IND when mapping is SUP-NORTHBAY)
    explicit_sup_ids = re.findall(r"\bSUP-[A-Z0-9-]+\b", raw_text.upper())
    for sid in explicit_sup_ids:
        if sid != mapping.canonical_supplier_id.strip().upper():
            return (
                False,
                "cross_supplier_collision",
                f"Raw intake explicitly cites different supplier ID '{sid}' != '{mapping.canonical_supplier_id}'.",
            )

    # Reject if another known unrelated supplier name appears in raw text
    allowed_sup_cues = {
        normalize_phrase(c)
        for c in [
            mapping.canonical_supplier_name,
            mapping.canonical_supplier_id,
            *mapping.supplier_aliases,
        ]
        if c and c.strip()
    }
    first_sup_word = (norm_canon_sup.split() or [""])[0]
    if first_sup_word:
        allowed_sup_cues.add(first_sup_word)
    for known in _KNOWN_SUPPLIER_TOKENS:
        if known in norm_raw:
            if not any(known in cue or cue in known for cue in allowed_sup_cues if len(cue) >= 2):
                return (
                    False,
                    "cross_supplier_collision",
                    f"Raw intake names unrelated supplier '{known}' (expected {mapping.canonical_supplier_name}).",
                )

    # Require at least one consistent supplier cue so unknown suppliers cannot hijack a mapping
    has_supplier_cue = False
    for cue in allowed_sup_cues:
        if not cue:
            continue
        if " " in cue:
            if cue in norm_raw:
                has_supplier_cue = True
                break
        else:
            if cue in raw_tokens or (len(cue) >= 5 and cue in norm_raw):
                has_supplier_cue = True
                break
    if not has_supplier_cue:
        return (
            False,
            "missing_supplier_cue",
            f"Raw intake has no supplier cue matching {mapping.canonical_supplier_name} ({mapping.canonical_supplier_id}).",
        )

    # 2. Part-number digit mismatch check (e.g., 4403 vs 4402, 8812 vs 8810)
    canon_nums = _extract_part_numbers(mapping.canonical_sku)
    raw_nums = _extract_part_numbers(raw_text)
    if canon_nums and raw_nums and not (canon_nums & raw_nums):
        return (
            False,
            "part_number_mismatch",
            f"Raw intake part number(s) {sorted(raw_nums)} contradict canonical SKU {mapping.canonical_sku} ({sorted(canon_nums)}).",
        )
    if canon_nums and not raw_nums:
        return (
            False,
            "missing_part_number",
            f"Raw intake lacks part number matching {mapping.canonical_sku} ({sorted(canon_nums)}).",
        )

    # 3. Forbidden / near-match physical variant qualifiers (e.g. open vs sealed, stainless vs brass)
    for bad in mapping.forbidden_qualifiers:
        nbad = normalize_phrase(bad)
        if not nbad:
            continue
        if (" " in nbad and nbad in norm_raw) or (nbad in raw_tokens):
            return (
                False,
                "near_match_qualifier_conflict",
                f"Raw intake contains conflicting part variant qualifier '{bad}' forbidden by {mapping.mapping_id} ({mapping.canonical_sku}).",
            )

    # 4. Required disambiguator qualifiers (e.g. must mention sealed/nitrile/lip for BRG-4402-SEAL, not bare "4402 bearing")
    if mapping.required_qualifiers:
        matched_req = False
        for req_q in mapping.required_qualifiers:
            nreq = normalize_phrase(req_q)
            if not nreq:
                continue
            if (" " in nreq and nreq in norm_raw) or (nreq in raw_tokens) or (len(nreq) >= 4 and nreq in norm_raw):
                matched_req = True
                break
        if not matched_req:
            return (
                False,
                "ambiguous_missing_qualifier",
                f"Raw intake lacks required part disambiguator from {mapping.required_qualifiers} for {mapping.canonical_sku}.",
            )

    # 5. If raw text already contains a full explicit different SKU token, reject
    explicit_skus = re.findall(r"\b[A-Z]{2,5}-\d{3,5}-[A-Z0-9]{2,10}\b", raw_text.upper())
    for esku in explicit_skus:
        if esku != mapping.canonical_sku.strip().upper():
            return (
                False,
                "near_match_sku_explicit",
                f"Raw intake explicitly cites different SKU '{esku}' != '{mapping.canonical_sku}'.",
            )

    return True, None, "Passed supplier, part-number, and qualifier safety checks."


def resolve_intake_learning(
    request: ReturnRequest,
    loaded_mappings: list[LoadedAliasMapping],
    *,
    evaluated_at: str,
    mode: str = "meko_semantic",  # "meko_semantic" | "exact_normalized" | "disabled"
    min_meko_score: float = MEKO_LEARNING_MIN_SCORE,
    loaded_bulletins: list[LoadedSupplierBulletin] | None = None,
    require_verified_bulletin: bool = False,
) -> tuple[ReturnRequest, LearningResolutionResult]:
    """Interpret an unresolved messy ReturnRequest using governed mappings.

    Never authorizes a return waiver: only resolves (supplier_id, sku) so the
    downstream deterministic policy engine can evaluate exact exception eligibility.
    """
    # Already canonical -> pass straight through unchanged
    if request.supplier_id.strip() and request.sku.strip():
        return request, LearningResolutionResult(
            mode="already_canonical",
            resolved=True,
            reason_code="already_canonical_identifiers",
            summary="Intake already carried canonical supplier_id and sku; no alias learning needed.",
            raw_phrase=_raw_intake_phrase(request),
            resolved_supplier_id=request.supplier_id,
            resolved_supplier_name=request.supplier_name,
            resolved_sku=request.sku,
            resolved_part_description=request.part_description,
        )

    raw_phrase = _raw_intake_phrase(request)
    if mode == "disabled":
        return request, LearningResolutionResult(
            mode="learning_disabled",
            resolved=False,
            reason_code="unresolved_intake_learning_disabled",
            summary=(
                "Intake is missing canonical supplier_id or sku and learned alias mappings are disabled; "
                "holding for human review."
            ),
            raw_phrase=raw_phrase,
        )

    eval_dt = _parse_iso(evaluated_at) or datetime.now(timezone.utc)
    contradictory = find_contradictory_mapping_keys(loaded_mappings)
    governing = effective_governing_mappings(loaded_mappings, evaluated_at=evaluated_at)
    norm_raw = normalize_phrase(raw_phrase)
    req_wh = request.warehouse_code.strip().upper()
    raw_part_numbers = _extract_part_numbers(raw_phrase)

    ordered = sorted(
        loaded_mappings,
        key=lambda x: (
            -(x.meko_search_score if x.meko_search_score is not None else -1.0),
            x.mapping.mapping_id,
            -x.mapping.revision,
            x.artifact_sha256,
        ),
    )

    candidates: list[MappingCandidateEvaluation] = []
    qualified_active: list[LoadedAliasMapping] = []
    blocked_trust_failures: list[tuple[LoadedAliasMapping, str, str]] = []

    def _raw_targets_mapping(item: LoadedAliasMapping) -> bool:
        m = item.mapping
        if mode == "exact_normalized":
            exact_targets = {
                normalize_phrase(m.source_phrase),
                normalize_phrase(f"{m.canonical_supplier_name} {m.canonical_part_description}"),
                normalize_phrase(f"{m.canonical_supplier_id} {m.canonical_sku}"),
            }
            return (
                norm_raw in exact_targets
                or normalize_phrase(request.raw_part_text) == normalize_phrase(m.source_phrase)
                or normalize_phrase(f"{request.raw_supplier_text} {request.raw_part_text}") in exact_targets
            )
        # Semantic mode: either Meko reranker scored it >= min_meko_score OR exact normalized phrase matches
        score_ok = item.meko_search_score is not None and item.meko_search_score >= min_meko_score
        exact_ok = norm_raw == normalize_phrase(m.source_phrase)
        if not (score_ok or exact_ok):
            return False
        safe_ok, _, _ = _check_semantic_safety_guards(raw_phrase, m)
        return safe_ok

    for item in ordered:
        m = item.mapping
        key = (m.mapping_id, m.revision)
        gov = governing.get(m.mapping_id)
        wh_scopes = [w.strip().upper() for w in m.warehouse_scope]
        wh_ok = "*" in wh_scopes or req_wh in wh_scopes

        identity_conflict = _mapping_identity_conflict(request, m, raw_part_numbers)
        if identity_conflict:
            if wh_ok and _raw_targets_mapping(item):
                code, detail = identity_conflict
                blocked_trust_failures.append((item, code, detail))
            continue

        # A. Contradictory duplicate mapping
        if key in contradictory:
            if wh_ok and _raw_targets_mapping(item):
                blocked_trust_failures.append((item, "contradictory_duplicate_mapping", f"Contradictory duplicate artifacts for {m.mapping_id} v{m.revision}."))
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="contradictory_duplicate_mapping",
                    rejection_detail=f"Contradictory duplicate artifacts for {m.mapping_id} v{m.revision}; holding fail-closed.",
                )
            )
            continue

        # B. Pre-effective mapping
        eff_from = _parse_iso(m.effective_from)
        if eff_from is not None and eval_dt < eff_from:
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="not_yet_effective",
                    rejection_detail=f"{m.mapping_id} v{m.revision} is not effective until {m.effective_from}.",
                )
            )
            continue

        # C. Effective revocation
        if m.approval_status == ApprovalStatus.REVOKED.value:
            if wh_ok and _raw_targets_mapping(item):
                blocked_trust_failures.append((item, "mapping_revoked", f"{m.mapping_id} v{m.revision} was revoked; older mappings retired without fallback."))
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="mapping_revoked",
                    rejection_detail=f"{m.mapping_id} v{m.revision} was revoked effective {m.effective_from}; cannot apply.",
                )
            )
            continue

        # D. Draft / unapproved mapping
        if m.approval_status != ApprovalStatus.APPROVED.value:
            if wh_ok and _raw_targets_mapping(item):
                blocked_trust_failures.append((item, "unapproved_mapping_pending", f"{m.mapping_id} v{m.revision} is unapproved ({m.approval_status})."))
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="unapproved_mapping_pending",
                    rejection_detail=f"{m.mapping_id} v{m.revision} has status='{m.approval_status}' (not operator-approved).",
                )
            )
            continue

        # E. Verified promotion & publication check
        pub_ok, pub_err = verify_approved_mapping_publication(item)
        if not pub_ok:
            if wh_ok and _raw_targets_mapping(item):
                blocked_trust_failures.append((item, "incomplete_mapping_publication", f"{m.mapping_id} v{m.revision} failed trust check ({pub_err})."))
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code=pub_err or "incomplete_mapping_publication",
                    rejection_detail=f"{m.mapping_id} v{m.revision} failed publication trust check ({pub_err}).",
                )
            )
            continue

        # F. Superseded by higher effective revision (approved or revoked)
        if gov is not None and m.revision < gov.mapping.revision:
            rej = "superseded_by_revocation" if gov.mapping.approval_status == ApprovalStatus.REVOKED.value else "superseded_mapping"
            if rej == "superseded_by_revocation" and wh_ok and _raw_targets_mapping(item):
                blocked_trust_failures.append((gov, "mapping_revoked", f"{m.mapping_id} v{m.revision} was retired by revocation v{gov.mapping.revision}."))
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code=rej,
                    rejection_detail=f"{m.mapping_id} v{m.revision} is superseded by v{gov.mapping.revision}.",
                )
            )
            continue

        # G. Warehouse scope check
        if not wh_ok:
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="warehouse_out_of_scope",
                    rejection_detail=f"Warehouse '{request.warehouse_code}' not in {m.mapping_id} scope {m.warehouse_scope}.",
                )
            )
            continue

        # H. Expiry check
        eff_until = _parse_iso(m.effective_until)
        if eff_until is not None and eval_dt > eff_until:
            if _raw_targets_mapping(item):
                blocked_trust_failures.append((item, "mapping_expired", f"{m.mapping_id} v{m.revision} expired on {m.effective_until}."))
            candidates.append(
                MappingCandidateEvaluation(
                    mapping_id=m.mapping_id,
                    revision=m.revision,
                    source_phrase=m.source_phrase,
                    warehouse_scope=m.warehouse_scope,
                    canonical_supplier_id=m.canonical_supplier_id,
                    canonical_sku=m.canonical_sku,
                    approval_status=m.approval_status,
                    promoted=item.promoted,
                    supplier_evidence_ref=m.supplier_evidence_ref,
                    artifact_sha256=item.artifact_sha256,
                    memory_id=item.memory_id,
                    meko_search_score=item.meko_search_score,
                    matched=False,
                    rejection_code="mapping_expired",
                    rejection_detail=f"{m.mapping_id} v{m.revision} expired on {m.effective_until}.",
                )
            )
            continue

        # H2. Verified Meko KB supplier bulletin evidence & supersession check
        if m.evidence_bulletin_id or require_verified_bulletin:
            bul_ok, bul_code, bul_detail = verify_mapping_bulletin_evidence(
                m,
                loaded_bulletins or [],
                evaluated_at=evaluated_at,
                require_bulletin=require_verified_bulletin,
            )
            if not bul_ok:
                if _raw_targets_mapping(item):
                    blocked_trust_failures.append((item, bul_code or "missing_verified_bulletin_evidence", bul_detail))
                candidates.append(
                    MappingCandidateEvaluation(
                        mapping_id=m.mapping_id,
                        revision=m.revision,
                        source_phrase=m.source_phrase,
                        warehouse_scope=m.warehouse_scope,
                        canonical_supplier_id=m.canonical_supplier_id,
                        canonical_sku=m.canonical_sku,
                        approval_status=m.approval_status,
                        promoted=item.promoted,
                        supplier_evidence_ref=m.supplier_evidence_ref,
                        artifact_sha256=item.artifact_sha256,
                        memory_id=item.memory_id,
                        meko_search_score=item.meko_search_score,
                        matched=False,
                        rejection_code=bul_code or "missing_verified_bulletin_evidence",
                        rejection_detail=bul_detail,
                    )
                )
                continue

        # I. Match check (Arm A exact normalized vs Arm C Meko semantic + safety guards)
        if mode == "exact_normalized":
            exact_targets = {
                normalize_phrase(m.source_phrase),
                normalize_phrase(f"{m.canonical_supplier_name} {m.canonical_part_description}"),
                normalize_phrase(f"{m.canonical_supplier_id} {m.canonical_sku}"),
            }
            is_exact = (
                norm_raw in exact_targets
                or normalize_phrase(request.raw_part_text) == normalize_phrase(m.source_phrase)
                or normalize_phrase(f"{request.raw_supplier_text} {request.raw_part_text}") in exact_targets
            )
            if not is_exact:
                candidates.append(
                    MappingCandidateEvaluation(
                        mapping_id=m.mapping_id,
                        revision=m.revision,
                        source_phrase=m.source_phrase,
                        warehouse_scope=m.warehouse_scope,
                        canonical_supplier_id=m.canonical_supplier_id,
                        canonical_sku=m.canonical_sku,
                        approval_status=m.approval_status,
                        promoted=item.promoted,
                        supplier_evidence_ref=m.supplier_evidence_ref,
                        artifact_sha256=item.artifact_sha256,
                        memory_id=item.memory_id,
                        meko_search_score=None,
                        matched=False,
                        rejection_code="exact_phrase_no_match",
                        rejection_detail=f"Normalized phrase did not exactly match '{m.source_phrase}'.",
                    )
                )
                continue
        else:
            # Arm C: real Meko semantic retrieval + strict deterministic safety guards
            safe_ok, guard_code, guard_detail = _check_semantic_safety_guards(raw_phrase, m)
            if not safe_ok:
                candidates.append(
                    MappingCandidateEvaluation(
                        mapping_id=m.mapping_id,
                        revision=m.revision,
                        source_phrase=m.source_phrase,
                        warehouse_scope=m.warehouse_scope,
                        canonical_supplier_id=m.canonical_supplier_id,
                        canonical_sku=m.canonical_sku,
                        approval_status=m.approval_status,
                        promoted=item.promoted,
                        supplier_evidence_ref=m.supplier_evidence_ref,
                        artifact_sha256=item.artifact_sha256,
                        memory_id=item.memory_id,
                        meko_search_score=item.meko_search_score,
                        matched=False,
                        rejection_code=guard_code,
                        rejection_detail=guard_detail,
                    )
                )
                continue
            if item.meko_search_score is None or item.meko_search_score < min_meko_score:
                candidates.append(
                    MappingCandidateEvaluation(
                        mapping_id=m.mapping_id,
                        revision=m.revision,
                        source_phrase=m.source_phrase,
                        warehouse_scope=m.warehouse_scope,
                        canonical_supplier_id=m.canonical_supplier_id,
                        canonical_sku=m.canonical_sku,
                        approval_status=m.approval_status,
                        promoted=item.promoted,
                        supplier_evidence_ref=m.supplier_evidence_ref,
                        artifact_sha256=item.artifact_sha256,
                        memory_id=item.memory_id,
                        meko_search_score=item.meko_search_score,
                        matched=False,
                        rejection_code="below_meko_relevance_threshold",
                        rejection_detail=(
                            f"Meko rerank score {item.meko_search_score} < threshold {min_meko_score}; "
                            "not promoted as a reliable interpretation."
                        ),
                    )
                )
                continue

        qualified_active.append(item)
        candidates.append(
            MappingCandidateEvaluation(
                mapping_id=m.mapping_id,
                revision=m.revision,
                source_phrase=m.source_phrase,
                warehouse_scope=m.warehouse_scope,
                canonical_supplier_id=m.canonical_supplier_id,
                canonical_sku=m.canonical_sku,
                approval_status=m.approval_status,
                promoted=item.promoted,
                supplier_evidence_ref=m.supplier_evidence_ref,
                artifact_sha256=item.artifact_sha256,
                memory_id=item.memory_id,
                meko_search_score=item.meko_search_score,
                matched=True,
                rejection_code=None,
                rejection_detail=(
                    f"MATCHED governed mapping {m.mapping_id} v{m.revision} -> "
                    f"{m.canonical_supplier_id} / {m.canonical_sku} (evidence {m.supplier_evidence_ref}, "
                    f"approved by {m.approved_by})."
                ),
            )
        )

    # Fail-closed checks: blocked trust failures (revoked/expired/unapproved/contradictory) or conflicting targets
    if blocked_trust_failures:
        bad_item, bad_code, bad_detail = blocked_trust_failures[0]
        return request, LearningResolutionResult(
            mode="unresolved_hold",
            resolved=False,
            reason_code=bad_code,
            summary=f"Learned mapping {bad_item.mapping.mapping_id} blocked ({bad_detail}); holding fail-closed for human review.",
            raw_phrase=raw_phrase,
            candidates=candidates,
        )

    distinct_targets = {
        (q.mapping.canonical_supplier_id.strip().upper(), q.mapping.canonical_sku.strip().upper())
        for q in qualified_active
    }
    if len(distinct_targets) > 1:
        ids = [f"{q.mapping.mapping_id}->{q.mapping.canonical_supplier_id}/{q.mapping.canonical_sku}" for q in qualified_active]
        return request, LearningResolutionResult(
            mode="unresolved_hold",
            resolved=False,
            reason_code="conflicting_learned_mappings",
            summary=f"Conflicting approved mappings matched ({', '.join(ids)}); holding fail-closed for human review.",
            raw_phrase=raw_phrase,
            candidates=candidates,
        )

    if len(distinct_targets) == 1:
        win = qualified_active[0]
        m = win.mapping
        interpreted = ReturnRequest(
            decision_id=request.decision_id,
            request_id=request.request_id,
            warehouse_code=request.warehouse_code,
            supplier_id=m.canonical_supplier_id,
            supplier_name=m.canonical_supplier_name or request.supplier_name,
            sku=m.canonical_sku,
            part_description=m.canonical_part_description or request.part_description,
            lot_code=request.lot_code,
            quantity=request.quantity,
            unit_cost_usd=request.unit_cost_usd,
            days_since_delivery=request.days_since_delivery,
            intake_notes=request.intake_notes,
            requested_at=request.requested_at,
            scenario_tag=request.scenario_tag,
            raw_intake_text=request.raw_intake_text,
            raw_supplier_text=request.raw_supplier_text,
            raw_part_text=request.raw_part_text,
        )
        res_mode = "exact_lookup_applied" if mode == "exact_normalized" else "meko_learning_applied"
        return interpreted, LearningResolutionResult(
            mode=res_mode,
            resolved=True,
            reason_code="approved_mapping_interpreted_intake",
            summary=(
                f"Interpreted raw intake via {m.mapping_id} v{m.revision} (evidence={m.supplier_evidence_ref}, "
                f"approved_by={m.approved_by}, meko_score={win.meko_search_score}) -> "
                f"{m.canonical_supplier_id} / {m.canonical_sku}; handed off to typed policy engine."
            ),
            raw_phrase=raw_phrase,
            resolved_supplier_id=m.canonical_supplier_id,
            resolved_supplier_name=m.canonical_supplier_name,
            resolved_sku=m.canonical_sku,
            resolved_part_description=m.canonical_part_description,
            applied_mapping_id=m.mapping_id,
            applied_mapping_revision=m.revision,
            applied_artifact_sha256=win.artifact_sha256,
            applied_memory_id=win.memory_id,
            applied_approved_by=m.approved_by,
            applied_supplier_evidence_ref=m.supplier_evidence_ref,
            applied_meko_score=win.meko_search_score,
            applied_evidence_bulletin_id=m.evidence_bulletin_id,
            applied_evidence_bulletin_version=m.evidence_bulletin_version,
            applied_evidence_document_id=m.evidence_document_id,
            applied_evidence_artifact_sha256=m.evidence_artifact_sha256,
            applied_evidence_clause_excerpt=m.evidence_clause_excerpt,
            applied_evidence_kb_score=m.evidence_kb_score,
            candidates=candidates,
        )

    # No active mapping matched: pick most informative rejection code for audit clarity
    priority = [
        "contradictory_duplicate_bulletin",
        "bulletin_artifact_hash_mismatch",
        "backing_bulletin_superseded",
        "prohibited_or_unclear_bulletin_clause",
        "unrelated_bulletin_clause",
        "missing_verified_bulletin_evidence",
        "bulletin_expired",
        "bulletin_not_yet_effective",
        "conflicting_structured_identity",
        "ambiguous_part_numbers",
        "cross_supplier_collision",
        "near_match_qualifier_conflict",
        "near_match_sku_explicit",
        "part_number_mismatch",
        "ambiguous_missing_qualifier",
        "warehouse_out_of_scope",
        "missing_supplier_cue",
        "below_meko_relevance_threshold",
        "exact_phrase_no_match",
    ]
    reason_code = "unresolved_intake_no_approved_mapping"
    summary = (
        f"Unresolved intake wording ('{raw_phrase[:120]}') did not match any active governed mapping; "
        "holding for human review."
    )
    for code in priority:
        hit = next((c for c in candidates if c.rejection_code == code), None)
        if hit is not None:
            reason_code = code
            summary = f"{hit.rejection_detail} Holding unresolved intake for human review."
            break

    return request, LearningResolutionResult(
        mode="unresolved_hold",
        resolved=False,
        reason_code=reason_code,
        summary=summary,
        raw_phrase=raw_phrase,
        candidates=candidates,
    )
