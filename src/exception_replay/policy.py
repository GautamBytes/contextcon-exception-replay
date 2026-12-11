"""Deterministic typed policy & revision-precedence engine for Exception Replay.

Semantic search (Meko `memory_search` / `context_search`) surfaces candidates and
provides retrieval scores for auditability, but ONLY strict typed matching over
immutable SHA-256-verified, promoted, human-approved, effective revisions controls outcomes.
"""

from __future__ import annotations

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
