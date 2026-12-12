"""Runnable CLI for Exception Replay (end-to-end demo, individual agents, replay, fault test, UI)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .agents import (
    AuditReplayAgent,
    ReturnsEvaluatorAgent,
    ReturnsIntakeAgent,
    SupplierPolicyStewardAgent,
)
from .eval_harness import run_abc_evaluation, run_offline_guards_ablation
from .meko_client import (
    DEFAULT_DATAPACK_NAME,
    DEFAULT_PORT,
    MekoMCPClient,
    default_data_dir,
    ensure_meko_running,
    get_meko_status,
    project_root,
    restart_meko,
)
from .models import (
    ApprovalStatus,
    DecisionOutcome,
    IntakeAliasMapping,
    ReturnRequest,
    SupplierExceptionRevision,
    utc_now_iso,
)
from .scenarios import (
    corrective_v2_revisions,
    initial_return_requests,
    initial_v1_revisions,
    post_restart_v2_request,
)
from .web_ui import create_server
from .yugabyte_index import YugabyteConfig, YugabyteIndexError, YugabyteOperationalIndex


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def cmd_run_demo(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    dp_name = args.datapack
    port = args.meko_port

    if getattr(args, "require_yugabyte", False) and getattr(args, "no_yugabyte", False):
        raise SystemExit("Cannot combine --require-yugabyte and --no-yugabyte.")
    yb_cfg = YugabyteConfig.from_env(
        ysqlsh=getattr(args, "yb_ysqlsh", None),
        host=getattr(args, "yb_host", None),
        port=getattr(args, "yb_port", None),
        schema=getattr(args, "yb_schema", None),
    )
    if getattr(args, "require_yugabyte", False):
        if not yb_cfg:
            raise SystemExit(
                "YugabyteDB required (--require-yugabyte) but ysqlsh was not found. "
                "Set YUGABYTE_YSQLSH or pass --yb-ysqlsh."
            )
        # Fail fast if YugabyteDB YSQL is not answering SQL queries
        YugabyteOperationalIndex(yb_cfg).wait_until_ready(timeout_seconds=10.0)

    print(f"[1/8] Ensuring official local Meko is running on 127.0.0.1:{port} (data_dir={data_dir})...")
    st_before = ensure_meko_running(data_dir=data_dir, port=port)
    pid_before = st_before.get("pid")
    print(f"      Meko {st_before.get('version')} running (pid={pid_before}, context_engine={st_before.get('context_engine', {}).get('state')})")

    if args.reset:
        print(f"[reset] Removing existing datapack '{dp_name}' if present for a clean reproducible run...")
        c = MekoMCPClient("exception-replay-reset", data_dir=data_dir)
        c.initialize()
        deleted = c.delete_datapack_if_exists(dp_name)
        print(f"      Previous datapack deleted={deleted}")

    print("[2/8] Agent 1 (supplier-policy-steward): Uploading Base Returns Policy KB + recording v1 revisions...")
    steward = SupplierPolicyStewardAgent(datapack_name=dp_name, data_dir=data_dir)
    kb_res = steward.upload_base_policy(project_root() / "policies" / "base-returns-policy.md")
    print(f"      KB uploaded: datapack_id={kb_res['datapack_id']} state={kb_res['upload'].get('final_status', {}).get('state', kb_res['upload'].get('state'))}")

    v1_results = []
    for rev in initial_v1_revisions():
        r = steward.record_exception_revision(rev)
        v1_results.append(r)
        print(
            f"      Recorded {rev.exception_id} v{rev.revision} ({rev.approval_status}, "
            f"promoted={r['promoted']}, sha256={r['artifact_sha256'][:14]}..., mem={r['memory_id'][:14]}...)"
        )

    print("[3/8] Agent 2 (returns-intake-agent): Capturing 12 synthetic replacement-part return requests...")
    intake_agent = ReturnsIntakeAgent(datapack_name=dp_name, data_dir=data_dir)
    reqs = initial_return_requests()
    for req in reqs:
        ir = intake_agent.capture_intake(req)
        print(
            f"      Intake {req.decision_id}: {req.supplier_id} / {req.sku} / "
            f"lot={req.lot_code or 'MISSING'} -> state={ir['run_state']} sha256={ir['artifact_sha256'][:12]}..."
        )

    print("[4/8] Agent 3 (returns-evaluator-agent): Independent session evaluating all 12 returns under v1...")
    eval_agent = ReturnsEvaluatorAgent(datapack_name=dp_name, data_dir=data_dir)
    v1_decisions = []
    for req in reqs:
        dec = eval_agent.evaluate_decision(
            req.decision_id,
            evaluated_at="2026-12-09T17:00:00Z",
            run_label="v1-initial",
        )
        v1_decisions.append(dec)
        app = dec.get("applied_exception")
        app_str = f"{app['exception_id']} v{app['revision']}" if app else "None"
        print(
            f"      {dec['decision_id']}: {dec['outcome']} (fee={dec['restocking_fee_pct']}%, "
            f"applied={app_str}, reason={dec['reason_code']})"
        )

    print("[5/8] Agent 1 (supplier-policy-steward): Recording human-approved v2 lot-narrowing corrections...")
    v2_results = []
    for rev in corrective_v2_revisions():
        r = steward.record_exception_revision(rev)
        v2_results.append(r)
        print(
            f"      Recorded {rev.exception_id} v{rev.revision} (lots={rev.lot_scope}, "
            f"approved_by={rev.approved_by}, promoted={r['promoted']}, sha256={r['artifact_sha256'][:14]}...)"
        )

    print("[6/8] Restarting local Meko server to prove persistence & fresh post-restart v2 behavior...")
    st_after = restart_meko(data_dir=data_dir, port=port)
    pid_after = st_after.get("pid")
    print(f"      Meko restarted: old_pid={pid_before} -> new_pid={pid_after}, persisted_bytes={st_after.get('storage', {}).get('used_bytes')}")

    print("[7/8] Post-restart fresh intake + independent evaluator run (DEC-RET-0013, LOT-2026-Q4-B)...")
    fresh_req = post_restart_v2_request()
    ReturnsIntakeAgent(datapack_name=dp_name, data_dir=data_dir).capture_intake(fresh_req)
    fresh_dec = ReturnsEvaluatorAgent(datapack_name=dp_name, data_dir=data_dir).evaluate_decision(
        fresh_req.decision_id,
        evaluated_at="2026-12-11T09:05:00Z",
        run_label="post-restart-v2",
    )
    print(
        f"      {fresh_dec['decision_id']} (fresh post-restart): {fresh_dec['outcome']} "
        f"(fee={fresh_dec['restocking_fee_pct']}%, reason={fresh_dec['reason_code']})"
    )

    print("[8/8] Agent 4 (audit-replay-agent): Replaying all historical decisions & generating Meko Audit Report...")
    auditor = AuditReplayAgent(datapack_name=dp_name, data_dir=data_dir)
    replay_res = auditor.replay_decisions(
        reason="Supplier lab re-test narrowed EXC-NB-402 (A only) and EXC-VC-881 (901 only) in human-approved v2 revisions.",
        replayed_at="2026-12-11T09:10:00Z",
    )
    print(
        f"      Replay batch={replay_res['replay_batch_id']}: total_replayed={replay_res['total_replayed']}, "
        f"impacted={replay_res['impacted_count']} {replay_res['impacted_decision_ids']}, "
        f"stale_evidence={replay_res['stale_evidence_count']}"
    )
    report = auditor.generate_audit_report()
    print(f"      Audit Report saved to Meko: {report['report_id']} (sha256={report['artifact_sha256']})")

    yb_summary: dict[str, Any] | None = None
    if yb_cfg and not getattr(args, "no_yugabyte", False):
        try:
            yb = YugabyteOperationalIndex(yb_cfg)
            ver = yb.wait_until_ready(timeout_seconds=5.0)
            snap = auditor.load_workspace_snapshot()
            yb_summary = yb.sync_from_meko_snapshot(snap)
            affected_nb = yb.query_affected_decisions(
                snap["datapack_id"], "EXC-NB-402", below_revision=2
            )
            followup = yb.query_ops_followup_queue(snap["datapack_id"])
            yb_summary["affected_exc_nb_402_v1_ids"] = [r["decision_id"] for r in affected_nb]
            yb_summary["ops_followup_decision_ids"] = [r["decision_id"] for r in followup]
            print(
                f"[YSQL] Synced operational index to YugabyteDB ({ver.split(',')[0]} at "
                f"{yb_cfg.host}:{yb_cfg.port}, schema={yb_cfg.schema}): "
                f"decisions={yb_summary.get('decisions_indexed')}, "
                f"replays={yb_summary.get('replays_indexed')}, "
                f"affected(EXC-NB-402<v2)={yb_summary['affected_exc_nb_402_v1_ids']}, "
                f"ops_followup={yb_summary['ops_followup_decision_ids']}"
            )
        except YugabyteIndexError as exc:
            if getattr(args, "require_yugabyte", False):
                raise
            print(f"[YSQL] Optional YugabyteDB index skipped (unavailable: {exc})")

    if args.json_summary:
        summary_obj = {
            "meko_pid_before_restart": pid_before,
            "meko_pid_after_restart": pid_after,
            "datapack_name": dp_name,
            "datapack_id": kb_res["datapack_id"],
            "fresh_post_restart_decision": {
                "decision_id": fresh_dec["decision_id"],
                "outcome": fresh_dec["outcome"],
                "reason_code": fresh_dec["reason_code"],
                "artifact_sha256": fresh_dec.get("decision_artifact_sha256"),
            },
            "replay_summary": {
                "batch_id": replay_res["replay_batch_id"],
                "total_replayed": replay_res["total_replayed"],
                "impacted_count": replay_res["impacted_count"],
                "impacted_decision_ids": replay_res["impacted_decision_ids"],
                "stale_evidence_count": replay_res["stale_evidence_count"],
            },
            "audit_report": {
                "report_id": report["report_id"],
                "artifact_sha256": report["artifact_sha256"],
                "summary": report["summary"],
            },
        }
        if yb_summary is not None:
            summary_obj["yugabyte_index"] = yb_summary
        _print_json(summary_obj)
    return 0


def cmd_intake(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    req = ReturnRequest(
        decision_id=args.decision_id,
        request_id=args.request_id or f"RMA-{args.decision_id}",
        warehouse_code=args.warehouse,
        supplier_id=args.supplier_id,
        supplier_name=args.supplier_name or args.supplier_id,
        sku=args.sku,
        part_description=args.part_description or ("Synthetic replacement part" if args.sku else ""),
        lot_code=args.lot_code,
        quantity=args.quantity,
        unit_cost_usd=args.unit_cost,
        days_since_delivery=args.days_since_delivery,
        intake_notes=args.notes or args.raw_text or "CLI return intake",
        requested_at=utc_now_iso(),
        scenario_tag=args.scenario_tag or "cli_intake",
        raw_intake_text=args.raw_text or "",
    )
    res = ReturnsIntakeAgent(datapack_name=args.datapack, data_dir=data_dir).capture_intake(req)
    _print_json(res)
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    res = ReturnsEvaluatorAgent(
        datapack_name=args.datapack,
        data_dir=data_dir,
        mcp_url=args.mcp_url,
    ).evaluate_decision(
        args.decision_id,
        evaluated_at=args.evaluated_at,
        run_label=args.run_label,
        learning_mode=args.learning_mode,
    )
    _print_json(res)
    return 0 if res.get("run_state") == "EVALUATED" else 2


def cmd_record_revision(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    lots = [x.strip() for x in args.lots.split(",") if x.strip()]
    rev = SupplierExceptionRevision(
        exception_id=args.exception_id,
        revision=args.revision,
        supplier_id=args.supplier_id,
        supplier_name=args.supplier_name or args.supplier_id,
        sku=args.sku,
        part_description=args.part_description or "Synthetic replacement part",
        lot_scope=lots,
        approval_status=args.approval_status,
        action=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
        restocking_fee_pct=args.restocking_fee_pct,
        return_window_days=args.return_window_days,
        bulletin_ref=args.bulletin_ref,
        reason=args.reason,
        approved_by=args.approved_by if args.approval_status == ApprovalStatus.APPROVED.value else None,
        approved_at=utc_now_iso() if args.approval_status == ApprovalStatus.APPROVED.value else None,
        effective_from=args.effective_from,
        effective_until=args.effective_until,
        supersedes_revision=args.supersedes_revision,
    )
    res = SupplierPolicyStewardAgent(datapack_name=args.datapack, data_dir=data_dir).record_exception_revision(rev)
    _print_json(res)
    return 0


def cmd_upload_bulletin(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    body = Path(args.file).read_text(encoding="utf-8") if args.file else (args.body or "")
    res = SupplierPolicyStewardAgent(datapack_name=args.datapack, data_dir=data_dir).upload_supplier_bulletin(
        bulletin_id=args.bulletin_id,
        version=args.version,
        supplier_id=args.supplier_id,
        supplier_name=args.supplier_name or args.supplier_id,
        sku=args.sku,
        title=args.title or f"{args.bulletin_id} v{args.version}",
        body_text=body,
        effective_from=args.effective_from,
        effective_until=args.effective_until,
        uploaded_by=args.uploaded_by,
        supersedes_version=args.supersedes_version,
        notes=args.notes or "",
    )
    _print_json(res)
    return 0


def cmd_preview_evidence(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    req_q = [x.strip() for x in (args.required_qualifiers or "").split(",") if x.strip()]
    bad_q = [x.strip() for x in (args.forbidden_qualifiers or "").split(",") if x.strip()]
    aliases = [x.strip() for x in (args.supplier_aliases or "").split(",") if x.strip()]
    probe_map = IntakeAliasMapping(
        mapping_id="PREVIEW",
        revision=1,
        source_phrase=args.source_phrase,
        warehouse_scope=["*"],
        canonical_supplier_id=args.canonical_supplier_id,
        canonical_supplier_name=args.canonical_supplier_name or args.canonical_supplier_id,
        canonical_sku=args.canonical_sku,
        canonical_part_description="Replacement part",
        supplier_evidence_ref=f"{args.bulletin_id}-v{args.version}",
        approval_status=ApprovalStatus.APPROVED.value,
        reason="Preview verification",
        approved_by="preview",
        approved_at=utc_now_iso(),
        effective_from="2026-12-01T00:00:00Z",
        effective_until="2027-03-31T23:59:59Z",
        required_qualifiers=req_q,
        forbidden_qualifiers=bad_q,
        supplier_aliases=aliases,
        evidence_bulletin_id=args.bulletin_id,
        evidence_bulletin_version=args.version,
    )
    res = SupplierPolicyStewardAgent(datapack_name=args.datapack, data_dir=data_dir).preview_bulletin_evidence(
        bulletin_id=args.bulletin_id,
        version=args.version,
        mapping=probe_map,
        query=args.query,
        evaluated_at=args.evaluated_at,
    )
    _print_json(res)
    return 0


def cmd_record_learning(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    wh = [x.strip() for x in args.warehouses.split(",") if x.strip()]
    req_q = [x.strip() for x in (args.required_qualifiers or "").split(",") if x.strip()]
    bad_q = [x.strip() for x in (args.forbidden_qualifiers or "").split(",") if x.strip()]
    aliases = [x.strip() for x in (args.supplier_aliases or "").split(",") if x.strip()]
    bid = args.bulletin_id
    bver = args.bulletin_version
    ev_ref = args.supplier_evidence_ref or (f"{bid}-v{bver}" if bid and bver is not None else "")
    mp = IntakeAliasMapping(
        mapping_id=args.mapping_id,
        revision=args.revision,
        source_phrase=args.source_phrase,
        warehouse_scope=wh or ["*"],
        canonical_supplier_id=args.canonical_supplier_id,
        canonical_supplier_name=args.canonical_supplier_name or args.canonical_supplier_id,
        canonical_sku=args.canonical_sku,
        canonical_part_description=args.canonical_part_description or "Replacement part",
        supplier_evidence_ref=ev_ref,
        approval_status=args.approval_status,
        reason=args.reason,
        approved_by=args.approved_by if args.approval_status == ApprovalStatus.APPROVED.value else None,
        approved_at=utc_now_iso() if args.approval_status == ApprovalStatus.APPROVED.value else None,
        effective_from=args.effective_from,
        effective_until=args.effective_until,
        required_qualifiers=req_q,
        forbidden_qualifiers=bad_q,
        supplier_aliases=aliases,
        source_decision_id=args.source_decision_id,
        supersedes_revision=args.supersedes_revision,
        evidence_bulletin_id=bid,
        evidence_bulletin_version=bver,
    )
    res = SupplierPolicyStewardAgent(datapack_name=args.datapack, data_dir=data_dir).record_alias_mapping(
        mp,
        require_verified_bulletin=(args.approval_status == ApprovalStatus.APPROVED.value),
        evaluated_at=args.evaluated_at,
    )
    _print_json(res)
    return 0


def cmd_eval_abc(args: argparse.Namespace) -> int:
    if getattr(args, "offline_only", False):
        offline = run_offline_guards_ablation()
        payload = (
            offline
            if args.full_json
            else {
                "description": offline["description"],
                "counts": offline["counts"],
                "by_category": offline["by_category"],
                "miss_count": len(offline["misses"]),
                "misses": offline["misses"],
            }
        )
        _print_json(payload)
        return 0

    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    report = run_abc_evaluation(datapack_name=args.eval_datapack, data_dir=data_dir)
    if args.full_json:
        _print_json(report)
    else:
        compact = {
            "eval_datapack": report["eval_datapack"],
            "split_note": report["split_note"],
            "false_approval_scope_note": report["false_approval_scope_note"],
            "reviewer_work_assumption": report["reviewer_work_assumption"],
            "arms": {
                k: {
                    "description": v["description"],
                    "counts": v["counts"],
                    "by_category": v["by_category"],
                    "miss_count": len(v["misses"]),
                    "misses_sample": v["misses"][:10],
                }
                for k, v in report["arms"].items()
            },
        }
        _print_json(compact)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    dids = [x.strip() for x in args.decision_ids.split(",") if x.strip()] if args.decision_ids else None
    auditor = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir)
    res = auditor.replay_decisions(decision_ids=dids, reason=args.reason)
    _print_json(
        {
            "replay_batch_id": res["replay_batch_id"],
            "total_replayed": res["total_replayed"],
            "impacted_count": res["impacted_count"],
            "impacted_decision_ids": res["impacted_decision_ids"],
            "stale_evidence_count": res["stale_evidence_count"],
            "summary": [
                {
                    "decision_id": r["decision_id"],
                    "before": r["before"]["outcome"],
                    "after": r["after"]["outcome"],
                    "delta_status": r["delta_status"],
                    "stale_evidence": r["stale_evidence_detected"],
                    "replay_sha256": r["replay_artifact_sha256"],
                }
                for r in res["results"]
            ],
        }
    )
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    auditor = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir)
    res = auditor.reconstruct_decision_audit(args.decision_id)
    _print_json(res)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    auditor = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir)
    res = auditor.generate_audit_report()
    if args.markdown_only:
        print(res["markdown"])
    else:
        _print_json({k: v for k, v in res.items() if k != "markdown"})
    return 0


def cmd_test_fault(args: argparse.Namespace) -> int:
    """Prove fail-closed behavior when Meko MCP dependency is unreachable."""
    closed_url = f"http://127.0.0.1:{args.closed_port}/mcp"
    res = ReturnsEvaluatorAgent(
        datapack_name=args.datapack,
        mcp_url=closed_url,
        token="fault-test-unused",
    ).evaluate_decision(args.decision_id, run_label="dependency-fault-test")
    _print_json(res)
    ok = (
        res.get("run_state") == "DEPENDENCY_FAILED"
        and res.get("outcome") == "HOLD_FOR_REVIEW"
        and res.get("applied_exception") is None
    )
    return 0 if ok else 1


def cmd_serve_ui(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    ensure_meko_running(data_dir=data_dir, port=args.meko_port)
    srv = create_server(host=args.host, port=args.port, datapack_name=args.datapack, data_dir=data_dir)
    print(f"Exception Replay Operator UI listening at http://{args.host}:{args.port} (datapack={args.datapack})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Operator UI.")
    finally:
        srv.server_close()
    return 0


def cmd_meko_status(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    _print_json(get_meko_status(data_dir))
    return 0


def cmd_yb_sync(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    cfg = YugabyteConfig.from_env(
        ysqlsh=args.yb_ysqlsh, host=args.yb_host, port=args.yb_port, schema=args.yb_schema
    )
    if not cfg:
        raise SystemExit("YugabyteDB ysqlsh not found. Set YUGABYTE_YSQLSH or pass --yb-ysqlsh.")
    yb = YugabyteOperationalIndex(cfg)
    yb.wait_until_ready(timeout_seconds=10.0)
    snap = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir).load_workspace_snapshot()
    summary = yb.sync_from_meko_snapshot(snap)
    summary["ops_followup_queue"] = yb.query_ops_followup_queue(snap["datapack_id"])
    _print_json(summary)
    return 0


def cmd_yb_affected(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    cfg = YugabyteConfig.from_env(
        ysqlsh=args.yb_ysqlsh, host=args.yb_host, port=args.yb_port, schema=args.yb_schema
    )
    if not cfg:
        raise SystemExit("YugabyteDB ysqlsh not found. Set YUGABYTE_YSQLSH or pass --yb-ysqlsh.")
    yb = YugabyteOperationalIndex(cfg)
    yb.wait_until_ready(timeout_seconds=10.0)
    snap = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir).load_workspace_snapshot()
    rows = yb.query_affected_decisions(
        snap["datapack_id"], args.exception_id, below_revision=args.below_revision
    )
    _print_json(
        {
            "datapack_id": snap["datapack_id"],
            "exception_id": args.exception_id,
            "below_revision": args.below_revision,
            "affected_count": len(rows),
            "affected_decisions": rows,
        }
    )
    return 0


def cmd_yb_replay(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    cfg = YugabyteConfig.from_env(
        ysqlsh=args.yb_ysqlsh, host=args.yb_host, port=args.yb_port, schema=args.yb_schema
    )
    if not cfg:
        raise SystemExit("YugabyteDB ysqlsh not found. Set YUGABYTE_YSQLSH or pass --yb-ysqlsh.")
    yb = YugabyteOperationalIndex(cfg)
    yb.wait_until_ready(timeout_seconds=10.0)
    auditor = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir)
    if not args.resume_job_id:
        yb.sync_from_meko_snapshot(auditor.load_workspace_snapshot())
    res = auditor.replay_with_ysql_checkpoint(
        yb,
        job_id=args.job_id,
        resume_job_id=args.resume_job_id,
        target_exception_id=args.exception_id,
        target_supplier_id=args.supplier_id,
        target_sku=args.sku,
        reason=args.reason,
    )
    _print_json({k: v for k, v in res.items() if k != "results"})
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    cfg = YugabyteConfig.from_env(
        ysqlsh=args.yb_ysqlsh, host=args.yb_host, port=args.yb_port, schema=args.yb_schema
    )
    if not cfg:
        raise SystemExit("YugabyteDB ysqlsh not found. Set YUGABYTE_YSQLSH or pass --yb-ysqlsh.")
    yb = YugabyteOperationalIndex(cfg)
    yb.wait_until_ready(timeout_seconds=10.0)
    auditor = AuditReplayAgent(datapack_name=args.datapack, data_dir=data_dir)
    res = auditor.reconcile_decision_with_evidence(
        yb,
        decision_id=args.decision_id,
        note=args.note,
        operator=args.operator,
        replay_batch_id=args.replay_batch_id,
    )
    _print_json(res)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="exception-replay", description="Exception Replay on Local Meko MCP")
    p.add_argument("--datapack", default=DEFAULT_DATAPACK_NAME, help="Meko datapack name")
    p.add_argument("--data-dir", default=None, help="Isolated local Meko data directory")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("run-demo", help="Run full multi-agent v1 -> v2 -> Meko restart -> replay -> audit report flow")
    d.add_argument("--reset", action="store_true", help="Delete and recreate the datapack before running")
    d.add_argument("--meko-port", type=int, default=DEFAULT_PORT)
    d.add_argument("--json-summary", action="store_true")
    d.add_argument("--no-yugabyte", action="store_true", help="Run in lightweight Meko-only mode")
    d.add_argument("--require-yugabyte", action="store_true", help="Fail if YugabyteDB YSQL index is unreachable")
    d.add_argument("--yb-ysqlsh", default=None)
    d.add_argument("--yb-host", default=None)
    d.add_argument("--yb-port", type=int, default=None)
    d.add_argument("--yb-schema", default=None)
    d.set_defaults(func=cmd_run_demo)

    i = sub.add_parser("intake", help="Agent 2: Capture one synthetic return request into Meko")
    i.add_argument("--decision-id", required=True)
    i.add_argument("--request-id", default=None)
    i.add_argument("--supplier-id", default="")
    i.add_argument("--supplier-name", default=None)
    i.add_argument("--sku", default="")
    i.add_argument("--lot-code", default="")
    i.add_argument("--quantity", type=int, default=1)
    i.add_argument("--unit-cost", type=float, default=18.50)
    i.add_argument("--days-since-delivery", type=int, default=10)
    i.add_argument("--warehouse", default="WH-MIDWEST-01")
    i.add_argument("--part-description", default=None)
    i.add_argument("--notes", default=None)
    i.add_argument("--raw-text", default=None, help="Raw messy warehouse/supplier text when canonical IDs are absent")
    i.add_argument("--scenario-tag", default=None)
    i.set_defaults(func=cmd_intake)

    e = sub.add_parser("evaluate", help="Agent 3: Independently evaluate a captured decision_id from Meko")
    e.add_argument("--decision-id", required=True)
    e.add_argument("--run-label", default="cli-eval")
    e.add_argument("--evaluated-at", default=None)
    e.add_argument("--mcp-url", default=None)
    e.add_argument("--learning-mode", default="meko_semantic", choices=["meko_semantic", "exact_normalized", "disabled"])
    e.set_defaults(func=cmd_evaluate)

    rv = sub.add_parser("record-revision", help="Agent 1: Record an immutable supplier exception revision in Meko")
    rv.add_argument("--exception-id", required=True)
    rv.add_argument("--revision", type=int, required=True)
    rv.add_argument("--supersedes-revision", type=int, default=None)
    rv.add_argument("--supplier-id", required=True)
    rv.add_argument("--supplier-name", default=None)
    rv.add_argument("--sku", required=True)
    rv.add_argument("--part-description", default=None)
    rv.add_argument("--lots", required=True, help="Comma-separated lot codes")
    rv.add_argument("--approval-status", default=ApprovalStatus.APPROVED.value)
    rv.add_argument("--approved-by", default="ops-director-priya")
    rv.add_argument("--bulletin-ref", default="SUP-REV")
    rv.add_argument("--reason", required=True)
    rv.add_argument("--restocking-fee-pct", type=int, default=0)
    rv.add_argument("--return-window-days", type=int, default=90)
    rv.add_argument("--effective-from", default="2026-12-01T00:00:00Z")
    rv.add_argument("--effective-until", default="2027-03-31T23:59:59Z")
    rv.set_defaults(func=cmd_record_revision)

    ub = sub.add_parser("upload-bulletin", help="Agent 1: Index a supplier bulletin in Meko KB + immutable artifact")
    ub.add_argument("--bulletin-id", required=True)
    ub.add_argument("--version", type=int, required=True)
    ub.add_argument("--supersedes-version", type=int, default=None)
    ub.add_argument("--supplier-id", required=True)
    ub.add_argument("--supplier-name", default=None)
    ub.add_argument("--sku", required=True)
    ub.add_argument("--title", default=None)
    ub.add_argument("--body", default=None, help="Inline bulletin text")
    ub.add_argument("--file", default=None, help="Path to bulletin Markdown/text file")
    ub.add_argument("--uploaded-by", default="ops-director-priya")
    ub.add_argument("--effective-from", default="2026-12-01T00:00:00Z")
    ub.add_argument("--effective-until", default="2027-03-31T23:59:59Z")
    ub.add_argument("--notes", default="")
    ub.set_defaults(func=cmd_upload_bulletin)

    pe = sub.add_parser("preview-evidence", help="Agent 1: Preview & verify supporting Meko KB bulletin clause")
    pe.add_argument("--bulletin-id", required=True)
    pe.add_argument("--version", type=int, required=True)
    pe.add_argument("--source-phrase", required=True)
    pe.add_argument("--canonical-supplier-id", required=True)
    pe.add_argument("--canonical-supplier-name", default=None)
    pe.add_argument("--canonical-sku", required=True)
    pe.add_argument("--required-qualifiers", default="")
    pe.add_argument("--forbidden-qualifiers", default="")
    pe.add_argument("--supplier-aliases", default="")
    pe.add_argument("--query", default=None)
    pe.add_argument("--evaluated-at", default=None)
    pe.set_defaults(func=cmd_preview_evidence)

    rl = sub.add_parser("record-learning", help="Agent 1: Record and promote a bulletin-verified intake alias learning")
    rl.add_argument("--mapping-id", required=True)
    rl.add_argument("--revision", type=int, default=1)
    rl.add_argument("--supersedes-revision", type=int, default=None)
    rl.add_argument("--source-phrase", required=True)
    rl.add_argument("--warehouses", default="*")
    rl.add_argument("--canonical-supplier-id", required=True)
    rl.add_argument("--canonical-supplier-name", default=None)
    rl.add_argument("--canonical-sku", required=True)
    rl.add_argument("--canonical-part-description", default=None)
    rl.add_argument("--bulletin-id", default=None, help="Active Meko KB supplier bulletin ID (required for approved)")
    rl.add_argument("--bulletin-version", type=int, default=None, help="Active Meko KB supplier bulletin version (required for approved)")
    rl.add_argument("--supplier-evidence-ref", default=None)
    rl.add_argument("--approval-status", default=ApprovalStatus.APPROVED.value)
    rl.add_argument("--approved-by", default="ops-director-priya")
    rl.add_argument("--reason", required=True)
    rl.add_argument("--required-qualifiers", default="")
    rl.add_argument("--forbidden-qualifiers", default="")
    rl.add_argument("--supplier-aliases", default="")
    rl.add_argument("--source-decision-id", default=None)
    rl.add_argument("--effective-from", default="2026-12-01T00:00:00Z")
    rl.add_argument("--effective-until", default="2027-03-31T23:59:59Z")
    rl.add_argument("--evaluated-at", default=None)
    rl.set_defaults(func=cmd_record_learning)

    ev = sub.add_parser("eval-abc", help="Run fair 50-case held-out A/B/C + offline-guards ablation evaluation")
    ev.add_argument("--eval-datapack", default="exception-replay-eval-abc")
    ev.add_argument("--offline-only", action="store_true", help="Run only the offline deterministic-guards check (retrieval gate bypassed)")
    ev.add_argument("--full-json", action="store_true")
    ev.set_defaults(func=cmd_eval_abc)

    rp = sub.add_parser("replay", help="Agent 4: Replay historical decisions against current approved Meko revisions")
    rp.add_argument("--decision-ids", default=None, help="Comma-separated decision IDs (default: all)")
    rp.add_argument("--reason", default="Manual CLI replay against live approved Meko revisions")
    rp.set_defaults(func=cmd_replay)

    au = sub.add_parser("audit", help="Agent 4: Reconstruct full multi-agent trace & verified SHA-256 artifacts")
    au.add_argument("--decision-id", required=True)
    au.set_defaults(func=cmd_audit)

    rep = sub.add_parser("report", help="Agent 4: Generate and store Audit Report from live Meko traces")
    rep.add_argument("--markdown-only", action="store_true")
    rep.set_defaults(func=cmd_report)

    ft = sub.add_parser("test-fault", help="Prove fail-closed HOLD_FOR_REVIEW when Meko MCP is unreachable")
    ft.add_argument("--decision-id", default="DEC-RET-FAULT-01")
    ft.add_argument("--closed-port", type=int, default=17799)
    ft.set_defaults(func=cmd_test_fault)

    ui = sub.add_parser("serve-ui", help="Run compact live Meko-backed Operator UI")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8787)
    ui.add_argument("--meko-port", type=int, default=DEFAULT_PORT)
    ui.set_defaults(func=cmd_serve_ui)

    ms = sub.add_parser("meko-status", help="Show local Meko server status JSON")
    ms.set_defaults(func=cmd_meko_status)

    ys = sub.add_parser("yb-sync", help="Project live Meko snapshot into optional local YugabyteDB YSQL index")
    ys.add_argument("--yb-ysqlsh", default=None)
    ys.add_argument("--yb-host", default=None)
    ys.add_argument("--yb-port", type=int, default=None)
    ys.add_argument("--yb-schema", default=None)
    ys.set_defaults(func=cmd_yb_sync)

    ya = sub.add_parser("yb-affected", help="Query YugabyteDB YSQL index for decisions affected by an exception revision")
    ya.add_argument("--exception-id", required=True)
    ya.add_argument("--below-revision", type=int, required=True)
    ya.add_argument("--yb-ysqlsh", default=None)
    ya.add_argument("--yb-host", default=None)
    ya.add_argument("--yb-port", type=int, default=None)
    ya.add_argument("--yb-schema", default=None)
    ya.set_defaults(func=cmd_yb_affected)

    yr = sub.add_parser("yb-replay", help="Run parameterized YSQL selective/checkpointed replay (or resume interrupted job)")
    yr.add_argument("--job-id", default=None)
    yr.add_argument("--resume-job-id", default=None)
    yr.add_argument("--exception-id", default=None)
    yr.add_argument("--supplier-id", default=None)
    yr.add_argument("--sku", default=None)
    yr.add_argument("--reason", default="YugabyteDB selective checkpointed replay")
    yr.add_argument("--yb-ysqlsh", default=None)
    yr.add_argument("--yb-host", default=None)
    yr.add_argument("--yb-port", type=int, default=None)
    yr.add_argument("--yb-schema", default=None)
    yr.set_defaults(func=cmd_yb_replay)

    rc = sub.add_parser("reconcile", help="Reconcile latest YSQL follow-up item and write Meko evidence event")
    rc.add_argument("--decision-id", required=True)
    rc.add_argument("--replay-batch-id", default=None)
    rc.add_argument("--operator", default="ops-director-priya")
    rc.add_argument("--note", required=True)
    rc.add_argument("--yb-ysqlsh", default=None)
    rc.add_argument("--yb-host", default=None)
    rc.add_argument("--yb-port", type=int, default=None)
    rc.add_argument("--yb-schema", default=None)
    rc.set_defaults(func=cmd_reconcile)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
