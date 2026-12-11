"""Automated unit + live local Meko integration tests for Exception Replay."""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from exception_replay.agents import (  # noqa: E402
    AuditReplayAgent,
    ReturnsEvaluatorAgent,
    ReturnsIntakeAgent,
    SupplierPolicyStewardAgent,
)
from exception_replay.meko_client import (  # noqa: E402
    MekoMCPClient,
    ensure_meko_running,
    restart_meko,
)
from exception_replay.models import (  # noqa: E402
    ApprovalStatus,
    DecisionOutcome,
    ReplayDeltaStatus,
    ReturnRequest,
    RunState,
    SupplierExceptionRevision,
)
from exception_replay.policy import LoadedRevision, evaluate_return_policy  # noqa: E402
from exception_replay.scenarios import (  # noqa: E402
    corrective_v2_revisions,
    initial_return_requests,
    initial_v1_revisions,
    post_restart_v2_request,
)
from exception_replay.web_ui import create_server  # noqa: E402
from exception_replay.yugabyte_index import YugabyteConfig, YugabyteOperationalIndex  # noqa: E402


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

        # 8. Dependency failure proof (fail-closed when Meko MCP is unreachable)
        fault_dec = ReturnsEvaluatorAgent(
            datapack_name=dp,
            mcp_url="http://127.0.0.1:17799/mcp",
            token="unused",
        ).evaluate_decision("DEC-RET-FAULT-99", run_label="fault-test")
        self.assertEqual(fault_dec["run_state"], RunState.DEPENDENCY_FAILED.value)
        self.assertEqual(fault_dec["outcome"], DecisionOutcome.HOLD_FOR_REVIEW.value)
        self.assertIsNone(fault_dec["applied_exception"])
        self.assertIn("unreachable", fault_dec["dependency_error"].lower())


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
