"""Automated unit + live local Meko integration tests for Exception Replay."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from exception_replay.agents import (  # noqa: E402
    AuditReplayAgent,
    ReturnsEvaluatorAgent,
    ReturnsIntakeAgent,
    SupplierPolicyStewardAgent,
)
from exception_replay.eval_harness import run_offline_guards_ablation  # noqa: E402
from exception_replay.meko_client import (  # noqa: E402
    MekoMCPClient,
    ensure_meko_running,
    restart_meko,
)
from exception_replay.models import (  # noqa: E402
    ApprovalStatus,
    DecisionOutcome,
    IntakeAliasMapping,
    ReplayDeltaStatus,
    ReturnRequest,
    RunState,
    SupplierBulletinVersion,
    SupplierExceptionRevision,
)
from exception_replay.policy import (  # noqa: E402
    LoadedAliasMapping,
    LoadedRevision,
    LoadedSupplierBulletin,
    evaluate_return_policy,
    resolve_intake_learning,
)
from exception_replay.scenarios import (  # noqa: E402
    corrective_v2_revisions,
    initial_return_requests,
    initial_v1_revisions,
    post_restart_v2_request,
)
from exception_replay.web_ui import create_server  # noqa: E402
from exception_replay.yugabyte_index import YugabyteConfig, YugabyteIndexError, YugabyteOperationalIndex  # noqa: E402


class PolicyUnitTests(unittest.TestCase):
    def _wrap(self, rev: SupplierExceptionRevision, sha: str) -> LoadedRevision:
        return LoadedRevision(
            revision=rev,
            artifact_sha256=sha,
            memory_id=f"mem-{rev.exception_id}-v{rev.revision}",
            conversation_id=f"conv-{rev.exception_id}-v{rev.revision}",
            promoted=rev.approval_status == ApprovalStatus.APPROVED.value,
            meko_search_score=0.78,
        )

    def test_v2_supersedes_v1_and_narrows_lot_scope(self) -> None:
        v1 = initial_v1_revisions()[0]  # EXC-NB-402 v1 (lots A, B, C)
        v2 = corrective_v2_revisions()[0]  # EXC-NB-402 v2 (lot A only)
        loaded = [self._wrap(v1, "sha-v1"), self._wrap(v2, "sha-v2")]

        req_b = initial_return_requests()[1]  # LOT-2026-Q4-B
        res = evaluate_return_policy(req_b, loaded, evaluated_at="2026-12-11T09:00:00Z")
        self.assertEqual(res.outcome, DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(res.reason_code, "lot_excluded_by_active_revision")
        self.assertIsNone(res.applied_exception_id)
        sup_cand = next(c for c in res.candidates if c.revision == 1)
        self.assertEqual(sup_cand.rejection_code, "superseded_revision")

    def test_near_match_sku_and_similar_supplier_rejected(self) -> None:
        v1 = initial_v1_revisions()[0]
        loaded = [self._wrap(v1, "sha-v1")]

        req_near = initial_return_requests()[3]  # BRG-4402-OPEN
        res_near = evaluate_return_policy(req_near, loaded, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_near.outcome, DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(res_near.reason_code, "sku_near_match_not_covered")

        req_sup = initial_return_requests()[4]  # SUP-NORTHBAY-IND
        res_sup = evaluate_return_policy(req_sup, loaded, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_sup.outcome, DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(res_sup.reason_code, "unrelated_similar_supplier")

    def test_missing_ambiguous_unapproved_and_conflicting_hold(self) -> None:
        revs = [self._wrap(r, f"sha-{r.exception_id}") for r in initial_v1_revisions()]

        # Missing lot -> HOLD
        res_missing = evaluate_return_policy(initial_return_requests()[5], revs, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_missing.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res_missing.reason_code, "missing_lot_code")

        # Ambiguous mixed lot -> HOLD
        res_ambig = evaluate_return_policy(initial_return_requests()[6], revs, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_ambig.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res_ambig.reason_code, "ambiguous_lot_code")

        # Unapproved draft -> HOLD
        res_draft = evaluate_return_policy(initial_return_requests()[10], revs, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_draft.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res_draft.reason_code, "unapproved_exception_pending_steward")

        # Expired -> STANDARD_POLICY_RETURN
        res_exp = evaluate_return_policy(initial_return_requests()[11], revs, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_exp.outcome, DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(res_exp.reason_code, "matching_exception_expired")

        # Conflicting active exceptions -> HOLD
        dup = SupplierExceptionRevision(**{**initial_v1_revisions()[0].to_dict(), "exception_id": "EXC-NB-999"})
        res_conflict = evaluate_return_policy(
            initial_return_requests()[0],
            [self._wrap(initial_v1_revisions()[0], "sha-1"), self._wrap(dup, "sha-2")],
            evaluated_at="2026-12-09T17:00:00Z",
        )
        self.assertEqual(res_conflict.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res_conflict.reason_code, "conflicting_active_exceptions")

    def test_unpromoted_or_unattributed_approved_revision_never_authorizes(self) -> None:
        v1 = initial_v1_revisions()[0]
        req_a = initial_return_requests()[0]

        # APPROVED with promoted=False -> fail-closed HOLD_FOR_REVIEW (never authorize!)
        unpromoted = LoadedRevision(
            revision=v1,
            artifact_sha256="sha-unpromoted",
            memory_id="mem-unpromoted",
            conversation_id="conv-unpromoted",
            promoted=False,
            meko_search_score=0.95,
        )
        res = evaluate_return_policy(req_a, [unpromoted], evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res.reason_code, "incomplete_exception_publication")
        self.assertIsNone(res.applied_exception_id)

        # APPROVED with missing approved_by -> fail-closed HOLD_FOR_REVIEW
        no_approver = SupplierExceptionRevision(**{**v1.to_dict(), "approved_by": None})
        res2 = evaluate_return_policy(req_a, [self._wrap(no_approver, "sha-no-app")], evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res2.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res2.reason_code, "incomplete_exception_publication")

        # APPROVED with missing approved_at -> fail-closed HOLD_FOR_REVIEW
        no_ts = SupplierExceptionRevision(**{**v1.to_dict(), "approved_at": None})
        res3 = evaluate_return_policy(req_a, [self._wrap(no_ts, "sha-no-ts")], evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res3.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res3.reason_code, "incomplete_exception_publication")

    def test_effective_v2_revocation_retires_v1_without_fallback(self) -> None:
        v1 = initial_v1_revisions()[0]
        v2_revoked = SupplierExceptionRevision(
            **{
                **v1.to_dict(),
                "revision": 2,
                "supersedes_revision": 1,
                "approval_status": ApprovalStatus.REVOKED.value,
                "approved_by": "ops-director-priya",
                "approved_at": "2026-12-10T18:00:00Z",
                "effective_from": "2026-12-10T18:00:00Z",
                "bulletin_ref": "NB-RMA-2026-114-REVOKED",
                "reason": "Supplier withdrew defect bulletin after root cause traced to warehouse handling.",
            }
        )
        loaded = [self._wrap(v1, "sha-v1"), self._wrap(v2_revoked, "sha-v2-rev")]
        req_a = initial_return_requests()[0]

        # After revocation effective_from -> v1 retired, NO fallback to v1!
        res = evaluate_return_policy(req_a, loaded, evaluated_at="2026-12-11T09:00:00Z")
        self.assertEqual(res.outcome, DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(res.reason_code, "matching_exception_revoked")
        self.assertIsNone(res.applied_exception_id)
        v1_cand = next(c for c in res.candidates if c.revision == 1)
        self.assertEqual(v1_cand.rejection_code, "superseded_by_revocation")

        # Before revocation effective_from -> v1 remains active!
        res_before = evaluate_return_policy(req_a, loaded, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res_before.outcome, DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(res_before.applied_revision, 1)

    def test_future_pre_effective_v2_does_not_hide_live_v1(self) -> None:
        v1 = initial_v1_revisions()[0]  # lots A, B, C effective Dec 1
        v2_future = SupplierExceptionRevision(
            **{
                **corrective_v2_revisions()[0].to_dict(),
                "effective_from": "2026-12-20T00:00:00Z",
            }
        )
        loaded = [self._wrap(v1, "sha-v1"), self._wrap(v2_future, "sha-v2-future")]
        req_b = initial_return_requests()[1]  # LOT-2026-Q4-B

        # On Dec 11 (before Dec 20), v1 must STILL be active and approve LOT-B!
        res_now = evaluate_return_policy(req_b, loaded, evaluated_at="2026-12-11T09:00:00Z")
        self.assertEqual(res_now.outcome, DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(res_now.applied_revision, 1)
        v2_cand = next(c for c in res_now.candidates if c.revision == 2)
        self.assertEqual(v2_cand.rejection_code, "not_yet_effective")

        # On Dec 21 (after Dec 20), v2 takes effect and excludes LOT-B!
        res_later = evaluate_return_policy(req_b, loaded, evaluated_at="2026-12-21T09:00:00Z")
        self.assertEqual(res_later.outcome, DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(res_later.reason_code, "lot_excluded_by_active_revision")

    def test_contradictory_duplicate_revision_holds_for_review(self) -> None:
        v1_a = initial_v1_revisions()[0]
        v1_b = SupplierExceptionRevision(**{**v1_a.to_dict(), "lot_scope": ["LOT-2026-Q4-A"]})
        loaded = [self._wrap(v1_a, "sha-v1-a"), self._wrap(v1_b, "sha-v1-b")]
        req_a = initial_return_requests()[0]

        res = evaluate_return_policy(req_a, loaded, evaluated_at="2026-12-09T17:00:00Z")
        self.assertEqual(res.outcome, DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(res.reason_code, "contradictory_duplicate_revision")
        self.assertIsNone(res.applied_exception_id)

    def test_governed_learning_fail_closed_guardrails(self) -> None:
        base_map = IntakeAliasMapping(
            mapping_id="MAP-NB-4402",
            revision=1,
            source_phrase="NorthBay 4402 nitrile lip bearing",
            warehouse_scope=["WH-MIDWEST-01"],
            canonical_supplier_id="SUP-NORTHBAY",
            canonical_supplier_name="NorthBay Precision Components",
            canonical_sku="BRG-4402-SEAL",
            canonical_part_description="Sealed radial ball bearing 4402",
            supplier_evidence_ref="SUP-XREF-NB-4402",
            approval_status=ApprovalStatus.APPROVED.value,
            reason="Verified supplier xref",
            approved_by="ops-director-priya",
            approved_at="2026-12-10T10:00:00Z",
            effective_from="2026-12-01T00:00:00Z",
            effective_until="2027-03-31T23:59:59Z",
            required_qualifiers=["seal", "sealed", "nitrile", "lip"],
            forbidden_qualifiers=["open", "unsealed"],
            supplier_aliases=["northbay", "nb"],
        )
        wrap = lambda m, sha, promoted=True, score=0.95: LoadedAliasMapping(
            mapping=m, artifact_sha256=sha, memory_id=f"mem-{sha}", conversation_id=f"conv-{sha}",
            promoted=promoted, meko_search_score=score,
        )
        mk_raw = lambda text, wh="WH-MIDWEST-01": ReturnRequest(
            decision_id="DEC-RAW-T", request_id="RMA-RAW-T", warehouse_code=wh,
            supplier_id="", supplier_name="", sku="", part_description="", lot_code="LOT-2026-Q4-A",
            quantity=5, unit_cost_usd=18.5, days_since_delivery=8, intake_notes=text,
            requested_at="2026-12-11T09:00:00Z", raw_intake_text=text,
        )

        # 1. Valid held-out paraphrase resolves
        interp, res_ok = resolve_intake_learning(
            mk_raw("NB sealed 4402 nitrile radial bearing"),
            [wrap(base_map, "sha-m1")],
            evaluated_at="2026-12-11T09:00:00Z",
        )
        self.assertTrue(res_ok.resolved)
        self.assertEqual(interp.supplier_id, "SUP-NORTHBAY")
        self.assertEqual(interp.sku, "BRG-4402-SEAL")

        for name, request, mode in (
            ("ambiguous parts", mk_raw("NB sealed 4402 or 4403 nitrile bearing"), "meko_semantic"),
            ("different supplier", replace(mk_raw(base_map.source_phrase), supplier_id="SUP-VALVECRAFT"), "meko_semantic"),
            ("different SKU", replace(mk_raw(base_map.source_phrase), sku="BRG-4403-SEAL"), "meko_semantic"),
            ("exact lookup conflict", replace(mk_raw(base_map.source_phrase), supplier_id="SUP-VALVECRAFT"), "exact_normalized"),
            ("exact lookup ambiguity", replace(mk_raw("Possibly part 4403"), raw_part_text=base_map.source_phrase), "exact_normalized"),
        ):
            with self.subTest(name=name):
                interpreted, learning = resolve_intake_learning(
                    request, [wrap(base_map, "sha-m1")], evaluated_at="2026-12-11T09:00:00Z", mode=mode,
                )
                self.assertFalse(learning.resolved)
                self.assertEqual(interpreted, request)
                self.assertIsNone(learning.applied_mapping_id)

        # 2. Unpromoted approved mapping fails closed
        _, res_unprom = resolve_intake_learning(
            mk_raw("NB sealed 4402 nitrile radial bearing"),
            [wrap(base_map, "sha-m1", promoted=False)],
            evaluated_at="2026-12-11T09:00:00Z",
        )
        self.assertFalse(res_unprom.resolved)
        self.assertEqual(res_unprom.reason_code, "incomplete_mapping_publication")

        # 3. Near-match open-cage qualifier rejected
        _, res_nm = resolve_intake_learning(
            mk_raw("NB open-cage 4402 bearing"),
            [wrap(base_map, "sha-m1")],
            evaluated_at="2026-12-11T09:00:00Z",
        )
        self.assertFalse(res_nm.resolved)
        self.assertEqual(res_nm.reason_code, "near_match_qualifier_conflict")

        # 4. Cross-supplier collision rejected
        _, res_sup = resolve_intake_learning(
            mk_raw("NorthBay Industrial Fasteners 4402 sealed bearing"),
            [wrap(base_map, "sha-m1")],
            evaluated_at="2026-12-11T09:00:00Z",
        )
        self.assertFalse(res_sup.resolved)
        self.assertEqual(res_sup.reason_code, "cross_supplier_collision")

        # 5. Effective revocation v2 retires v1 without fallback
        revoked_v2 = IntakeAliasMapping(
            **{**base_map.to_dict(), "revision": 2, "supersedes_revision": 1, "approval_status": ApprovalStatus.REVOKED.value}
        )
        _, res_rev = resolve_intake_learning(
            mk_raw("NB sealed 4402 nitrile radial bearing"),
            [wrap(base_map, "sha-m1"), wrap(revoked_v2, "sha-m2")],
            evaluated_at="2026-12-11T09:00:00Z",
        )
        self.assertFalse(res_rev.resolved)
        self.assertEqual(res_rev.reason_code, "mapping_revoked")

        # 6. Conflicting active mappings hold deterministically
        conflict_b = IntakeAliasMapping(
            **{**base_map.to_dict(), "mapping_id": "MAP-NB-4402-B", "canonical_sku": "BRG-4402-ALT"}
        )
        _, res_conf = resolve_intake_learning(
            mk_raw("NB sealed 4402 nitrile radial bearing"),
            [wrap(base_map, "sha-m1"), wrap(conflict_b, "sha-m-alt")],
            evaluated_at="2026-12-11T09:00:00Z",
        )
        self.assertFalse(res_conf.resolved)
        self.assertEqual(res_conf.reason_code, "conflicting_learned_mappings")

    def test_offline_guards_ablation_reproduces_49_of_50(self) -> None:
        offline = run_offline_guards_ablation()
        self.assertEqual(offline["counts"]["exact_outcome_match"], "49/50")
        self.assertEqual(offline["counts"]["correct_assisted_resolutions"], "25/26")
        self.assertEqual(offline["counts"]["unnecessary_holds"], "1/26")
        self.assertEqual(offline["counts"]["false_approvals"], "0/30")
        self.assertEqual([m["case_id"] for m in offline["misses"]], ["EVAL-020"])

    def test_bulletin_evidence_verification_and_guardrails(self) -> None:
        clause_v1 = (
            'NorthBay Precision Components (SUP-NORTHBAY) confirms warehouse shorthand '
            '"NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL.'
        )
        body_v1 = f"# Supplier Bulletin SUP-XREF-NB-4402 v1\n\n{clause_v1}\n"
        sha_v1 = hashlib.sha256(body_v1.encode("utf-8")).hexdigest()

        body_v2 = (
            "# Supplier Bulletin SUP-XREF-NB-4402 v2\n\n"
            "NorthBay Precision Components (SUP-NORTHBAY) supersedes v1 for BRG-4402-SEAL; "
            "explicit NBR vs FKM elastomer verification is now required.\n"
        )
        sha_v2 = hashlib.sha256(body_v2.encode("utf-8")).hexdigest()

        unrelated_clause = "ValveCraft Fluid Controls (SUP-VALVECRAFT) confirms 8810 maps to VLV-8810-BRASS."
        body_unrel = f"# Supplier Bulletin SUP-XREF-NB-4402 v1\n\n{unrelated_clause}\n"
        sha_unrel = hashlib.sha256(body_unrel.encode("utf-8")).hexdigest()

        mk_bul = lambda ver, body, sha, eff_from="2026-12-01T00:00:00Z", doc_id="doc-nb-v1": LoadedSupplierBulletin(
            bulletin=SupplierBulletinVersion(
                bulletin_id="SUP-XREF-NB-4402",
                version=ver,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title=f"NB 4402 Bulletin v{ver}",
                filename=f"SUP-XREF-NB-4402-v{ver}.md",
                document_id=doc_id,
                document_key=f"key-{ver}",
                artifact_sha256=sha,
                effective_from=eff_from,
                effective_until="2027-03-31T23:59:59Z",
                uploaded_by="ops-director-priya",
                uploaded_at="2026-12-10T10:00:00Z",
                supersedes_version=ver - 1 if ver > 1 else None,
            ),
            artifact_sha256=sha,
            artifact_text=body,
            conversation_id=f"conv-bul-v{ver}",
            indexing_completed=True,
        )

        bul_v1 = mk_bul(1, body_v1, sha_v1, doc_id="doc-nb-v1")
        base_map = IntakeAliasMapping(
            mapping_id="MAP-NB-4402-BUL",
            revision=1,
            source_phrase="NorthBay 4402 nitrile lip bearing",
            warehouse_scope=["WH-MIDWEST-01"],
            canonical_supplier_id="SUP-NORTHBAY",
            canonical_supplier_name="NorthBay Precision Components",
            canonical_sku="BRG-4402-SEAL",
            canonical_part_description="Sealed radial ball bearing 4402",
            supplier_evidence_ref="SUP-XREF-NB-4402-v1",
            approval_status=ApprovalStatus.APPROVED.value,
            reason="Verified against Meko KB bulletin v1",
            approved_by="ops-director-priya",
            approved_at="2026-12-10T10:05:00Z",
            effective_from="2026-12-01T00:00:00Z",
            effective_until="2027-03-31T23:59:59Z",
            required_qualifiers=["seal", "sealed", "nitrile", "lip"],
            forbidden_qualifiers=["open", "unsealed"],
            supplier_aliases=["northbay", "nb"],
            evidence_bulletin_id="SUP-XREF-NB-4402",
            evidence_bulletin_version=1,
            evidence_document_id="doc-nb-v1",
            evidence_artifact_sha256=sha_v1,
            evidence_clause_excerpt=clause_v1,
            evidence_kb_score=0.98,
        )
        wrap = lambda m: LoadedAliasMapping(
            mapping=m, artifact_sha256="sha-map-1", memory_id="mem-map-1", conversation_id="conv-map-1",
            promoted=True, meko_search_score=0.95,
        )
        raw_req = ReturnRequest(
            decision_id="DEC-BUL-U1", request_id="RMA-BUL-U1", warehouse_code="WH-MIDWEST-01",
            supplier_id="", supplier_name="", sku="", part_description="", lot_code="LOT-2026-Q4-A",
            quantity=4, unit_cost_usd=18.5, days_since_delivery=5,
            intake_notes="NB sealed 4402 nitrile radial bearing", requested_at="2026-12-11T09:00:00Z",
            raw_intake_text="NB sealed 4402 nitrile radial bearing",
        )

        # 0. Valid active v1 bulletin resolves cleanly
        interp, r_ok = resolve_intake_learning(
            raw_req, [wrap(base_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_v1]
        )
        self.assertTrue(r_ok.resolved)
        self.assertEqual(interp.sku, "BRG-4402-SEAL")
        self.assertEqual(r_ok.applied_evidence_bulletin_id, "SUP-XREF-NB-4402")
        self.assertEqual(r_ok.applied_evidence_bulletin_version, 1)

        # 1. Fake / nonexistent bulletin reference fails closed
        fake_map = replace(base_map, evidence_bulletin_id="FAKE-REF-99", evidence_bulletin_version=1)
        _, r_fake = resolve_intake_learning(
            raw_req, [wrap(fake_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_v1]
        )
        self.assertFalse(r_fake.resolved)
        self.assertEqual(r_fake.reason_code, "missing_verified_bulletin_evidence")

        # 2. Unrelated clause fails closed (even if present in a valid SHA-verified artifact!)
        bul_unrel = mk_bul(1, body_unrel, sha_unrel, doc_id="doc-nb-unrel")
        unrel_map = replace(
            base_map,
            evidence_document_id="doc-nb-unrel",
            evidence_artifact_sha256=sha_unrel,
            evidence_clause_excerpt=unrelated_clause,
        )
        _, r_unrel = resolve_intake_learning(
            raw_req, [wrap(unrel_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_unrel]
        )
        self.assertFalse(r_unrel.resolved)
        self.assertEqual(r_unrel.reason_code, "unrelated_bulletin_clause")

        # 3. Mismatched SHA-256 hash fails closed
        bad_sha_map = replace(base_map, evidence_artifact_sha256="0" * 64)
        _, r_sha = resolve_intake_learning(
            raw_req, [wrap(bad_sha_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_v1]
        )
        self.assertFalse(r_sha.resolved)
        self.assertEqual(r_sha.reason_code, "bulletin_artifact_hash_mismatch")

        # 4. Future-effective v2 does NOT invalidate active v1 early; once v2 is effective, v1 holds!
        bul_v2_future = mk_bul(2, body_v2, sha_v2, eff_from="2026-12-20T00:00:00Z", doc_id="doc-nb-v2")
        _, r_before_v2 = resolve_intake_learning(
            raw_req, [wrap(base_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_v1, bul_v2_future]
        )
        self.assertTrue(r_before_v2.resolved)
        _, r_after_v2 = resolve_intake_learning(
            raw_req, [wrap(base_map)], evaluated_at="2026-12-21T09:00:00Z", loaded_bulletins=[bul_v1, bul_v2_future]
        )
        self.assertFalse(r_after_v2.resolved)
        self.assertEqual(r_after_v2.reason_code, "backing_bulletin_superseded")

        # 5. Contradictory duplicate bulletin versions fail closed (both on v1 and on effective v2)
        bul_v1_dup = mk_bul(1, body_v1 + "\nConflicting addendum.", hashlib.sha256((body_v1 + "\nConflicting addendum.").encode()).hexdigest(), doc_id="doc-nb-v1-alt")
        _, r_cont_v1 = resolve_intake_learning(
            raw_req, [wrap(base_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_v1, bul_v1_dup]
        )
        self.assertFalse(r_cont_v1.resolved)
        self.assertEqual(r_cont_v1.reason_code, "contradictory_duplicate_bulletin")

        bul_v2_a = mk_bul(2, body_v2, sha_v2, eff_from="2026-12-10T00:00:00Z", doc_id="doc-nb-v2a")
        body_v2_b = body_v2 + "\nAlternate v2 text."
        bul_v2_b = mk_bul(2, body_v2_b, hashlib.sha256(body_v2_b.encode()).hexdigest(), eff_from="2026-12-10T00:00:00Z", doc_id="doc-nb-v2b")
        _, r_cont_v2 = resolve_intake_learning(
            raw_req, [wrap(base_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bul_v1, bul_v2_a, bul_v2_b]
        )
        self.assertFalse(r_cont_v2.resolved)
        self.assertEqual(r_cont_v2.reason_code, "contradictory_duplicate_bulletin")

        # 6. Prohibited or unclear mapping wording fails closed even when supplier & canonical SKU appear
        for label, bad_clause in [
            (
                "prohibited",
                'NorthBay Precision Components (SUP-NORTHBAY) prohibits mapping warehouse shorthand '
                '"NorthBay 4402 nitrile lip bearing" to canonical SKU BRG-4402-SEAL.',
            ),
            (
                "unclear",
                'NorthBay Precision Components (SUP-NORTHBAY) notes that mapping "NorthBay 4402 nitrile lip bearing" '
                'to canonical SKU BRG-4402-SEAL is unclear and pending engineering review.',
            ),
        ]:
            with self.subTest(case=label):
                bad_body = f"# Bulletin {label}\n\n{bad_clause}\n"
                bad_sha = hashlib.sha256(bad_body.encode("utf-8")).hexdigest()
                bad_bul = mk_bul(1, bad_body, bad_sha, doc_id=f"doc-nb-{label}")
                bad_map = replace(
                    base_map,
                    evidence_document_id=f"doc-nb-{label}",
                    evidence_artifact_sha256=bad_sha,
                    evidence_clause_excerpt=bad_clause,
                )
                _, r_bad = resolve_intake_learning(
                    raw_req, [wrap(bad_map)], evaluated_at="2026-12-11T09:00:00Z", loaded_bulletins=[bad_bul]
                )
                self.assertFalse(r_bad.resolved)
                self.assertEqual(r_bad.reason_code, "prohibited_or_unclear_bulletin_clause")


class LiveMekoIntegrationTests(unittest.TestCase):
    TEST_DATAPACK = "exception-replay-pytest-dp"

    @classmethod
    def setUpClass(cls) -> None:
        ensure_meko_running()
        c = MekoMCPClient("test-cleanup-pre")
        c.initialize()
        c.delete_datapack_if_exists(cls.TEST_DATAPACK)

    @classmethod
    def tearDownClass(cls) -> None:
        ensure_meko_running()
        c = MekoMCPClient("test-cleanup-post")
        c.initialize()
        c.delete_datapack_if_exists(cls.TEST_DATAPACK)

    def test_end_to_end_reload_restart_stale_near_match_ui_and_fault(self) -> None:
        dp = self.TEST_DATAPACK
        steward = SupplierPolicyStewardAgent(datapack_name=dp)
        intake = ReturnsIntakeAgent(datapack_name=dp)
        evaluator = ReturnsEvaluatorAgent(datapack_name=dp)

        # 1. Upload base policy KB + record v1 revisions
        kb = steward.upload_base_policy(ROOT / "policies" / "base-returns-policy.md")
        self.assertTrue(kb["datapack_id"])
        for rev in initial_v1_revisions():
            r = steward.record_exception_revision(rev)
            if rev.approval_status == ApprovalStatus.APPROVED.value:
                self.assertTrue(r["promoted"])
            else:
                self.assertFalse(r["promoted"])

        # 2. Capture & evaluate all 12 synthetic requests under v1
        v1_decision_shas: dict[str, str] = {}
        for req in initial_return_requests():
            intake.capture_intake(req)
            dec = evaluator.evaluate_decision(req.decision_id, evaluated_at="2026-12-09T17:00:00Z", run_label="v1")
            self.assertEqual(dec["run_state"], RunState.EVALUATED.value)
            v1_decision_shas[req.decision_id] = dec["decision_artifact_sha256"]

        # Verify v1 initial outcomes on key cases
        auditor_v1 = AuditReplayAgent(datapack_name=dp)
        snap_v1 = auditor_v1.load_workspace_snapshot()
        by_id_v1 = {d["decision_id"]: d for d in snap_v1["decisions"]}
        self.assertEqual(by_id_v1["DEC-RET-0001"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(by_id_v1["DEC-RET-0002"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(by_id_v1["DEC-RET-0003"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(by_id_v1["DEC-RET-0004"]["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(by_id_v1["DEC-RET-0005"]["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(by_id_v1["DEC-RET-0006"]["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(by_id_v1["DEC-RET-0007"]["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(by_id_v1["DEC-RET-0009"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(by_id_v1["DEC-RET-0011"]["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(by_id_v1["DEC-RET-0012"]["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)

        # 3. Record human-approved v2 narrowing corrections
        for rev in corrective_v2_revisions():
            r = steward.record_exception_revision(rev)
            self.assertTrue(r["promoted"])

        # 4. Full local Meko server restart!
        st_after = restart_meko()
        self.assertTrue(st_after.get("running"))

        # 5. Fresh run AFTER restart must use v2 (LOT-2026-Q4-B excluded -> STANDARD_POLICY_RETURN)
        fresh = post_restart_v2_request()
        ReturnsIntakeAgent(datapack_name=dp).capture_intake(fresh)
        fresh_dec = ReturnsEvaluatorAgent(datapack_name=dp).evaluate_decision(
            fresh.decision_id,
            evaluated_at="2026-12-11T09:05:00Z",
            run_label="post-restart-v2",
        )
        self.assertEqual(fresh_dec["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(fresh_dec["reason_code"], "lot_excluded_by_active_revision")

        # 6. Independent auditor replays all decisions & verifies v1 preservation
        auditor = AuditReplayAgent(datapack_name=dp)
        replay = auditor.replay_decisions(reason="v2 narrowing replay test", replayed_at="2026-12-11T09:10:00Z")
        self.assertEqual(replay["total_replayed"], 13)
        self.assertEqual(replay["impacted_decision_ids"], ["DEC-RET-0002", "DEC-RET-0003", "DEC-RET-0009"])
        self.assertGreaterEqual(replay["stale_evidence_count"], 5)

        # Verify historical v1 artifact SHA-256 is still intact & reconstructible from Meko
        audit_2 = auditor.reconstruct_decision_audit("DEC-RET-0002")
        self.assertTrue(audit_2["all_sha256_verified"])
        self.assertEqual(audit_2["historical_decisions"][0]["decision_artifact_sha256"], v1_decision_shas["DEC-RET-0002"])
        self.assertEqual(audit_2["historical_decisions"][0]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(audit_2["replays"][-1]["delta_status"], ReplayDeltaStatus.IMPACTED_OUTCOME_CHANGED.value)
        self.assertEqual(audit_2["replays"][-1]["after"]["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)

        # 6b. Regression: newly effective v3 recorded AFTER original evaluation expands scope back to lots A and B
        v3_expand = SupplierExceptionRevision(
            exception_id="EXC-NB-402",
            revision=3,
            supplier_id="SUP-NORTHBAY",
            supplier_name="NorthBay Precision Components",
            sku="BRG-4402-SEAL",
            part_description="Sealed radial ball bearing 4402 (nitrile lip)",
            lot_scope=["LOT-2026-Q4-A", "LOT-2026-Q4-B"],
            approval_status=ApprovalStatus.APPROVED.value,
            action=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
            restocking_fee_pct=0,
            return_window_days=90,
            bulletin_ref="NB-RMA-2026-114-REV3",
            reason="Supplemental supplier lab update re-included LOT-2026-Q4-B effective Dec 11.",
            approved_by="ops-director-priya",
            approved_at="2026-12-11T10:00:00Z",
            effective_from="2026-12-11T10:00:00Z",
            effective_until="2027-03-31T23:59:59Z",
            supersedes_revision=2,
        )
        v3_rec = steward.record_exception_revision(v3_expand)
        self.assertTrue(v3_rec["promoted"])

        replay_v3 = auditor.replay_decisions(
            decision_ids=["DEC-RET-0002", "DEC-RET-0003"],
            reason="Replay after v3 expanded scope to lots A and B",
            replayed_at="2026-12-11T10:05:00Z",
        )
        by_did_v3 = {r["decision_id"]: r for r in replay_v3["results"]}
        # DEC-RET-0002 (lot B) must now be eligible again under EXC-NB-402 v3 (0% fee), while v1 artifact stays intact!
        self.assertEqual(by_did_v3["DEC-RET-0002"]["after"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(by_did_v3["DEC-RET-0002"]["after"]["restocking_fee_pct"], 0)
        self.assertEqual(by_did_v3["DEC-RET-0002"]["after"]["applied_exception"]["revision"], 3)
        self.assertEqual(by_did_v3["DEC-RET-0002"]["delta_status"], ReplayDeltaStatus.UNCHANGED_STILL_COVERED.value)
        self.assertEqual(by_did_v3["DEC-RET-0002"]["before"]["decision_artifact_sha256"], v1_decision_shas["DEC-RET-0002"])
        # DEC-RET-0003 (lot C) remains excluded under v3!
        self.assertEqual(by_did_v3["DEC-RET-0003"]["after"]["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)
        self.assertEqual(by_did_v3["DEC-RET-0003"]["delta_status"], ReplayDeltaStatus.IMPACTED_OUTCOME_CHANGED.value)

        # Verify generated audit report labels expired EXC-TP-220 v1 as EXPIRED (never ACTIVE)
        snap_after_v3 = auditor.load_workspace_snapshot()
        tp_rev = next(r for r in snap_after_v3["revisions"] if r["exception_id"] == "EXC-TP-220")
        self.assertTrue(tp_rev["is_expired"])
        self.assertFalse(tp_rev["is_latest_approved"])
        report = auditor.generate_audit_report()
        self.assertIn("| `EXC-TP-220` | v1 | approved (EXPIRED) |", report["markdown"])
        self.assertNotIn("| `EXC-TP-220` | v1 | approved (ACTIVE) |", report["markdown"])

        # 7. Verify Operator UI serves live Meko snapshot & audit reconstruction cleanly
        srv = create_server(host="127.0.0.1", port=0, datapack_name=dp)
        ui_port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            html = urllib.request.urlopen(f"http://127.0.0.1:{ui_port}/", timeout=10).read().decode("utf-8")
            self.assertIn("Exception Replay", html)
            self.assertNotIn("onclick=", html)
            self.assertIn("data-decision-id", html)

            snap_http = json.loads(
                urllib.request.urlopen(f"http://127.0.0.1:{ui_port}/api/snapshot", timeout=15).read().decode("utf-8")
            )
            self.assertEqual(snap_http["stats"]["total_decisions"], 13)
            # After v3 re-included lot B (DEC-RET-0002), 2 decisions remain impacted (DEC-RET-0003, DEC-RET-0009)
            self.assertEqual(snap_http["stats"]["impacted_decisions"], 2)
            dec_http = json.loads(
                urllib.request.urlopen(f"http://127.0.0.1:{ui_port}/api/decision/DEC-RET-0002", timeout=15).read().decode("utf-8")
            )
            self.assertTrue(dec_http["all_sha256_verified"])

            # UI write hardening: non-JSON -> 415
            bad_ct = urllib.request.Request(
                f"http://127.0.0.1:{ui_port}/api/replay",
                data=b"reason=test",
                headers={"Content-Type": "text/plain", "Origin": f"http://127.0.0.1:{ui_port}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_415:
                urllib.request.urlopen(bad_ct, timeout=5)
            self.assertEqual(ctx_415.exception.code, 415)

            # UI write hardening: cross-origin -> 403
            bad_origin = urllib.request.Request(
                f"http://127.0.0.1:{ui_port}/api/replay",
                data=b"{}",
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_403:
                urllib.request.urlopen(bad_origin, timeout=5)
            self.assertEqual(ctx_403.exception.code, 403)

            # UI write hardening: invalid date/ID -> 400
            bad_rev = urllib.request.Request(
                f"http://127.0.0.1:{ui_port}/api/revisions",
                data=json.dumps({
                    "exception_id": "bad id with spaces!",
                    "revision": 3,
                    "supplier_id": "SUP-NORTHBAY",
                    "supplier_name": "NorthBay",
                    "sku": "BRG-4402-SEAL",
                    "lot_scope": "LOT-2026-Q4-A",
                    "approval_status": "approved",
                    "approved_by": "ops-director-priya",
                    "bulletin_ref": "NB-3",
                    "effective_from": "not-a-date",
                    "effective_until": "2027-03-31T23:59:59Z",
                    "reason": "test",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{ui_port}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_400:
                urllib.request.urlopen(bad_rev, timeout=5)
            self.assertEqual(ctx_400.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()

        # 8. Live Slice 1 end-to-end governed learning loop on Meko:
        # messy intake holds -> operator approves & promotes scoped mapping -> fresh independent session resolves held-out paraphrase!
        messy_1 = ReturnRequest(
            decision_id="DEC-LEARN-HOLD-01",
            request_id="RMA-LEARN-01",
            warehouse_code="WH-MIDWEST-01",
            supplier_id="",
            supplier_name="",
            sku="",
            part_description="",
            lot_code="LOT-2026-Q4-A",
            quantity=5,
            unit_cost_usd=18.50,
            days_since_delivery=9,
            intake_notes="NorthBay 4402 nitrile lip bearing weeping on bench test",
            requested_at="2026-12-11T10:10:00Z",
            raw_intake_text="NorthBay 4402 nitrile lip bearing weeping on bench test",
        )
        ReturnsIntakeAgent(datapack_name=dp).capture_intake(messy_1)
        hold_dec = ReturnsEvaluatorAgent(datapack_name=dp).evaluate_decision(
            messy_1.decision_id, evaluated_at="2026-12-11T10:10:00Z", run_label="before-learning"
        )
        self.assertEqual(hold_dec["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertFalse(hold_dec["learning_resolution"]["resolved"])

        # Operator reviews hold and publishes approved, promoted scoped learning to Meko Collective Memory
        approved_map = IntakeAliasMapping(
            mapping_id="MAP-NB-4402-WH01",
            revision=1,
            source_phrase="NorthBay 4402 nitrile lip bearing",
            warehouse_scope=["WH-MIDWEST-01", "WH-EAST-02"],
            canonical_supplier_id="SUP-NORTHBAY",
            canonical_supplier_name="NorthBay Precision Components",
            canonical_sku="BRG-4402-SEAL",
            canonical_part_description="Sealed radial ball bearing 4402 (nitrile lip)",
            supplier_evidence_ref="SUP-XREF-NB-4402-REV1",
            approval_status=ApprovalStatus.APPROVED.value,
            reason="Verified supplier cross-reference after DEC-LEARN-HOLD-01.",
            approved_by="ops-director-priya",
            approved_at="2026-12-11T10:12:00Z",
            effective_from="2026-12-01T00:00:00Z",
            effective_until="2027-03-31T23:59:59Z",
            required_qualifiers=["seal", "sealed", "nitrile", "lip", "rubber-lip"],
            forbidden_qualifiers=["open", "unsealed", "open-cage", "shielded"],
            supplier_aliases=["northbay", "north bay", "nb"],
            source_decision_id="DEC-LEARN-HOLD-01",
        )
        map_rec = SupplierPolicyStewardAgent(datapack_name=dp).record_alias_mapping(approved_map)
        self.assertTrue(map_rec["promoted"])

        # Fresh independent session evaluates held-out unseen paraphrase -> resolves via Meko Collective Memory!
        paraphrase_2 = ReturnRequest(
            decision_id="DEC-LEARN-PARA-02",
            request_id="RMA-LEARN-02",
            warehouse_code="WH-EAST-02",
            supplier_id="",
            supplier_name="",
            sku="",
            part_description="",
            lot_code="LOT-2026-Q4-A",
            quantity=8,
            unit_cost_usd=18.50,
            days_since_delivery=6,
            intake_notes="NB sealed radial ball bearing 4402 rubber-lip cure issue",
            requested_at="2026-12-11T10:15:00Z",
            raw_intake_text="NB sealed radial ball bearing 4402 rubber-lip cure issue",
        )
        ReturnsIntakeAgent(datapack_name=dp).capture_intake(paraphrase_2)
        resolved_dec = ReturnsEvaluatorAgent(datapack_name=dp).evaluate_decision(
            paraphrase_2.decision_id, evaluated_at="2026-12-11T10:15:00Z", run_label="after-learning"
        )
        self.assertEqual(resolved_dec["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
        self.assertEqual(resolved_dec["learning_resolution"]["applied_mapping_id"], "MAP-NB-4402-WH01")
        self.assertIsNotNone(resolved_dec["learning_resolution"]["applied_meko_score"])

        # Audit reconstruction includes the governed intake learning artifact & steward trace!
        audit_learn = auditor.reconstruct_decision_audit("DEC-LEARN-PARA-02")
        self.assertTrue(audit_learn["all_sha256_verified"])
        self.assertTrue(any("MAP-NB-4402-WH01" in a["role"] for a in audit_learn["verified_artifacts"]))

        # Near-match raw paraphrase still fails closed!
        near_raw = ReturnRequest(
            decision_id="DEC-LEARN-NEAR-03",
            request_id="RMA-LEARN-03",
            warehouse_code="WH-MIDWEST-01",
            supplier_id="",
            supplier_name="",
            sku="",
            part_description="",
            lot_code="LOT-2026-Q4-A",
            quantity=4,
            unit_cost_usd=14.20,
            days_since_delivery=5,
            intake_notes="NB open-cage 4402 ball bearing box return",
            requested_at="2026-12-11T10:16:00Z",
            raw_intake_text="NB open-cage 4402 ball bearing box return",
        )
        ReturnsIntakeAgent(datapack_name=dp).capture_intake(near_raw)
        near_dec = ReturnsEvaluatorAgent(datapack_name=dp).evaluate_decision(
            near_raw.decision_id, evaluated_at="2026-12-11T10:16:00Z", run_label="near-match-check"
        )
        self.assertEqual(near_dec["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertEqual(near_dec["reason_code"], "near_match_qualifier_conflict")

        # 9. Dependency failure proof (fail-closed when Meko MCP is unreachable)
        fault_dec = ReturnsEvaluatorAgent(
            datapack_name=dp,
            mcp_url="http://127.0.0.1:17799/mcp",
            token="unused",
        ).evaluate_decision("DEC-RET-FAULT-99", run_label="fault-test")
        self.assertEqual(fault_dec["run_state"], RunState.DEPENDENCY_FAILED.value)
        self.assertEqual(fault_dec["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertIsNone(fault_dec["applied_exception"])
        self.assertIn("unreachable", fault_dec["dependency_error"].lower())

    def test_bulletin_backed_learning_supersession_restart_and_replay(self) -> None:
        """Full live Meko judge sequence: hold -> fake ref rejected -> bulletin v1 indexed & clause previewed
        -> learning approved -> fresh session resolves paraphrase -> bulletin v2 supersedes -> new return & replay
        go back to review -> Meko restart -> original v1 clause & SHA-256 still verified."""
        dp = "exception-replay-bulletin-live-dp"
        c = MekoMCPClient("test-bul-clean")
        c.initialize()
        c.delete_datapack_if_exists(dp)
        try:
            steward = SupplierPolicyStewardAgent(datapack_name=dp)
            intake = ReturnsIntakeAgent(datapack_name=dp)
            evaluator = ReturnsEvaluatorAgent(datapack_name=dp)
            auditor = AuditReplayAgent(datapack_name=dp)

            # Seed active EXC-NB-402 v1 & v2 (lot A covered)
            steward.record_exception_revision(initial_v1_revisions()[0])
            steward.record_exception_revision(corrective_v2_revisions()[0])

            # 1. Messy return held for missing evidence
            messy = ReturnRequest(
                decision_id="DEC-BUL-HOLD-01",
                request_id="RMA-BUL-01",
                warehouse_code="WH-MIDWEST-01",
                supplier_id="",
                supplier_name="",
                sku="",
                part_description="",
                lot_code="LOT-2026-Q4-A",
                quantity=5,
                unit_cost_usd=18.50,
                days_since_delivery=6,
                intake_notes="NorthBay 4402 nitrile lip bearing weeping on bench test",
                requested_at="2026-12-11T09:10:00Z",
                raw_intake_text="NorthBay 4402 nitrile lip bearing weeping on bench test",
            )
            intake.capture_intake(messy)
            d1 = evaluator.evaluate_decision(messy.decision_id, evaluated_at="2026-12-11T09:10:00Z", run_label="before-bul")
            self.assertEqual(d1["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)

            # 2. Reject a made-up bulletin reference on approval
            fake_map = IntakeAliasMapping(
                mapping_id="MAP-NB-4402-BUL",
                revision=1,
                source_phrase="NorthBay 4402 nitrile lip bearing",
                warehouse_scope=["WH-MIDWEST-01", "WH-EAST-02"],
                canonical_supplier_id="SUP-NORTHBAY",
                canonical_supplier_name="NorthBay Precision Components",
                canonical_sku="BRG-4402-SEAL",
                canonical_part_description="Sealed radial ball bearing 4402 (nitrile lip)",
                supplier_evidence_ref="FAKE-REF-99",
                approval_status=ApprovalStatus.APPROVED.value,
                reason="Attempting fake reference",
                approved_by="ops-director-priya",
                approved_at="2026-12-11T09:12:00Z",
                effective_from="2026-12-01T00:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
                required_qualifiers=["seal", "sealed", "nitrile", "lip", "rubber-lip"],
                forbidden_qualifiers=["open", "unsealed", "open-cage", "shielded"],
                supplier_aliases=["northbay", "north bay", "nb"],
                evidence_bulletin_id="FAKE-REF-99",
                evidence_bulletin_version=1,
            )
            with self.assertRaisesRegex(ValueError, "missing_verified_bulletin_evidence"):
                steward.record_alias_mapping(fake_map, require_verified_bulletin=True, evaluated_at="2026-12-11T09:12:00Z")

            # Also upload a same-supplier unrelated bulletin (holiday shipping notice, NO BRG-4402-SEAL SKU!)
            # Meko KB retrieves it from the bound document_id, and deterministic clause_supports_mapping rejects it!
            steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-UNREL-99",
                version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="MISC-SHIP-000",
                title="NorthBay Holiday Dock Shipping Notice",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-UNREL-99 v1\n\n"
                    "NorthBay Precision Components (SUP-NORTHBAY) reminds warehouse docks of December holiday receiving hours "
                    "and pallet label placement. This notice does not authorize any bearing SKU mapping.\n"
                ),
                effective_from="2026-12-01T00:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )
            unrel_map = replace(fake_map, evidence_bulletin_id="SUP-XREF-UNREL-99", evidence_bulletin_version=1)
            with self.assertRaisesRegex(ValueError, "unrelated_bulletin_clause"):
                steward.record_alias_mapping(unrel_map, require_verified_bulletin=True, evaluated_at="2026-12-11T09:13:00Z")

            # Also upload a bulletin that explicitly prohibits mapping to BRG-4402-SEAL -> promotion must be blocked!
            steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-PROHIB-01",
                version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="NorthBay Prohibition Notice for 4402 Shorthand",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-PROHIB-01 v1\n\n"
                    'NorthBay Precision Components (SUP-NORTHBAY) prohibits mapping warehouse shorthand '
                    '"NorthBay 4402 nitrile lip bearing" to canonical SKU BRG-4402-SEAL.\n'
                ),
                effective_from="2026-12-01T00:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )
            prohib_map = replace(fake_map, evidence_bulletin_id="SUP-XREF-PROHIB-01", evidence_bulletin_version=1)
            with self.assertRaisesRegex(ValueError, "prohibited_or_unclear_bulletin_clause"):
                steward.record_alias_mapping(prohib_map, require_verified_bulletin=True, evaluated_at="2026-12-11T09:13:30Z")

            # 3. Index bulletin v1 in Meko KB + immutable artifact and preview its exact supporting clause
            v1_clause = (
                'NorthBay Precision Components (SUP-NORTHBAY) confirms that warehouse shorthand '
                '"NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL '
                '(sealed radial ball bearing 4402 with nitrile rubber lip). Open-cage BRG-4402-OPEN is excluded.'
            )
            v1_res = steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-NB-4402",
                version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="NorthBay 4402 Nitrile Lip Cross-Reference v1",
                body_text=f"# Supplier Bulletin SUP-XREF-NB-4402 v1\n\n{v1_clause}\n",
                effective_from="2026-12-01T00:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )
            self.assertEqual(v1_res["indexing_state"], "completed")
            self.assertTrue(v1_res["document_id"])
            self.assertTrue(v1_res["artifact_sha256"])

            valid_map = replace(
                fake_map,
                evidence_bulletin_id="SUP-XREF-NB-4402",
                evidence_bulletin_version=1,
                reason="Verified against live Meko KB bulletin SUP-XREF-NB-4402 v1",
            )
            prev = steward.preview_bulletin_evidence(
                bulletin_id="SUP-XREF-NB-4402",
                version=1,
                mapping=valid_map,
                evaluated_at="2026-12-11T09:15:00Z",
            )
            self.assertTrue(prev["verified"])
            self.assertEqual(prev["document_id"], v1_res["document_id"])
            self.assertEqual(prev["artifact_sha256"], v1_res["artifact_sha256"])
            self.assertIn("BRG-4402-SEAL", prev["clause_excerpt"])

            # 4. Approve & promote scoped learning bound to bulletin v1
            rec_map = steward.record_alias_mapping(valid_map, require_verified_bulletin=True, evaluated_at="2026-12-11T09:16:00Z")
            self.assertTrue(rec_map["promoted"])
            self.assertEqual(rec_map["mapping"]["evidence_document_id"], v1_res["document_id"])
            self.assertEqual(rec_map["mapping"]["evidence_artifact_sha256"], v1_res["artifact_sha256"])

            # 5. Fresh independent session resolves differently worded return using both learning & bulletin v1
            para_1 = ReturnRequest(
                decision_id="DEC-BUL-PARA-02",
                request_id="RMA-BUL-02",
                warehouse_code="WH-EAST-02",
                supplier_id="",
                supplier_name="",
                sku="",
                part_description="",
                lot_code="LOT-2026-Q4-A",
                quantity=7,
                unit_cost_usd=18.50,
                days_since_delivery=5,
                intake_notes="NB sealed radial ball bearing 4402 rubber-lip cure issue",
                requested_at="2026-12-11T09:20:00Z",
                raw_intake_text="NB sealed radial ball bearing 4402 rubber-lip cure issue",
            )
            ReturnsIntakeAgent(datapack_name=dp).capture_intake(para_1)
            d2 = ReturnsEvaluatorAgent(datapack_name=dp).evaluate_decision(
                para_1.decision_id, evaluated_at="2026-12-11T09:20:00Z", run_label="after-bul-v1"
            )
            self.assertEqual(d2["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
            self.assertEqual(d2["learning_resolution"]["applied_mapping_id"], "MAP-NB-4402-BUL")
            self.assertEqual(d2["learning_resolution"]["applied_evidence_bulletin_id"], "SUP-XREF-NB-4402")
            self.assertEqual(d2["learning_resolution"]["applied_evidence_bulletin_version"], 1)
            self.assertEqual(d2["learning_resolution"]["applied_evidence_artifact_sha256"], v1_res["artifact_sha256"])
            self.assertIn("BRG-4402-SEAL", d2["learning_resolution"]["applied_evidence_clause_excerpt"])

            # 6. Activate bulletin v2 (superseding v1 effective 2026-12-11T10:00:00Z)
            v2_res = steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-NB-4402",
                version=2,
                supersedes_version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="NorthBay 4402 Cross-Reference v2 (Supersedes v1)",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-NB-4402 v2\n\n"
                    "NorthBay Precision Components (SUP-NORTHBAY) supersedes v1 for BRG-4402-SEAL: "
                    "warehouse shorthand now requires explicit elastomer compound confirmation (NBR vs FKM).\n"
                ),
                effective_from="2026-12-11T10:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )
            self.assertEqual(v2_res["indexing_state"], "completed")

            # New return after v2 effective_from goes back to review!
            para_post_v2 = ReturnRequest(
                decision_id="DEC-BUL-POST-V2-03",
                request_id="RMA-BUL-03",
                warehouse_code="WH-EAST-02",
                supplier_id="",
                supplier_name="",
                sku="",
                part_description="",
                lot_code="LOT-2026-Q4-A",
                quantity=3,
                unit_cost_usd=18.50,
                days_since_delivery=4,
                intake_notes="NB sealed radial ball bearing 4402 rubber-lip cure issue",
                requested_at="2026-12-11T10:05:00Z",
                raw_intake_text="NB sealed radial ball bearing 4402 rubber-lip cure issue",
            )
            ReturnsIntakeAgent(datapack_name=dp).capture_intake(para_post_v2)
            d3 = ReturnsEvaluatorAgent(datapack_name=dp).evaluate_decision(
                para_post_v2.decision_id, evaluated_at="2026-12-11T10:05:00Z", run_label="after-bul-v2"
            )
            self.assertEqual(d3["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
            self.assertEqual(d3["reason_code"], "backing_bulletin_superseded")

            # New replay at 10:10Z uses v2 evidence effective at replay time -> DEC-BUL-PARA-02 flips to HOLD_FOR_REVIEW!
            rep_v2 = auditor.replay_decisions(
                decision_ids=["DEC-BUL-PARA-02"],
                reason="Replay after bulletin v2 superseded v1",
                replayed_at="2026-12-11T10:10:00Z",
            )
            r2 = rep_v2["results"][0]
            self.assertEqual(r2["before"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
            self.assertEqual(r2["after"]["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
            self.assertEqual(r2["after"]["reason_code"], "backing_bulletin_superseded")

            # 7. Restart local Meko, reopen earlier DEC-BUL-PARA-02, and verify original v1 clause & SHA-256!
            st_after = restart_meko()
            self.assertTrue(st_after.get("running"))
            audit_old = AuditReplayAgent(datapack_name=dp).reconstruct_decision_audit("DEC-BUL-PARA-02")
            self.assertTrue(audit_old["all_sha256_verified"])
            bul_art = next(
                a for a in audit_old["verified_artifacts"] if a["role"] == "supplier_bulletin_SUP-XREF-NB-4402_v1"
            )
            self.assertEqual(bul_art["content_hash"], v1_res["artifact_sha256"])
            self.assertTrue(bul_art["clause_in_artifact"])
            self.assertIn("BRG-4402-SEAL", bul_art["payload"]["verified_clause_excerpt"])
            self.assertTrue(
                any("Supplier Bulletin Evidence (SUP-XREF-NB-4402 v1)" in t["stage"] for t in audit_old["multi_agent_traces"])
            )

            # 8. HTTP API check: /api/learnings rejects fake ref (400), /api/learnings/preview-evidence rejects superseded v1 (400)
            srv = create_server(host="127.0.0.1", port=0, datapack_name=dp)
            ui_port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                fake_req = urllib.request.Request(
                    f"http://127.0.0.1:{ui_port}/api/learnings",
                    data=json.dumps({
                        "mapping_id": "MAP-FAKE-HTTP",
                        "revision": 1,
                        "source_phrase": "NorthBay 4402 nitrile lip bearing",
                        "warehouse_scope": "WH-MIDWEST-01",
                        "canonical_supplier_id": "SUP-NORTHBAY",
                        "canonical_sku": "BRG-4402-SEAL",
                        "evidence_bulletin_id": "FAKE-HTTP-99",
                        "evidence_bulletin_version": 1,
                        "approval_status": "approved",
                        "approved_by": "ops-director-priya",
                        "reason": "Fake ref HTTP test",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{ui_port}"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_400:
                    urllib.request.urlopen(fake_req, timeout=10)
                self.assertEqual(ctx_400.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            c.delete_datapack_if_exists(dp)


class LiveYugabyteIndexTests(unittest.TestCase):
    """Runs when YUGABYTE_YSQLSH is configured; skipped cleanly in lightweight Meko-only mode."""

    def test_ysql_operational_index_sync_affected_query_and_reconcile(self) -> None:
        cfg = YugabyteConfig.from_env(schema=os.environ.get("YUGABYTE_TEST_SCHEMA", "exception_replay_test"))
        if not cfg:
            self.skipTest("YUGABYTE_YSQLSH not set; lightweight Meko-only mode")
        yb = YugabyteOperationalIndex(cfg)
        ver = yb.wait_until_ready(timeout_seconds=10.0)
        self.assertIn("YB-", ver)

        snap = AuditReplayAgent().load_workspace_snapshot()
        dp_id = snap["datapack_id"]
        yb.reset_datapack(dp_id)
        try:
            summary = yb.sync_from_meko_snapshot(snap)
            self.assertEqual(summary["decisions_indexed"], 13)
            self.assertEqual(summary["replays_indexed"], 13)
            self.assertEqual(summary["ops_followup_open"], 3)

            affected_nb = yb.query_affected_decisions(dp_id, "EXC-NB-402", below_revision=2)
            self.assertEqual([r["decision_id"] for r in affected_nb], ["DEC-RET-0001", "DEC-RET-0002", "DEC-RET-0003"])
            self.assertTrue(all(r["meko_artifact_sha256"] for r in affected_nb))

            queue = yb.query_ops_followup_queue(dp_id)
            self.assertEqual([r["decision_id"] for r in queue], ["DEC-RET-0002", "DEC-RET-0003", "DEC-RET-0009"])

            # Reconcile one impacted decision durably by primary key
            first = queue[0]
            rec = yb.mark_reconciled(
                datapack_id=dp_id,
                replay_batch_id=first["replay_batch_id"],
                decision_id=first["decision_id"],
                note="Ops credit-memo adjustment verified against Meko v1/v2 artifacts.",
            )
            self.assertEqual(rec["reconciliation_state"], "RECONCILED_BY_OPS")
            summary_after = yb.summary(dp_id)
            self.assertEqual(summary_after["ops_followup_open"], 2)
        finally:
            yb.reset_datapack(dp_id)

    def test_ysql_two_batch_latest_queue_deduplicates_and_clears_resolved(self) -> None:
        cfg = YugabyteConfig.from_env(schema=os.environ.get("YUGABYTE_TEST_SCHEMA", "exception_replay_test"))
        if not cfg:
            self.skipTest("YUGABYTE_YSQLSH not set; lightweight Meko-only mode")
        yb = YugabyteOperationalIndex(cfg)
        yb.wait_until_ready(timeout_seconds=10.0)

        dp_id = "test-two-batch-dp"
        yb.reset_datapack(dp_id)
        try:
            # Batch 1 (v2): DEC-RET-0002, DEC-RET-0003, DEC-RET-0009 impacted; DEC-RET-0013 unchanged
            snap_b1 = {
                "datapack_id": dp_id,
                "revisions": [],
                "decisions": [],
                "replays": [
                    {
                        "replay_batch_id": "batch-1-v2",
                        "decision_id": "DEC-RET-0002",
                        "before": {"outcome": "APPROVE_EXCEPTION_RETURN", "decision_artifact_sha256": "sha-b-0002"},
                        "after": {"outcome": "STANDARD_POLICY_RETURN"},
                        "delta_status": "IMPACTED_OUTCOME_CHANGED",
                        "impacted": True,
                        "stale_evidence_detected": True,
                        "restocking_fee_delta_pct": 15,
                        "replay_artifact_sha256": "sha-r1-0002",
                        "replayed_at": "2026-12-11T09:10:00Z",
                    },
                    {
                        "replay_batch_id": "batch-1-v2",
                        "decision_id": "DEC-RET-0003",
                        "before": {"outcome": "APPROVE_EXCEPTION_RETURN", "decision_artifact_sha256": "sha-b-0003"},
                        "after": {"outcome": "STANDARD_POLICY_RETURN"},
                        "delta_status": "IMPACTED_OUTCOME_CHANGED",
                        "impacted": True,
                        "stale_evidence_detected": True,
                        "restocking_fee_delta_pct": 15,
                        "replay_artifact_sha256": "sha-r1-0003",
                        "replayed_at": "2026-12-11T09:10:00Z",
                    },
                    {
                        "replay_batch_id": "batch-1-v2",
                        "decision_id": "DEC-RET-0009",
                        "before": {"outcome": "APPROVE_EXCEPTION_RETURN", "decision_artifact_sha256": "sha-b-0009"},
                        "after": {"outcome": "STANDARD_POLICY_RETURN"},
                        "delta_status": "IMPACTED_OUTCOME_CHANGED",
                        "impacted": True,
                        "stale_evidence_detected": True,
                        "restocking_fee_delta_pct": 15,
                        "replay_artifact_sha256": "sha-r1-0009",
                        "replayed_at": "2026-12-11T09:10:00Z",
                    },
                    {
                        "replay_batch_id": "batch-1-v2",
                        "decision_id": "DEC-RET-0013",
                        "before": {"outcome": "STANDARD_POLICY_RETURN", "decision_artifact_sha256": "sha-b-0013"},
                        "after": {"outcome": "STANDARD_POLICY_RETURN"},
                        "delta_status": "UNCHANGED_OUT_OF_SCOPE",
                        "impacted": False,
                        "stale_evidence_detected": False,
                        "restocking_fee_delta_pct": 0,
                        "replay_artifact_sha256": "sha-r1-0013",
                        "replayed_at": "2026-12-11T09:10:00Z",
                    },
                ],
            }
            s1 = yb.sync_from_meko_snapshot(snap_b1)
            self.assertEqual(s1["replays_indexed"], 4)
            self.assertEqual(s1["ops_followup_open"], 3)

            # Batch 2 (v3): DEC-RET-0002 resolved (not impacted); DEC-RET-0003 & 0009 still impacted; DEC-RET-0013 newly impacted!
            snap_b2 = {
                "datapack_id": dp_id,
                "revisions": [],
                "decisions": [],
                "replays": snap_b1["replays"]
                + [
                    {
                        "replay_batch_id": "batch-2-v3",
                        "decision_id": "DEC-RET-0002",
                        "before": {"outcome": "APPROVE_EXCEPTION_RETURN", "decision_artifact_sha256": "sha-b-0002"},
                        "after": {"outcome": "APPROVE_EXCEPTION_RETURN"},
                        "delta_status": "UNCHANGED_STILL_COVERED",
                        "impacted": False,
                        "stale_evidence_detected": True,
                        "restocking_fee_delta_pct": 0,
                        "replay_artifact_sha256": "sha-r2-0002",
                        "replayed_at": "2026-12-11T10:15:00Z",
                    },
                    {
                        "replay_batch_id": "batch-2-v3",
                        "decision_id": "DEC-RET-0003",
                        "before": {"outcome": "APPROVE_EXCEPTION_RETURN", "decision_artifact_sha256": "sha-b-0003"},
                        "after": {"outcome": "STANDARD_POLICY_RETURN"},
                        "delta_status": "IMPACTED_OUTCOME_CHANGED",
                        "impacted": True,
                        "stale_evidence_detected": True,
                        "restocking_fee_delta_pct": 15,
                        "replay_artifact_sha256": "sha-r2-0003",
                        "replayed_at": "2026-12-11T10:15:00Z",
                    },
                    {
                        "replay_batch_id": "batch-2-v3",
                        "decision_id": "DEC-RET-0009",
                        "before": {"outcome": "APPROVE_EXCEPTION_RETURN", "decision_artifact_sha256": "sha-b-0009"},
                        "after": {"outcome": "STANDARD_POLICY_RETURN"},
                        "delta_status": "IMPACTED_OUTCOME_CHANGED",
                        "impacted": True,
                        "stale_evidence_detected": True,
                        "restocking_fee_delta_pct": 15,
                        "replay_artifact_sha256": "sha-r2-0009",
                        "replayed_at": "2026-12-11T10:15:00Z",
                    },
                    {
                        "replay_batch_id": "batch-2-v3",
                        "decision_id": "DEC-RET-0013",
                        "before": {"outcome": "STANDARD_POLICY_RETURN", "decision_artifact_sha256": "sha-b-0013"},
                        "after": {"outcome": "APPROVE_EXCEPTION_RETURN"},
                        "delta_status": "IMPACTED_OUTCOME_CHANGED",
                        "impacted": True,
                        "stale_evidence_detected": False,
                        "restocking_fee_delta_pct": -15,
                        "replay_artifact_sha256": "sha-r2-0013",
                        "replayed_at": "2026-12-11T10:15:00Z",
                    },
                ],
            }
            s2 = yb.sync_from_meko_snapshot(snap_b2)
            # Both historical batches preserved (8 total replay rows), live queue deduplicated to 3!
            self.assertEqual(s2["replays_indexed"], 8)
            self.assertEqual(s2["ops_followup_open"], 3)
            queue = yb.query_ops_followup_queue(dp_id)
            self.assertEqual([r["decision_id"] for r in queue], ["DEC-RET-0003", "DEC-RET-0009", "DEC-RET-0013"])
            self.assertTrue(all(r["replay_batch_id"] == "batch-2-v3" for r in queue))
        finally:
            yb.reset_datapack(dp_id)

    def test_ysql_selective_vs_full_replay_equivalence_v2_and_v3(self) -> None:
        cfg = YugabyteConfig.from_env(schema=os.environ.get("YUGABYTE_TEST_SCHEMA", "exception_replay_test"))
        if not cfg:
            self.skipTest("YUGABYTE_YSQLSH not set; lightweight Meko-only mode")
        ensure_meko_running()
        yb = YugabyteOperationalIndex(cfg)
        yb.wait_until_ready(timeout_seconds=10.0)

        dp = "exception-replay-yb-sel-dp"
        c = MekoMCPClient("test-yb-sel-clean")
        c.initialize()
        c.delete_datapack_if_exists(dp)
        dp_id: str | None = None
        try:
            steward = SupplierPolicyStewardAgent(datapack_name=dp)
            intake = ReturnsIntakeAgent(datapack_name=dp)
            evaluator = ReturnsEvaluatorAgent(datapack_name=dp)
            auditor = AuditReplayAgent(datapack_name=dp)

            # Seed v1 revisions + all 12 starter requests
            for rev in initial_v1_revisions():
                steward.record_exception_revision(rev)
            for req in initial_return_requests():
                intake.capture_intake(req)
                evaluator.evaluate_decision(req.decision_id, evaluated_at="2026-12-09T17:00:00Z", run_label="v1")

            # Record ONLY EXC-NB-402 v2 narrowing (lot A only) + post-restart DEC-RET-0013 (lot B -> STANDARD_POLICY_RETURN)
            nb_v2 = corrective_v2_revisions()[0]
            steward.record_exception_revision(nb_v2)
            req_13 = post_restart_v2_request()
            intake.capture_intake(req_13)
            dec_13 = evaluator.evaluate_decision(req_13.decision_id, evaluated_at="2026-12-11T09:05:00Z", run_label="v2")
            self.assertEqual(dec_13["outcome"], DecisionOutcome.STANDARD_POLICY_RETURN.value)
            self.assertIsNone(dec_13["applied_exception"])

            # Also add an unresolved raw-intake hold to confirm selective YSQL picks up unresolved aliases too
            raw_hold = ReturnRequest(
                decision_id="DEC-RET-RAW-14",
                request_id="RMA-RAW-14",
                warehouse_code="WH-MIDWEST-01",
                supplier_id="",
                supplier_name="",
                sku="",
                part_description="",
                lot_code="LOT-2026-Q4-A",
                quantity=2,
                unit_cost_usd=18.50,
                days_since_delivery=5,
                intake_notes="Unresolved NorthBay 4402 note",
                requested_at="2026-12-11T09:06:00Z",
                raw_intake_text="Unresolved NorthBay 4402 note",
            )
            intake.capture_intake(raw_hold)
            evaluator.evaluate_decision(raw_hold.decision_id, evaluated_at="2026-12-11T09:06:00Z", run_label="v2")

            snap = auditor.load_workspace_snapshot()
            dp_id = snap["datapack_id"]
            yb.reset_datapack(dp_id)
            yb.sync_from_meko_snapshot(snap)

            # 1. Selective replay for EXC-NB-402 v2 narrowing vs full replay
            sel_v2 = auditor.replay_with_ysql_checkpoint(
                yb,
                job_id="ybjob-sel-v2",
                target_exception_id="EXC-NB-402",
                target_supplier_id="SUP-NORTHBAY",
                target_sku="BRG-4402-SEAL",
                reason="Selective v2 narrowing check",
                replayed_at="2026-12-11T09:10:00Z",
            )
            self.assertEqual(sel_v2["scope_mode"], "selective_ysql")
            self.assertEqual(sel_v2["job_status"], "COMPLETED")
            # Skipped unrelated ValveCraft / BeltLine / ThermaPro / near-match SKUs!
            self.assertLess(sel_v2["candidate_count"], 14)
            self.assertIn("DEC-RET-0013", sel_v2["candidate_ids"])
            self.assertIn("DEC-RET-RAW-14", sel_v2["candidate_ids"])
            self.assertNotIn("DEC-RET-0008", sel_v2["candidate_ids"])
            self.assertNotIn("DEC-RET-0009", sel_v2["candidate_ids"])

            full_v2 = auditor.replay_decisions(
                reason="Full v2 equivalence check",
                replayed_at="2026-12-11T09:10:00Z",
            )
            # Exact behavioral equivalence: global impacted set matches 100%
            self.assertEqual(sel_v2["impacted_decision_ids"], full_v2["impacted_decision_ids"])
            self.assertEqual(sel_v2["impacted_decision_ids"], ["DEC-RET-0002", "DEC-RET-0003"])
            full_v2_by_id = {r["decision_id"]: r for r in full_v2["results"]}
            for r in sel_v2["results"]:
                fr = full_v2_by_id[r["decision_id"]]
                self.assertEqual(r["after"]["outcome"], fr["after"]["outcome"])
                self.assertEqual(r["after"]["restocking_fee_pct"], fr["after"]["restocking_fee_pct"])
                self.assertEqual(r["after"]["reason_code"], fr["after"]["reason_code"])
                self.assertEqual(r["delta_status"], fr["delta_status"])

            # 2. Record EXC-NB-402 v3 expansion (lots A & B) and verify selective YSQL catches DEC-RET-0013!
            nb_v3 = SupplierExceptionRevision(
                exception_id="EXC-NB-402",
                revision=3,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                part_description="Sealed radial ball bearing 4402 (nitrile lip)",
                lot_scope=["LOT-2026-Q4-A", "LOT-2026-Q4-B"],
                approval_status=ApprovalStatus.APPROVED.value,
                action=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
                restocking_fee_pct=0,
                return_window_days=90,
                bulletin_ref="NB-RMA-2026-114-REV3",
                reason="Re-included LOT-2026-Q4-B",
                approved_by="ops-director-priya",
                approved_at="2026-12-11T10:00:00Z",
                effective_from="2026-12-11T10:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
                supersedes_revision=2,
            )
            steward.record_exception_revision(nb_v3)

            sel_v3 = auditor.replay_with_ysql_checkpoint(
                yb,
                job_id="ybjob-sel-v3",
                target_exception_id="EXC-NB-402",
                target_supplier_id="SUP-NORTHBAY",
                target_sku="BRG-4402-SEAL",
                reason="Selective v3 expansion check",
                replayed_at="2026-12-11T10:05:00Z",
            )
            self.assertEqual(sel_v3["scope_mode"], "selective_ysql")
            self.assertIn("DEC-RET-0013", sel_v3["candidate_ids"])

            full_v3 = auditor.replay_decisions(
                reason="Full v3 equivalence check",
                replayed_at="2026-12-11T10:05:00Z",
            )
            # Exact equivalence: both flag DEC-RET-0003 (still excluded) AND DEC-RET-0013 (newly eligible under v3)!
            self.assertEqual(sel_v3["impacted_decision_ids"], full_v3["impacted_decision_ids"])
            self.assertEqual(sel_v3["impacted_decision_ids"], ["DEC-RET-0003", "DEC-RET-0013"])
            sel_v3_by_id = {r["decision_id"]: r for r in sel_v3["results"]}
            self.assertEqual(sel_v3_by_id["DEC-RET-0013"]["after"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
            self.assertEqual(sel_v3_by_id["DEC-RET-0013"]["after"]["applied_exception"]["revision"], 3)
            self.assertEqual(sel_v3_by_id["DEC-RET-0002"]["after"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)
            self.assertEqual(sel_v3_by_id["DEC-RET-0002"]["delta_status"], ReplayDeltaStatus.UNCHANGED_STILL_COVERED.value)

            # 3. Verify automatic full_fallback when scope is uncertain or YSQL index is incomplete
            fb_broad = yb.select_replay_candidates(dp_id)
            self.assertEqual(fb_broad["scope_mode"], "full_fallback")
            self.assertEqual(fb_broad["fallback_reason"], "broad_or_uncertain_scope")

            fb_inc = yb.select_replay_candidates(
                dp_id,
                exception_id="EXC-NB-402",
                supplier_id="SUP-NORTHBAY",
                sku="BRG-4402-SEAL",
                expected_decision_count=99,
            )
            self.assertEqual(fb_inc["scope_mode"], "full_fallback")
            self.assertIn("ysql_index_incomplete", str(fb_inc["fallback_reason"]))
        finally:
            if dp_id:
                yb.reset_datapack(dp_id)
            c.delete_datapack_if_exists(dp)

    def test_ysql_checkpoint_freezes_bulletin_evidence_across_crash_resume(self) -> None:
        cfg = YugabyteConfig.from_env(schema=os.environ.get("YUGABYTE_TEST_SCHEMA", "exception_replay_test"))
        if not cfg:
            self.skipTest("YUGABYTE_YSQLSH not set; lightweight Meko-only mode")
        ensure_meko_running()
        yb = YugabyteOperationalIndex(cfg)
        yb.wait_until_ready(timeout_seconds=10.0)

        dp = "exception-replay-yb-bul-freeze-dp"
        c = MekoMCPClient("test-yb-bul-clean")
        c.initialize()
        c.delete_datapack_if_exists(dp)
        dp_id: str | None = None
        try:
            steward = SupplierPolicyStewardAgent(datapack_name=dp)
            intake = ReturnsIntakeAgent(datapack_name=dp)
            evaluator = ReturnsEvaluatorAgent(datapack_name=dp)
            auditor = AuditReplayAgent(datapack_name=dp)

            steward.record_exception_revision(initial_v1_revisions()[0])
            steward.record_exception_revision(corrective_v2_revisions()[0])
            v1_bul = steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-NB-4402",
                version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="NorthBay 4402 Cross-Reference v1",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-NB-4402 v1\n\n"
                    'NorthBay Precision Components (SUP-NORTHBAY) confirms "NorthBay 4402 nitrile lip bearing" '
                    "maps strictly to canonical SKU BRG-4402-SEAL.\n"
                ),
                effective_from="2026-12-01T00:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )
            steward.record_alias_mapping(
                IntakeAliasMapping(
                    mapping_id="MAP-NB-4402-YB",
                    revision=1,
                    source_phrase="NorthBay 4402 nitrile lip bearing",
                    warehouse_scope=["WH-MIDWEST-01"],
                    canonical_supplier_id="SUP-NORTHBAY",
                    canonical_supplier_name="NorthBay Precision Components",
                    canonical_sku="BRG-4402-SEAL",
                    canonical_part_description="Sealed radial ball bearing 4402",
                    supplier_evidence_ref="SUP-XREF-NB-4402-v1",
                    approval_status=ApprovalStatus.APPROVED.value,
                    reason="Verified against v1",
                    approved_by="ops-director-priya",
                    approved_at="2026-12-11T09:00:00Z",
                    effective_from="2026-12-01T00:00:00Z",
                    effective_until="2027-03-31T23:59:59Z",
                    required_qualifiers=["seal", "sealed", "nitrile", "lip"],
                    forbidden_qualifiers=["open", "unsealed"],
                    supplier_aliases=["northbay", "nb"],
                    evidence_bulletin_id="SUP-XREF-NB-4402",
                    evidence_bulletin_version=1,
                ),
                require_verified_bulletin=True,
                evaluated_at="2026-12-11T09:00:00Z",
            )

            for idx, did in enumerate(("DEC-YBUL-01", "DEC-YBUL-02"), start=1):
                req = ReturnRequest(
                    decision_id=did,
                    request_id=f"RMA-YBUL-{idx}",
                    warehouse_code="WH-MIDWEST-01",
                    supplier_id="",
                    supplier_name="",
                    sku="",
                    part_description="",
                    lot_code="LOT-2026-Q4-A",
                    quantity=4,
                    unit_cost_usd=18.50,
                    days_since_delivery=5,
                    intake_notes="NB sealed radial ball bearing 4402 nitrile lip",
                    requested_at="2026-12-11T09:10:00Z",
                    raw_intake_text="NB sealed radial ball bearing 4402 nitrile lip",
                )
                intake.capture_intake(req)
                dec = evaluator.evaluate_decision(did, evaluated_at="2026-12-11T09:10:00Z", run_label="v1-bul")
                self.assertEqual(dec["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)

            snap = auditor.load_workspace_snapshot()
            dp_id = snap["datapack_id"]
            yb.reset_datapack(dp_id)
            yb.sync_from_meko_snapshot(snap)

            # Interrupt after Meko write on DEC-YBUL-01 (before SQL ack)
            with self.assertRaisesRegex(RuntimeError, "crash on first"):
                auditor.replay_with_ysql_checkpoint(
                    yb,
                    job_id="ybjob-bul-freeze",
                    target_exception_id="EXC-NB-402",
                    target_supplier_id="SUP-NORTHBAY",
                    target_sku="BRG-4402-SEAL",
                    reason="Bulletin freeze test",
                    replayed_at="2026-12-11T09:30:00Z",
                    on_after_meko_before_sql_ack=lambda did: (
                        (_ for _ in ()).throw(RuntimeError("crash on first")) if did == "DEC-YBUL-01" else None
                    ),
                )

            # Verify frozen_bulletin_shas captured v1
            mid = yb.get_replay_job("ybjob-bul-freeze")
            self.assertEqual(mid["frozen_bulletin_shas"], [v1_bul["artifact_sha256"]])

            # Activate post-crash bulletin v2 (effective BEFORE 09:30Z so it WOULD supersede v1 if not frozen!)
            steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-NB-4402",
                version=2,
                supersedes_version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="Post-crash superseding bulletin v2",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-NB-4402 v2\n\n"
                    "NorthBay Precision Components (SUP-NORTHBAY) supersedes v1 for BRG-4402-SEAL.\n"
                ),
                effective_from="2026-12-11T09:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )

            # Resume interrupted job -> MUST use frozen v1 bulletin evidence (NOT post-crash v2)!
            resumed = auditor.replay_with_ysql_checkpoint(yb, resume_job_id="ybjob-bul-freeze")
            self.assertEqual(resumed["job_status"], "COMPLETED")
            self.assertEqual(resumed["reused_existing_meko_count"], 1)
            self.assertEqual(resumed["replayed_now_count"], 1)
            for r in resumed["results"]:
                self.assertEqual(r["after"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)

            # Brand-new replay at 09:35Z sees live v2 -> BOTH decisions flip to HOLD_FOR_REVIEW!
            fresh_rep = auditor.replay_with_ysql_checkpoint(
                yb,
                job_id="ybjob-bul-live-v2",
                target_exception_id="EXC-NB-402",
                target_supplier_id="SUP-NORTHBAY",
                target_sku="BRG-4402-SEAL",
                reason="Fresh replay with live v2 bulletin",
                replayed_at="2026-12-11T09:35:00Z",
            )
            self.assertEqual(sorted(fresh_rep["impacted_decision_ids"]), ["DEC-YBUL-01", "DEC-YBUL-02"])
            for r in fresh_rep["results"]:
                self.assertEqual(r["after"]["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
                self.assertEqual(r["after"]["reason_code"], "backing_bulletin_superseded")
        finally:
            if dp_id:
                yb.reset_datapack(dp_id)
            c.delete_datapack_if_exists(dp)

    def test_ysql_checkpoint_crash_resume_vulnerable_boundary_and_reconcile(self) -> None:
        cfg = YugabyteConfig.from_env(schema=os.environ.get("YUGABYTE_TEST_SCHEMA", "exception_replay_test"))
        if not cfg:
            self.skipTest("YUGABYTE_YSQLSH not set; lightweight Meko-only mode")
        ensure_meko_running()
        yb = YugabyteOperationalIndex(cfg)
        yb.wait_until_ready(timeout_seconds=10.0)

        dp = "exception-replay-yb-crash-dp"
        c = MekoMCPClient("test-yb-crash-clean")
        c.initialize()
        c.delete_datapack_if_exists(dp)
        dp_id: str | None = None
        try:
            steward = SupplierPolicyStewardAgent(datapack_name=dp)
            intake = ReturnsIntakeAgent(datapack_name=dp)
            evaluator = ReturnsEvaluatorAgent(datapack_name=dp)
            auditor = AuditReplayAgent(datapack_name=dp)

            # Seed EXC-NB-402 v1 + 3 NorthBay decisions (lots A, B, C)
            steward.record_exception_revision(initial_v1_revisions()[0])
            for req in initial_return_requests()[:3]:
                intake.capture_intake(req)
                evaluator.evaluate_decision(req.decision_id, evaluated_at="2026-12-09T17:00:00Z", run_label="v1")

            # Record v2 narrowing (lot A only) and sync to YSQL
            steward.record_exception_revision(corrective_v2_revisions()[0])
            snap = auditor.load_workspace_snapshot()
            dp_id = snap["datapack_id"]
            yb.reset_datapack(dp_id)
            yb.sync_from_meko_snapshot(snap)

            # Controlled crash right at the vulnerable boundary: AFTER Meko write for DEC-RET-0002, BEFORE SQL ack!
            def crash_on_second(did: str) -> None:
                if did == "DEC-RET-0002":
                    raise RuntimeError("Simulated mid-batch crash after Meko write and before YSQL ack")

            with self.assertRaisesRegex(RuntimeError, "Simulated mid-batch crash"):
                auditor.replay_with_ysql_checkpoint(
                    yb,
                    job_id="ybjob-crash-proof",
                    target_exception_id="EXC-NB-402",
                    target_supplier_id="SUP-NORTHBAY",
                    target_sku="BRG-4402-SEAL",
                    reason="Crash/resume boundary test",
                    replayed_at="2026-12-11T09:10:00Z",
                    on_after_meko_before_sql_ack=crash_on_second,
                )

            # Inspect crashed checkpoint state in YSQL
            mid_job = yb.get_replay_job("ybjob-crash-proof")
            self.assertIsNotNone(mid_job)
            self.assertEqual(mid_job["status"], "RUNNING")
            mid_status = {it["decision_id"]: it["status"] for it in mid_job["items"]}
            self.assertEqual(mid_status, {"DEC-RET-0001": "COMPLETED", "DEC-RET-0002": "PENDING", "DEC-RET-0003": "PENDING"})

            wrong_workspace = AuditReplayAgent(datapack_name="exception-replay-yb-crash-other-dp")
            with self.assertRaisesRegex(ValueError, "belongs to a different datapack"):
                wrong_workspace.replay_with_ysql_checkpoint(yb, resume_job_id="ybjob-crash-proof")
            self.assertEqual(yb.get_replay_job("ybjob-crash-proof"), mid_job)
            with self.assertRaisesRegex(YugabyteIndexError, "unacknowledged"):
                yb.mark_replay_job_completed("ybjob-crash-proof", datapack_id=dp_id)
            self.assertEqual(yb.get_replay_job("ybjob-crash-proof"), mid_job)

            # Record a NEWER v3 revision BEFORE resuming to prove the resumed job respects its frozen v2 snapshot!
            nb_v3 = SupplierExceptionRevision(
                exception_id="EXC-NB-402",
                revision=3,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                part_description="Sealed radial ball bearing 4402 (nitrile lip)",
                lot_scope=["LOT-2026-Q4-A", "LOT-2026-Q4-B", "LOT-2026-Q4-C"],
                approval_status=ApprovalStatus.APPROVED.value,
                action=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
                restocking_fee_pct=0,
                return_window_days=90,
                bulletin_ref="NB-RMA-2026-114-REV3",
                reason="Post-crash revision that MUST NOT leak into frozen crash-resumed job",
                approved_by="ops-director-priya",
                approved_at="2026-12-11T10:00:00Z",
                effective_from="2026-12-11T08:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
                supersedes_revision=2,
            )
            steward.record_exception_revision(nb_v3)

            # Resume job idempotently!
            resumed = auditor.replay_with_ysql_checkpoint(yb, resume_job_id="ybjob-crash-proof")
            self.assertEqual(resumed["job_status"], "COMPLETED")
            self.assertEqual(resumed["already_completed_count"], 1)
            self.assertEqual(resumed["reused_existing_meko_count"], 1)
            self.assertEqual(resumed["replayed_now_count"], 1)
            # Frozen v2 snapshot preserved: DEC-RET-0002 & DEC-RET-0003 both impacted despite post-crash v3!
            self.assertEqual(resumed["impacted_decision_ids"], ["DEC-RET-0002", "DEC-RET-0003"])

            # Verify ZERO duplicate Meko replay conversations for ybjob-crash-proof and ZERO skipped decisions!
            snap_after = auditor.load_workspace_snapshot()
            job_replays = [r for r in snap_after["replays"] if r["replay_batch_id"] == "ybjob-crash-proof"]
            self.assertEqual(sorted(r["decision_id"] for r in job_replays), ["DEC-RET-0001", "DEC-RET-0002", "DEC-RET-0003"])
            self.assertEqual(len(job_replays), 3)

            # Live operator reconciliation against latest YSQL state + Meko evidence + idempotent retry
            self.assertEqual(yb.summary(dp_id)["ops_followup_open"], 2)
            rec1 = auditor.reconcile_decision_with_evidence(
                yb,
                decision_id="DEC-RET-0002",
                note="Credit memo CM-402-B reconciled with supplier RMA.",
                operator="ops-director-priya",
            )
            self.assertFalse(rec1["idempotent_retry"])
            self.assertEqual(rec1["reconciliation_state"], "RECONCILED_BY_OPS")
            self.assertTrue(rec1["meko_reconciliation_sha256"])
            self.assertEqual(yb.summary(dp_id)["ops_followup_open"], 1)

            # Audit reconstruction verifies Meko reconciliation artifact SHA-256 & trace
            audit_rec = auditor.reconstruct_decision_audit("DEC-RET-0002")
            self.assertTrue(audit_rec["all_sha256_verified"])
            self.assertEqual(len(audit_rec["reconciliations"]), 1)
            self.assertEqual(
                audit_rec["reconciliations"][0]["reconciliation_artifact_sha256"],
                rec1["meko_reconciliation_sha256"],
            )

            # Retry exact reconciliation -> idempotent, zero duplicate Meko records!
            rec2 = auditor.reconcile_decision_with_evidence(
                yb,
                decision_id="DEC-RET-0002",
                note="Duplicate retry click",
                operator="ops-director-priya",
            )
            self.assertTrue(rec2["idempotent_retry"])
            self.assertEqual(rec2["meko_reconciliation_sha256"], rec1["meko_reconciliation_sha256"])
            audit_rec_after = auditor.reconstruct_decision_audit("DEC-RET-0002")
            self.assertEqual(len(audit_rec_after["reconciliations"]), 1)

            # Verify HTTP POST /api/reconcile + same-origin/JSON hardening
            srv = create_server(host="127.0.0.1", port=0, datapack_name=dp, yugabyte_config=cfg)
            ui_port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                req_ok = urllib.request.Request(
                    f"http://127.0.0.1:{ui_port}/api/reconcile",
                    data=json.dumps({
                        "decision_id": "DEC-RET-0003",
                        "note": "Reconciled via UI endpoint",
                        "operator": "ops-director-priya",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{ui_port}"},
                    method="POST",
                )
                resp_ok = json.loads(urllib.request.urlopen(req_ok, timeout=15).read().decode("utf-8"))
                self.assertEqual(resp_ok["reconciliation_state"], "RECONCILED_BY_OPS")
                self.assertFalse(resp_ok["idempotent_retry"])
                self.assertEqual(yb.summary(dp_id)["ops_followup_open"], 0)

                # Retry via HTTP -> idempotent_retry=True
                req_retry = urllib.request.Request(
                    f"http://127.0.0.1:{ui_port}/api/reconcile",
                    data=json.dumps({
                        "decision_id": "DEC-RET-0003",
                        "note": "Retry via UI",
                        "operator": "ops-director-priya",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{ui_port}"},
                    method="POST",
                )
                resp_retry = json.loads(urllib.request.urlopen(req_retry, timeout=15).read().decode("utf-8"))
                self.assertTrue(resp_retry["idempotent_retry"])
                self.assertEqual(
                    resp_retry["meko_reconciliation_sha256"],
                    resp_ok["meko_reconciliation_sha256"],
                )

                # Cross-origin POST /api/reconcile -> 403
                bad_origin = urllib.request.Request(
                    f"http://127.0.0.1:{ui_port}/api/reconcile",
                    data=json.dumps({"decision_id": "DEC-RET-0003", "note": "evil"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_403:
                    urllib.request.urlopen(bad_origin, timeout=5)
                self.assertEqual(ctx_403.exception.code, 403)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            if dp_id:
                yb.reset_datapack(dp_id)
            c.delete_datapack_if_exists(dp)

    def test_ysql_checkpoint_freezes_bulletin_evidence_across_crash_resume(self) -> None:
        cfg = YugabyteConfig.from_env(schema=os.environ.get("YUGABYTE_TEST_SCHEMA", "exception_replay_test"))
        if not cfg:
            self.skipTest("YUGABYTE_YSQLSH not set; lightweight Meko-only mode")
        ensure_meko_running()
        yb = YugabyteOperationalIndex(cfg)
        yb.wait_until_ready(timeout_seconds=10.0)

        dp = "exception-replay-yb-bul-freeze-dp"
        c = MekoMCPClient("test-yb-bul-clean")
        c.initialize()
        c.delete_datapack_if_exists(dp)
        dp_id: str | None = None
        try:
            steward = SupplierPolicyStewardAgent(datapack_name=dp)
            intake = ReturnsIntakeAgent(datapack_name=dp)
            evaluator = ReturnsEvaluatorAgent(datapack_name=dp)
            auditor = AuditReplayAgent(datapack_name=dp)

            steward.record_exception_revision(initial_v1_revisions()[0])
            steward.record_exception_revision(corrective_v2_revisions()[0])
            v1_bul = steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-NB-4402",
                version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="NorthBay 4402 Cross-Reference v1",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-NB-4402 v1\n\n"
                    'NorthBay Precision Components (SUP-NORTHBAY) confirms "NorthBay 4402 nitrile lip bearing" '
                    "maps strictly to canonical SKU BRG-4402-SEAL.\n"
                ),
                effective_from="2026-12-01T00:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )
            steward.record_alias_mapping(
                IntakeAliasMapping(
                    mapping_id="MAP-NB-4402-YB",
                    revision=1,
                    source_phrase="NorthBay 4402 nitrile lip bearing",
                    warehouse_scope=["WH-MIDWEST-01"],
                    canonical_supplier_id="SUP-NORTHBAY",
                    canonical_supplier_name="NorthBay Precision Components",
                    canonical_sku="BRG-4402-SEAL",
                    canonical_part_description="Sealed radial ball bearing 4402",
                    supplier_evidence_ref="SUP-XREF-NB-4402-v1",
                    approval_status=ApprovalStatus.APPROVED.value,
                    reason="Verified against v1",
                    approved_by="ops-director-priya",
                    approved_at="2026-12-11T09:00:00Z",
                    effective_from="2026-12-01T00:00:00Z",
                    effective_until="2027-03-31T23:59:59Z",
                    required_qualifiers=["seal", "sealed", "nitrile", "lip"],
                    forbidden_qualifiers=["open", "unsealed"],
                    supplier_aliases=["northbay", "nb"],
                    evidence_bulletin_id="SUP-XREF-NB-4402",
                    evidence_bulletin_version=1,
                ),
                require_verified_bulletin=True,
                evaluated_at="2026-12-11T09:00:00Z",
            )

            for idx, did in enumerate(("DEC-YBUL-01", "DEC-YBUL-02"), start=1):
                req = ReturnRequest(
                    decision_id=did,
                    request_id=f"RMA-YBUL-{idx}",
                    warehouse_code="WH-MIDWEST-01",
                    supplier_id="",
                    supplier_name="",
                    sku="",
                    part_description="",
                    lot_code="LOT-2026-Q4-A",
                    quantity=4,
                    unit_cost_usd=18.50,
                    days_since_delivery=5,
                    intake_notes="NB sealed radial ball bearing 4402 nitrile lip",
                    requested_at="2026-12-11T09:10:00Z",
                    raw_intake_text="NB sealed radial ball bearing 4402 nitrile lip",
                )
                intake.capture_intake(req)
                dec = evaluator.evaluate_decision(did, evaluated_at="2026-12-11T09:10:00Z", run_label="v1-bul")
                self.assertEqual(dec["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)

            snap = auditor.load_workspace_snapshot()
            dp_id = snap["datapack_id"]
            yb.reset_datapack(dp_id)
            yb.sync_from_meko_snapshot(snap)

            # Interrupt after Meko write on DEC-YBUL-01 (before SQL ack)
            with self.assertRaisesRegex(RuntimeError, "crash on first"):
                auditor.replay_with_ysql_checkpoint(
                    yb,
                    job_id="ybjob-bul-freeze",
                    target_exception_id="EXC-NB-402",
                    target_supplier_id="SUP-NORTHBAY",
                    target_sku="BRG-4402-SEAL",
                    reason="Bulletin freeze test",
                    replayed_at="2026-12-11T09:30:00Z",
                    on_after_meko_before_sql_ack=lambda did: (
                        (_ for _ in ()).throw(RuntimeError("crash on first")) if did == "DEC-YBUL-01" else None
                    ),
                )

            # Verify frozen_bulletin_shas captured v1
            mid = yb.get_replay_job("ybjob-bul-freeze")
            self.assertEqual(mid["frozen_bulletin_shas"], [v1_bul["artifact_sha256"]])

            # Activate post-crash bulletin v2 (effective BEFORE 09:30Z so it WOULD supersede v1 if not frozen!)
            steward.upload_supplier_bulletin(
                bulletin_id="SUP-XREF-NB-4402",
                version=2,
                supersedes_version=1,
                supplier_id="SUP-NORTHBAY",
                supplier_name="NorthBay Precision Components",
                sku="BRG-4402-SEAL",
                title="Post-crash superseding bulletin v2",
                body_text=(
                    "# Supplier Bulletin SUP-XREF-NB-4402 v2\n\n"
                    "NorthBay Precision Components (SUP-NORTHBAY) supersedes v1 for BRG-4402-SEAL.\n"
                ),
                effective_from="2026-12-11T09:00:00Z",
                effective_until="2027-03-31T23:59:59Z",
            )

            # Resume interrupted job -> MUST use frozen v1 bulletin evidence (NOT post-crash v2)!
            resumed = auditor.replay_with_ysql_checkpoint(yb, resume_job_id="ybjob-bul-freeze")
            self.assertEqual(resumed["job_status"], "COMPLETED")
            self.assertEqual(resumed["reused_existing_meko_count"], 1)
            self.assertEqual(resumed["replayed_now_count"], 1)
            for r in resumed["results"]:
                self.assertEqual(r["after"]["outcome"], DecisionOutcome.APPROVE_EXCEPTION_RETURN.value)

            # Brand-new replay at 09:35Z sees live v2 -> BOTH decisions flip to HOLD_FOR_REVIEW!
            fresh_rep = auditor.replay_with_ysql_checkpoint(
                yb,
                job_id="ybjob-bul-live-v2",
                target_exception_id="EXC-NB-402",
                target_supplier_id="SUP-NORTHBAY",
                target_sku="BRG-4402-SEAL",
                reason="Fresh replay with live v2 bulletin",
                replayed_at="2026-12-11T09:35:00Z",
            )
            self.assertEqual(sorted(fresh_rep["impacted_decision_ids"]), ["DEC-YBUL-01", "DEC-YBUL-02"])
            for r in fresh_rep["results"]:
                self.assertEqual(r["after"]["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
                self.assertEqual(r["after"]["reason_code"], "backing_bulletin_superseded")
        finally:
            if dp_id:
                yb.reset_datapack(dp_id)
            c.delete_datapack_if_exists(dp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
