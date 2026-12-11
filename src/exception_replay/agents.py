"""Four independently-started Meko MCP agents for Exception Replay.

Each agent class opens its own fresh `MekoMCPClient` session with its own `agent_id`
and communicates exclusively through Meko (datapack, artifacts, memories, knowledge base,
and conversation traces). There is no hidden in-process database or seeded JSON fallback.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .meko_client import (
    DEFAULT_DATAPACK_NAME,
    MekoConnectionError,
    MekoIntegrityError,
    MekoMCPClient,
    default_data_dir,
    get_meko_status,
)
from .models import (
    ApprovalStatus,
    DecisionOutcome,
    ReplayDeltaStatus,
    ReturnRequest,
    RunState,
    SupplierExceptionRevision,
    sha256_json,
    utc_now_iso,
)
from .policy import (
    LoadedRevision,
    _parse_iso,
    effective_governing_revisions,
    evaluate_return_policy,
    latest_approved_revisions_by_exception,
)

AGENT_POLICY_STEWARD = "supplier-policy-steward"
AGENT_RETURNS_INTAKE = "returns-intake-agent"
AGENT_RETURNS_EVALUATOR = "returns-evaluator-agent"
AGENT_AUDIT_REPLAY = "audit-replay-agent"


def _make_client(
    client_name: str,
    *,
    mcp_url: str | None = None,
    data_dir: Path | None = None,
    token: str | None = None,
) -> MekoMCPClient:
    client = MekoMCPClient(
        client_name=client_name,
        mcp_url=mcp_url,
        data_dir=data_dir or default_data_dir(),
        token=token,
    )
    client.initialize()
    return client


def _load_all_revisions_from_meko(
    client: MekoMCPClient,
    *,
    datapack_id: str,
    conversation_id: str,
    agent_id: str,
    score_by_memory_id: dict[str, float] | None = None,
) -> list[LoadedRevision]:
    """Load and SHA-256-verify every supplier exception revision directly from Meko."""
    convs = client.list_all_conversations(
        datapack_id=datapack_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
    )
    # Cross-check Meko's promoted_memories store directly.
    # Local Meko memory_get_all(promoted=True) returns newest 20 items (no page input).
    # Never treat an unrecognized shape as verified; when total_pages > 1, verify older
    # items via steward's explicit promotion write receipt + KB promoted-memory check.
    promoted_ids_page1: set[str] | None = None
    promoted_list_complete = False
    promoted_shape_valid = False
    try:
        prom_res = client.call_tool(
            "memory_get_all",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "promoted": True,
            },
        )
        if isinstance(prom_res, dict) and isinstance(prom_res.get("promoted_memories"), list):
            promoted_shape_valid = True
            prom_rows = prom_res["promoted_memories"]
            promoted_ids_page1 = {
                str(m.get("id")) for m in prom_rows if isinstance(m, dict) and m.get("id")
            }
            promoted_list_complete = int(prom_res.get("total_pages", 1) or 1) <= 1
    except MekoConnectionError:
        promoted_shape_valid = False

    seen_keys: set[tuple[str, int, str]] = set()
    loaded: list[LoadedRevision] = []
    for conv in convs:
        meta = conv.get("metadata") or {}
        if meta.get("record_type") != "supplier_exception_revision":
            continue
        art_sha = meta.get("artifact_sha256")
        if not art_sha:
            continue
        payload, _ = client.artifact_get_json(
            datapack_id=datapack_id,
            conversation_id=conversation_id,
            agent_id=agent_id,
            content_hash=art_sha,
        )
        rev = SupplierExceptionRevision.from_dict(payload)
        dedup_key = (rev.exception_id, rev.revision, art_sha)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        mem_id = meta.get("memory_id")
        is_promoted = False
        if promoted_shape_valid and bool(meta.get("promoted", False)) and mem_id:
            if promoted_ids_page1 is not None and str(mem_id) in promoted_ids_page1:
                is_promoted = True
            elif not promoted_list_complete:
                # Beyond newest 20: require explicit steward promotion receipt + KB lookup
                receipt_ok = bool(meta.get("promote_verified_at")) and str(mem_id) in set(
                    meta.get("promote_receipt_ids") or []
                )
                if receipt_ok:
                    kb_check = client.context_search(
                        datapack_id=datapack_id,
                        conversation_id=conversation_id,
                        agent_id=agent_id,
                        query=f"{rev.exception_id} rev={rev.revision} {art_sha[:16]}",
                        limit=5,
                    )
                    kb_rows = (kb_check.get("results") or {}).get("knowledge_base") or []
                    is_promoted = any(
                        str((row.get("metadata_filters") or {}).get("memory_id") or "") == str(mem_id)
                        for row in kb_rows
                    )
        score = None
        if score_by_memory_id and mem_id and mem_id in score_by_memory_id:
            score = score_by_memory_id[mem_id]
        loaded.append(
            LoadedRevision(
                revision=rev,
                artifact_sha256=art_sha,
                memory_id=mem_id,
                conversation_id=str(conv.get("id")),
                promoted=is_promoted,
                meko_search_score=score,
            )
        )
    loaded.sort(key=lambda x: (x.revision.exception_id, x.revision.revision))
    return loaded


class SupplierPolicyStewardAgent:
    """Agent 1 (Writer): Publishes base policy KB and immutable supplier exception revisions."""

    agent_id = AGENT_POLICY_STEWARD

    def __init__(
        self,
        *,
        datapack_name: str = DEFAULT_DATAPACK_NAME,
        mcp_url: str | None = None,
        data_dir: Path | None = None,
        token: str | None = None,
    ) -> None:
        self.datapack_name = datapack_name
        self.mcp_url = mcp_url
        self.data_dir = data_dir
        self.token = token

    def upload_base_policy(self, policy_path: Path) -> dict[str, Any]:
        client = _make_client(
            "exception-replay-policy-steward-kb",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=f"kb-base-policy-{policy_path.name}",
            title=f"Base Returns Policy Upload: {policy_path.name}",
            metadata={"record_type": "base_policy_kb", "filename": policy_path.name},
        )
        up = client.upload_knowledge_file(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            file_path=policy_path,
        )
        client.add_message(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            input_text=f"Index base returns policy document {policy_path.name} into datapack {self.datapack_name}.",
            output_text=f"Uploaded {policy_path.name} (document_key={up.get('document_key')}, status={up.get('final_status', {}).get('state', up.get('state'))}).",
            reasoning="Shared base policy provides standard restocking terms when no approved supplier exception applies.",
            plan=["knowledgebase_upload_file", "poll knowledgebase_document_status"],
            metadata={"record_type": "base_policy_kb", "document_key": up.get("document_key")},
            seed=f"kb-upload-{policy_path.name}",
        )
        return {"datapack_id": dp_id, "conversation_id": conv_id, "upload": up}

    def record_exception_revision(self, rev: SupplierExceptionRevision) -> dict[str, Any]:
        """Store an immutable revision artifact, searchable Meko memory, and steward trace."""
        client = _make_client(
            f"exception-replay-steward-{rev.exception_id}-v{rev.revision}",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        payload = rev.to_dict()
        expected_sha = sha256_json(payload)
        session_id = f"exc-rev-{rev.exception_id}-v{rev.revision}-{expected_sha[:12]}"

        # Start as pending so a partial/failed publication can NEVER authorize an exception
        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=session_id,
            title=f"Exception Revision {rev.exception_id} v{rev.revision} ({rev.approval_status})",
            metadata={
                "record_type": "supplier_exception_revision_pending",
                "exception_id": rev.exception_id,
                "revision": rev.revision,
                "supplier_id": rev.supplier_id,
                "sku": rev.sku,
                "approval_status": rev.approval_status,
                "artifact_sha256": expected_sha,
                "promoted": False,
            },
        )

        art = client.artifact_put_json(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            filename=f"{rev.exception_id}-v{rev.revision}.json",
            payload=payload,
        )

        mem_text = (
            f"SUPPLIER_EXCEPTION {rev.exception_id} rev={rev.revision} status={rev.approval_status} "
            f"| supplier={rev.supplier_id} ({rev.supplier_name}) "
            f"| sku={rev.sku} ({rev.part_description}) "
            f"| lots={','.join(rev.lot_scope)} "
            f"| action={rev.action} fee={rev.restocking_fee_pct}% window={rev.return_window_days}d "
            f"| bulletin={rev.bulletin_ref} approved_by={rev.approved_by or 'UNAPPROVED'} "
            f"| effective_until={rev.effective_until} "
            f"| supersedes={rev.supersedes_revision} "
            f"| artifact_sha256={art['content_hash']}"
        )
        mem_id, _ = client.memory_add(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            text=mem_text,
            metadata={
                "record_type": "supplier_exception_revision",
                "exception_id": rev.exception_id,
                "revision": rev.revision,
                "supersedes_revision": rev.supersedes_revision,
                "supplier_id": rev.supplier_id,
                "sku": rev.sku,
                "lot_scope": rev.lot_scope,
                "approval_status": rev.approval_status,
                "approved_by": rev.approved_by,
                "artifact_sha256": art["content_hash"],
            },
        )

        promoted = False
        promote_result: dict[str, Any] | None = None
        if rev.approval_status == ApprovalStatus.APPROVED.value:
            if not (rev.approved_by and rev.approved_by.strip()) or not rev.approved_at:
                raise ValueError(
                    f"Cannot publish approved revision {rev.exception_id} v{rev.revision} without approved_by and approved_at."
                )
            promote_result = client.memory_promote(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                memory_ids=[mem_id],
            )
            inserted = set(promote_result.get("inserted_ids") or [])
            updated = set(promote_result.get("updated_ids") or [])
            not_found = set(promote_result.get("not_found_ids") or [])
            if mem_id not in (inserted | updated) or mem_id in not_found:
                raise MekoIntegrityError(
                    f"memory_promote verification failed for {rev.exception_id} v{rev.revision}: {promote_result}"
                )
            promoted = True

        # Update conversation metadata with resolved memory_id and explicit promotion receipt
        promote_receipt_ids = (
            sorted(set(promote_result.get("inserted_ids") or []) | set(promote_result.get("updated_ids") or []))
            if promote_result
            else []
        )
        client.update_conversation_metadata(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            metadata={
                "record_type": "supplier_exception_revision",
                "exception_id": rev.exception_id,
                "revision": rev.revision,
                "supersedes_revision": rev.supersedes_revision,
                "supplier_id": rev.supplier_id,
                "sku": rev.sku,
                "approval_status": rev.approval_status,
                "approved_by": rev.approved_by,
                "artifact_sha256": art["content_hash"],
                "artifact_id": art.get("artifact_id"),
                "memory_id": mem_id,
                "promoted": promoted,
                "promote_verified_at": utc_now_iso() if promoted else None,
                "promote_receipt_ids": promote_receipt_ids,
            },
        )

        msg = client.add_message(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            input_text=(
                f"Record supplier exception {rev.exception_id} v{rev.revision} for "
                f"{rev.supplier_id} / {rev.sku} lots={rev.lot_scope} (status={rev.approval_status})."
            ),
            output_text=(
                f"Stored immutable artifact sha256={art['content_hash']}, memory_id={mem_id}, "
                f"promoted={promoted}."
            ),
            reasoning=(
                f"Bulletin {rev.bulletin_ref}: {rev.reason}. "
                + (
                    f"Human steward {rev.approved_by} approved at {rev.approved_at}; promoted to shared datapack memory."
                    if promoted
                    else "Not approved by human steward; kept unpromoted so policy engine will hold rather than auto-apply."
                )
            ),
            plan=[
                f"artifact_put {rev.exception_id}-v{rev.revision}.json",
                "memory_add structured exception revision",
                "memory_promote" if promoted else "skip memory_promote (unapproved draft)",
            ],
            metadata={
                "record_type": "supplier_exception_revision",
                "exception_id": rev.exception_id,
                "revision": rev.revision,
                "artifact_sha256": art["content_hash"],
                "memory_id": mem_id,
                "promoted": promoted,
            },
            seed=f"steward-{rev.exception_id}-v{rev.revision}-{expected_sha[:12]}",
        )

        return {
            "agent_id": self.agent_id,
            "datapack_id": dp_id,
            "conversation_id": conv_id,
            "message_id": msg.get("message_id"),
            "artifact_id": art.get("artifact_id"),
            "artifact_sha256": art["content_hash"],
            "memory_id": mem_id,
            "promoted": promoted,
            "promote_result": promote_result,
            "revision": payload,
        }


class ReturnsIntakeAgent:
    """Agent 2 (Intake): Captures synthetic replacement-part return requests into Meko."""

    agent_id = AGENT_RETURNS_INTAKE

    def __init__(
        self,
        *,
        datapack_name: str = DEFAULT_DATAPACK_NAME,
        mcp_url: str | None = None,
        data_dir: Path | None = None,
        token: str | None = None,
    ) -> None:
        self.datapack_name = datapack_name
        self.mcp_url = mcp_url
        self.data_dir = data_dir
        self.token = token

    def capture_intake(self, request: ReturnRequest) -> dict[str, Any]:
        client = _make_client(
            f"exception-replay-intake-{request.decision_id}",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        payload = request.to_dict()
        expected_sha = sha256_json(payload)
        session_id = f"intake-{request.decision_id}-{request.request_id}"

        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=session_id,
            title=f"Return Intake {request.decision_id} ({request.sku})",
            metadata={
                "record_type": "return_intake",
                "decision_id": request.decision_id,
                "request_id": request.request_id,
                "supplier_id": request.supplier_id,
                "sku": request.sku,
                "lot_code": request.lot_code,
                "run_state": RunState.INTAKE_CAPTURED.value,
                "artifact_sha256": expected_sha,
            },
        )

        art = client.artifact_put_json(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            filename=f"{request.decision_id}-intake.json",
            payload=payload,
        )

        mem_text = (
            f"RETURN_INTAKE decision_id={request.decision_id} request_id={request.request_id} "
            f"| warehouse={request.warehouse_code} | supplier={request.supplier_id} ({request.supplier_name}) "
            f"| sku={request.sku} ({request.part_description}) | lot={request.lot_code or 'MISSING'} "
            f"| qty={request.quantity} | notes={request.intake_notes} | artifact_sha256={art['content_hash']}"
        )
        mem_id, _ = client.memory_add(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            text=mem_text,
            metadata={
                "record_type": "return_intake",
                "decision_id": request.decision_id,
                "request_id": request.request_id,
                "supplier_id": request.supplier_id,
                "sku": request.sku,
                "lot_code": request.lot_code,
                "artifact_sha256": art["content_hash"],
            },
        )

        client.update_conversation_metadata(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            metadata={
                "record_type": "return_intake",
                "decision_id": request.decision_id,
                "request_id": request.request_id,
                "supplier_id": request.supplier_id,
                "sku": request.sku,
                "lot_code": request.lot_code,
                "run_state": RunState.INTAKE_CAPTURED.value,
                "artifact_sha256": art["content_hash"],
                "artifact_id": art.get("artifact_id"),
                "memory_id": mem_id,
            },
        )

        msg = client.add_message(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            input_text=(
                f"Capture synthetic replacement-part return {request.request_id} ({request.decision_id}): "
                f"{request.supplier_id} / {request.sku} / lot='{request.lot_code}' qty={request.quantity}."
            ),
            output_text=(
                f"Captured intake artifact sha256={art['content_hash']} and memory_id={mem_id}. "
                f"State={RunState.INTAKE_CAPTURED.value}. Ready for independent evaluator."
            ),
            reasoning="Intake captures raw synthetic part identifiers without deciding exception eligibility or mutating ERP.",
            plan=["validate synthetic non-PII intake schema", "artifact_put intake JSON", "memory_add intake summary"],
            metadata={
                "record_type": "return_intake",
                "decision_id": request.decision_id,
                "artifact_sha256": art["content_hash"],
                "memory_id": mem_id,
            },
            seed=f"intake-{request.decision_id}-{expected_sha[:12]}",
        )

        return {
            "agent_id": self.agent_id,
            "run_state": RunState.INTAKE_CAPTURED.value,
            "decision_id": request.decision_id,
            "request_id": request.request_id,
            "datapack_id": dp_id,
            "conversation_id": conv_id,
            "message_id": msg.get("message_id"),
            "artifact_id": art.get("artifact_id"),
            "artifact_sha256": art["content_hash"],
            "memory_id": mem_id,
            "request": payload,
        }


class ReturnsEvaluatorAgent:
    """Agent 3 (Independent Reader/Evaluator): Evaluates returns using live Meko context + typed policy."""

    agent_id = AGENT_RETURNS_EVALUATOR

    def __init__(
        self,
        *,
        datapack_name: str = DEFAULT_DATAPACK_NAME,
        mcp_url: str | None = None,
        data_dir: Path | None = None,
        token: str | None = None,
    ) -> None:
        self.datapack_name = datapack_name
        self.mcp_url = mcp_url
        self.data_dir = data_dir
        self.token = token

    def evaluate_decision(
        self,
        decision_id: str,
        *,
        evaluated_at: str | None = None,
        run_label: str = "initial",
    ) -> dict[str, Any]:
        """Independently start an MCP session, load intake & live exceptions from Meko, and decide."""
        eval_ts = evaluated_at or utc_now_iso()
        run_id = f"eval-{decision_id}-{run_label}-{uuid.uuid4().hex[:8]}"
        try:
            client = _make_client(
                f"exception-replay-evaluator-{decision_id}",
                mcp_url=self.mcp_url,
                data_dir=self.data_dir,
                token=self.token,
            )
            dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
            conv_id = client.create_conversation(
                datapack_id=dp_id,
                agent_id=self.agent_id,
                session_id=run_id,
                title=f"Decision Evaluation {decision_id} ({run_label})",
                metadata={
                    "record_type": "decision_evaluation_in_progress",
                    "decision_id": decision_id,
                    "run_id": run_id,
                    "run_label": run_label,
                },
            )

            # 1. Load intake artifact directly from Meko (proving cross-agent handoff!)
            convs = client.list_all_conversations(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
            )
            intake_conv = next(
                (
                    c
                    for c in convs
                    if (c.get("metadata") or {}).get("record_type") == "return_intake"
                    and (c.get("metadata") or {}).get("decision_id") == decision_id
                ),
                None,
            )
            if not intake_conv:
                raise MekoConnectionError(
                    f"No return intake found in Meko datapack '{self.datapack_name}' for decision_id={decision_id}"
                )
            intake_meta = intake_conv.get("metadata") or {}
            intake_sha = intake_meta["artifact_sha256"]
            intake_payload, _ = client.artifact_get_json(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                content_hash=intake_sha,
            )
            request = ReturnRequest.from_dict(intake_payload)

            # 2. Live Meko retrieval: memory_search + context_search (semantic + reranker)
            query = (
                f"SUPPLIER_EXCEPTION {request.supplier_id} {request.supplier_name} "
                f"{request.sku} {request.lot_code} return restocking fee"
            ).strip()
            mem_hits = client.memory_search(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                query=query,
                limit=15,
            )
            ctx_hits = client.context_search(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                query=query,
                limit=8,
            )

            score_by_mem_id: dict[str, float] = {}
            retrieval_log: list[dict[str, Any]] = []
            for hit in mem_hits:
                mid = hit.get("id")
                sc = hit.get("score")
                if mid and isinstance(sc, (int, float)):
                    score_by_mem_id[str(mid)] = round(float(sc), 4)
                retrieval_log.append(
                    {
                        "memory_id": mid,
                        "score": round(float(sc), 4) if isinstance(sc, (int, float)) else None,
                        "raw_similarity_score": round(float(hit.get("raw_similarity_score")), 4)
                        if isinstance(hit.get("raw_similarity_score"), (int, float))
                        else None,
                        "writer_agent_id": hit.get("agent_id"),
                        "metadata": hit.get("metadata") or {},
                    }
                )

            kb_hits = (ctx_hits.get("results") or {}).get("knowledge_base") or []
            kb_citations = []
            for k in kb_hits:
                mf = k.get("metadata_filters") or {}
                k_mid = mf.get("memory_id")
                k_score = k.get("rerank_score")
                if k_score is None and isinstance(k.get("distance"), (int, float)):
                    k_score = max(0.0, 1.0 - float(k["distance"]))
                if k_mid and isinstance(k_score, (int, float)):
                    score_by_mem_id[str(k_mid)] = round(float(k_score), 4)
                kb_citations.append(
                    {
                        "source": mf.get("source") or "knowledge_base_file",
                        "memory_id": k_mid,
                        "match_type": k.get("match_type"),
                        "rerank_score": round(float(k_score), 4) if isinstance(k_score, (int, float)) else None,
                        "distance": round(float(k["distance"]), 4) if isinstance(k.get("distance"), (int, float)) else None,
                        "snippet": str(k.get("chunk_text") or k.get("text") or k.get("content") or "")[:240],
                    }
                )
            kb_citations = kb_citations[:6]

            # 3. Load and SHA-256-verify ALL supplier exception revision artifacts from Meko
            loaded_revisions = _load_all_revisions_from_meko(
                client,
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                score_by_memory_id=score_by_mem_id,
            )

            # 4. Deterministic typed policy evaluation
            policy_res = evaluate_return_policy(
                request,
                loaded_revisions,
                evaluated_at=eval_ts,
            )

            decision_record: dict[str, Any] = {
                "record_type": "decision_record",
                "decision_id": decision_id,
                "request_id": request.request_id,
                "run_id": run_id,
                "run_label": run_label,
                "run_state": RunState.EVALUATED.value,
                "evaluated_at": eval_ts,
                "evaluator_agent_id": self.agent_id,
                "evaluator_conversation_id": conv_id,
                "datapack_id": dp_id,
                "intake_evidence": {
                    "intake_agent_id": intake_conv.get("agent_id"),
                    "intake_conversation_id": intake_conv.get("id"),
                    "intake_artifact_sha256": intake_sha,
                    "intake_memory_id": intake_meta.get("memory_id"),
                },
                "request": request.to_dict(),
                "outcome": policy_res.outcome,
                "restocking_fee_pct": policy_res.restocking_fee_pct,
                "return_window_days": policy_res.return_window_days,
                "reason_code": policy_res.reason_code,
                "summary": policy_res.summary,
                "applied_exception": {
                    "exception_id": policy_res.applied_exception_id,
                    "revision": policy_res.applied_revision,
                    "artifact_sha256": policy_res.applied_artifact_sha256,
                    "memory_id": policy_res.applied_memory_id,
                    "approved_by": policy_res.applied_approved_by,
                }
                if policy_res.applied_exception_id
                else None,
                "candidates_evaluated": [c.to_dict() for c in policy_res.candidates],
                "meko_retrieval": {
                    "query": query,
                    "memory_search_hit_count": len(retrieval_log),
                    "memory_search_hits": retrieval_log[:8],
                    "knowledge_base_citations": kb_citations,
                    "context_search_token_savings": ctx_hits.get("token_savings"),
                },
            }

            art = client.artifact_put_json(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                filename=f"{decision_id}-{run_label}-decision.json",
                payload=decision_record,
            )

            applied_label = (
                f"{policy_res.applied_exception_id} v{policy_res.applied_revision}"
                if policy_res.applied_exception_id
                else "NONE (Base Policy / Hold)"
            )
            mem_text = (
                f"DECISION {decision_id} ({run_label}) | outcome={policy_res.outcome} "
                f"| reason={policy_res.reason_code} | applied={applied_label} "
                f"| supplier={request.supplier_id} sku={request.sku} lot={request.lot_code or 'MISSING'} "
                f"| decision_sha256={art['content_hash']}"
            )
            mem_id, _ = client.memory_add(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                text=mem_text,
                metadata={
                    "record_type": "decision_record",
                    "decision_id": decision_id,
                    "run_label": run_label,
                    "outcome": policy_res.outcome,
                    "reason_code": policy_res.reason_code,
                    "applied_exception_id": policy_res.applied_exception_id,
                    "applied_revision": policy_res.applied_revision,
                    "applied_artifact_sha256": policy_res.applied_artifact_sha256,
                    "artifact_sha256": art["content_hash"],
                },
            )

            client.update_conversation_metadata(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                metadata={
                    "record_type": "decision_record",
                    "decision_id": decision_id,
                    "request_id": request.request_id,
                    "run_id": run_id,
                    "run_label": run_label,
                    "run_state": RunState.EVALUATED.value,
                    "outcome": policy_res.outcome,
                    "reason_code": policy_res.reason_code,
                    "applied_exception_id": policy_res.applied_exception_id,
                    "applied_revision": policy_res.applied_revision,
                    "applied_artifact_sha256": policy_res.applied_artifact_sha256,
                    "artifact_sha256": art["content_hash"],
                    "artifact_id": art.get("artifact_id"),
                    "memory_id": mem_id,
                },
            )

            msg = client.add_message(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                input_text=(
                    f"Evaluate return {decision_id} ({request.supplier_id} / {request.sku} / "
                    f"lot='{request.lot_code}') from intake artifact {intake_sha[:12]}."
                ),
                output_text=(
                    f"Outcome={policy_res.outcome} (fee={policy_res.restocking_fee_pct}%, "
                    f"window={policy_res.return_window_days}d, applied={applied_label}). "
                    f"Decision artifact sha256={art['content_hash']}."
                ),
                reasoning=policy_res.summary,
                plan=[
                    "artifact_get verified intake JSON from Meko",
                    "memory_search & context_search for live supplier exceptions and base policy",
                    "artifact_get + SHA-256 verify all candidate exception revisions",
                    "run deterministic typed policy engine (exact supplier/SKU/lot/approval/expiry)",
                    "artifact_put immutable decision record & memory_add summary",
                ],
                metadata={
                    "record_type": "decision_record",
                    "decision_id": decision_id,
                    "outcome": policy_res.outcome,
                    "applied_exception_id": policy_res.applied_exception_id,
                    "applied_revision": policy_res.applied_revision,
                    "artifact_sha256": art["content_hash"],
                    "memory_id": mem_id,
                },
                seed=f"eval-{decision_id}-{run_label}-{art['content_hash'][:12]}",
            )

            return {
                **decision_record,
                "decision_artifact_sha256": art["content_hash"],
                "decision_artifact_id": art.get("artifact_id"),
                "decision_memory_id": mem_id,
                "decision_message_id": msg.get("message_id"),
            }
        except (MekoConnectionError, MekoIntegrityError) as exc:
            # Explicit fail-closed result: NEVER fabricate evidence or auto-approve when Meko fails!
            return {
                "record_type": "decision_record",
                "decision_id": decision_id,
                "run_id": run_id,
                "run_label": run_label,
                "run_state": RunState.DEPENDENCY_FAILED.value,
                "evaluated_at": eval_ts,
                "evaluator_agent_id": self.agent_id,
                "outcome": DecisionOutcome.HOLD_FOR_REVIEW.value,
                "restocking_fee_pct": 15,
                "return_window_days": 30,
                "reason_code": "meko_dependency_failure_fail_closed",
                "summary": (
                    "Meko shared context dependency failed; decision held fail-closed for manual review. "
                    f"Error: {exc}"
                ),
                "applied_exception": None,
                "dependency_error": str(exc),
                "candidates_evaluated": [],
                "meko_retrieval": None,
            }


class AuditReplayAgent:
    """Agent 4 (Auditor & Replay Engine): Reconstructs Meko traces, replays on v2, flags impact."""

    agent_id = AGENT_AUDIT_REPLAY

    def __init__(
        self,
        *,
        datapack_name: str = DEFAULT_DATAPACK_NAME,
        mcp_url: str | None = None,
        data_dir: Path | None = None,
        token: str | None = None,
    ) -> None:
        self.datapack_name = datapack_name
        self.mcp_url = mcp_url
        self.data_dir = data_dir
        self.token = token

    def _connect_and_list(self, session_tag: str) -> tuple[MekoMCPClient, str, str, list[dict[str, Any]]]:
        client = _make_client(
            f"exception-replay-auditor-{session_tag}",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=f"audit-session-{session_tag}",
            title=f"Audit & Replay Session ({session_tag})",
            metadata={"record_type": "audit_reader_session", "session_tag": session_tag},
        )
        convs = client.list_all_conversations(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
        )
        return client, dp_id, conv_id, convs

    def load_workspace_snapshot(self) -> dict[str, Any]:
        """Load the complete live state directly from Meko (zero local cache/mock JSON)."""
        client, dp_id, conv_id, convs = self._connect_and_list("live-snapshot")
        revisions = _load_all_revisions_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
        )
        now_iso = utc_now_iso()
        governing = effective_governing_revisions(revisions, evaluated_at=now_iso)
        latest_approved = latest_approved_revisions_by_exception(revisions, evaluated_at=now_iso)

        intakes: dict[str, dict[str, Any]] = {}
        decisions: list[dict[str, Any]] = []
        replays: list[dict[str, Any]] = []
        audit_reports: list[dict[str, Any]] = []
        kb_docs: list[dict[str, Any]] = []

        for conv in convs:
            meta = conv.get("metadata") or {}
            rtype = meta.get("record_type")
            art_sha = meta.get("artifact_sha256")
            if rtype == "base_policy_kb":
                kb_docs.append(
                    {
                        "conversation_id": conv.get("id"),
                        "filename": meta.get("filename"),
                        "created_at": conv.get("created_at"),
                    }
                )
            elif rtype == "return_intake" and art_sha:
                payload, _ = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=art_sha,
                )
                intakes[str(meta.get("decision_id"))] = {
                    **payload,
                    "intake_conversation_id": conv.get("id"),
                    "intake_artifact_sha256": art_sha,
                    "intake_memory_id": meta.get("memory_id"),
                }
            elif rtype == "decision_record" and art_sha:
                payload, _ = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=art_sha,
                )
                # Annotate live staleness relative to current approved revisions
                applied = payload.get("applied_exception")
                stale = False
                superseded_by = None
                if applied and applied.get("exception_id"):
                    gov = governing.get(applied["exception_id"])
                    if gov and gov.revision.revision > int(applied["revision"]):
                        stale = True
                        superseded_by = {
                            "revision": gov.revision.revision,
                            "approval_status": gov.revision.approval_status,
                            "artifact_sha256": gov.artifact_sha256,
                            "lot_scope": gov.revision.lot_scope,
                            "approved_by": gov.revision.approved_by,
                        }
                decisions.append(
                    {
                        **payload,
                        "decision_artifact_sha256": art_sha,
                        "decision_memory_id": meta.get("memory_id"),
                        "stale_evidence": stale,
                        "superseded_by": superseded_by,
                    }
                )
            elif rtype == "replay_comparison" and art_sha:
                payload, _ = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=art_sha,
                )
                replays.append(
                    {
                        **payload,
                        "replay_conversation_id": conv.get("id"),
                        "replay_artifact_sha256": art_sha,
                        "replay_memory_id": meta.get("memory_id"),
                    }
                )
            elif rtype == "audit_report" and art_sha:
                audit_reports.append(
                    {
                        "conversation_id": conv.get("id"),
                        "artifact_sha256": art_sha,
                        "created_at": conv.get("created_at"),
                        "title": conv.get("title"),
                        "summary": meta.get("summary"),
                    }
                )

        decisions.sort(key=lambda d: (d.get("decision_id", ""), d.get("evaluated_at", "")))
        replays.sort(key=lambda r: (r.get("decision_id", ""), r.get("replayed_at", "")))

        # Index latest replay by decision_id
        latest_replay_by_decision: dict[str, dict[str, Any]] = {}
        for r in replays:
            latest_replay_by_decision[str(r.get("decision_id"))] = r

        try:
            meko_st = get_meko_status(self.data_dir)
        except MekoConnectionError:
            meko_st = {"running": True, "server_info": client.server_info}

        now_dt = _parse_iso(now_iso) or datetime.now(timezone.utc)
        rev_dicts = []
        for lr in revisions:
            gov = governing.get(lr.revision.exception_id)
            lat = latest_approved.get(lr.revision.exception_id)
            eff_until = _parse_iso(lr.revision.effective_until)
            is_expired = eff_until is not None and now_dt > eff_until
            is_superseded = (
                lr.revision.approval_status == ApprovalStatus.APPROVED.value
                and gov is not None
                and lr.revision.revision < gov.revision.revision
            )
            is_latest = (
                lat is not None
                and lat.revision.revision == lr.revision.revision
                and not is_expired
            )
            rev_dicts.append(
                {
                    **lr.revision.to_dict(),
                    "artifact_sha256": lr.artifact_sha256,
                    "memory_id": lr.memory_id,
                    "conversation_id": lr.conversation_id,
                    "promoted": lr.promoted,
                    "is_latest_approved": is_latest,
                    "is_expired": is_expired,
                    "is_superseded": is_superseded,
                }
            )

        impacted_count = sum(
            1
            for r in latest_replay_by_decision.values()
            if r.get("delta_status") == ReplayDeltaStatus.IMPACTED_OUTCOME_CHANGED.value
        )
        stale_count = sum(1 for d in decisions if d.get("stale_evidence"))

        return {
            "datapack_name": self.datapack_name,
            "datapack_id": dp_id,
            "meko_server": client.server_info,
            "meko_status": meko_st,
            "knowledge_base_docs": kb_docs,
            "revisions": rev_dicts,
            "decisions": decisions,
            "replays": replays,
            "latest_replay_by_decision": latest_replay_by_decision,
            "audit_reports": audit_reports,
            "stats": {
                "total_revisions": len(rev_dicts),
                "total_intakes": len(intakes),
                "total_decisions": len(decisions),
                "total_replays": len(replays),
                "impacted_decisions": impacted_count,
                "stale_evidence_decisions": stale_count,
                "approved_exception_decisions": sum(
                    1 for d in decisions if d.get("outcome") == DecisionOutcome.APPROVE_EXCEPTION_RETURN.value
                ),
                "standard_policy_decisions": sum(
                    1 for d in decisions if d.get("outcome") == DecisionOutcome.STANDARD_POLICY_RETURN.value
                ),
                "hold_for_review_decisions": sum(
                    1 for d in decisions if d.get("outcome") == DecisionOutcome.HOLD_FOR_REVIEW.value
                ),
            },
        }

    def reconstruct_decision_audit(self, decision_id: str) -> dict[str, Any]:
        """Reconstruct a complete multi-agent audit bundle directly from Meko traces & artifacts."""
        client, dp_id, conv_id, convs = self._connect_and_list(f"reconstruct-{decision_id}")
        revisions = _load_all_revisions_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
        )
        rev_by_key = {(r.revision.exception_id, r.revision.revision): r for r in revisions}
        now_iso = utc_now_iso()
        governing = effective_governing_revisions(revisions, evaluated_at=now_iso)
        latest_approved = latest_approved_revisions_by_exception(revisions, evaluated_at=now_iso)

        # Find all conversations belonging to this decision_id
        intake_convs = []
        decision_convs = []
        replay_convs = []
        for c in convs:
            meta = c.get("metadata") or {}
            if meta.get("decision_id") != decision_id:
                continue
            rt = meta.get("record_type")
            if rt == "return_intake":
                intake_convs.append(c)
            elif rt == "decision_record":
                decision_convs.append(c)
            elif rt == "replay_comparison":
                replay_convs.append(c)

        if not decision_convs and not intake_convs:
            raise KeyError(f"Decision {decision_id} not found in Meko datapack {self.datapack_name}")

        traces: list[dict[str, Any]] = []
        verified_artifacts: list[dict[str, Any]] = []
        decision_records: list[dict[str, Any]] = []
        replay_records: list[dict[str, Any]] = []
        referenced_rev_keys: set[tuple[str, int]] = set()

        def _pull_trace(c: dict[str, Any], label: str) -> dict[str, Any]:
            owner = str(c.get("agent_id") or "")
            cid = str(c.get("id"))
            full = client.get_conversation_with_messages(
                datapack_id=dp_id,
                conversation_id=cid,
                owner_agent_id=owner,
            )
            return {
                "stage": label,
                "conversation_id": cid,
                "owner_agent_id": owner,
                "title": full.get("title"),
                "created_at": full.get("created_at"),
                "metadata": full.get("metadata"),
                "messages": full.get("messages") or [],
            }

        for ic in intake_convs:
            traces.append(_pull_trace(ic, "1. Returns Intake"))
            sha = (ic.get("metadata") or {}).get("artifact_sha256")
            if sha:
                payload, art_meta = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=sha,
                )
                verified_artifacts.append(
                    {
                        "role": "intake_snapshot",
                        "filename": art_meta.get("filename"),
                        "artifact_id": art_meta.get("artifact_id"),
                        "content_hash": sha,
                        "sha256_verified": True,
                        "payload": payload,
                    }
                )

        for dc in sorted(decision_convs, key=lambda x: x.get("created_at", "")):
            traces.append(_pull_trace(dc, "2. Independent Evaluator Decision"))
            meta = dc.get("metadata") or {}
            sha = meta.get("artifact_sha256")
            if sha:
                payload, art_meta = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=sha,
                )
                mem_verified = None
                if meta.get("memory_id"):
                    mem_verified = client.memory_get_by_id(
                        datapack_id=dp_id,
                        conversation_id=conv_id,
                        agent_id=self.agent_id,
                        memory_id=meta["memory_id"],
                    )
                decision_records.append(
                    {
                        **payload,
                        "decision_artifact_sha256": sha,
                        "decision_memory_verified": bool(mem_verified and mem_verified.get("id")),
                    }
                )
                verified_artifacts.append(
                    {
                        "role": "decision_record",
                        "filename": art_meta.get("filename"),
                        "artifact_id": art_meta.get("artifact_id"),
                        "content_hash": sha,
                        "sha256_verified": True,
                        "payload": payload,
                    }
                )
                applied = payload.get("applied_exception")
                if applied and applied.get("exception_id"):
                    referenced_rev_keys.add((applied["exception_id"], int(applied["revision"])))
                    lat = latest_approved.get(applied["exception_id"])
                    if lat:
                        referenced_rev_keys.add((lat.revision.exception_id, lat.revision.revision))

        for rc in sorted(replay_convs, key=lambda x: x.get("created_at", "")):
            traces.append(_pull_trace(rc, "3. Audit Replay Comparison"))
            sha = (rc.get("metadata") or {}).get("artifact_sha256")
            if sha:
                payload, art_meta = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=sha,
                )
                replay_records.append({**payload, "replay_artifact_sha256": sha})
                verified_artifacts.append(
                    {
                        "role": "replay_comparison",
                        "filename": art_meta.get("filename"),
                        "artifact_id": art_meta.get("artifact_id"),
                        "content_hash": sha,
                        "sha256_verified": True,
                        "payload": payload,
                    }
                )

        # Pull steward traces & artifacts for every referenced exception revision (v1 + v2)
        for key in sorted(referenced_rev_keys):
            lr = rev_by_key.get(key)
            if not lr:
                continue
            steward_conv = next((c for c in convs if str(c.get("id")) == lr.conversation_id), None)
            if steward_conv:
                traces.append(
                    _pull_trace(
                        steward_conv,
                        f"0. Policy Steward ({lr.revision.exception_id} v{lr.revision.revision})",
                    )
                )
            verified_artifacts.append(
                {
                    "role": f"exception_revision_{lr.revision.exception_id}_v{lr.revision.revision}",
                    "filename": f"{lr.revision.exception_id}-v{lr.revision.revision}.json",
                    "content_hash": lr.artifact_sha256,
                    "sha256_verified": True,
                    "memory_id": lr.memory_id,
                    "promoted": lr.promoted,
                    "payload": lr.revision.to_dict(),
                }
            )

        traces.sort(key=lambda t: t["stage"])
        return {
            "decision_id": decision_id,
            "datapack_id": dp_id,
            "reconstructed_at": utc_now_iso(),
            "auditor_agent_id": self.agent_id,
            "historical_decisions": decision_records,
            "replays": replay_records,
            "verified_artifacts": verified_artifacts,
            "multi_agent_traces": traces,
            "all_sha256_verified": all(a.get("sha256_verified") for a in verified_artifacts),
        }

    def replay_decisions(
        self,
        *,
        decision_ids: list[str] | None = None,
        reason: str = "Replay after human-approved supplier exception correction",
        replayed_at: str | None = None,
    ) -> dict[str, Any]:
        """Replay historical decisions against current live approved revisions in Meko.

        Historical v1 decisions and their exact evidence artifacts remain untouched.
        """
        replay_ts = replayed_at or utc_now_iso()
        batch_id = f"replay-{uuid.uuid4().hex[:8]}"
        client, dp_id, session_cid, convs = self._connect_and_list(batch_id)

        # Load current live revisions from Meko (SHA-256 verified)
        live_revisions = _load_all_revisions_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=session_cid,
            agent_id=self.agent_id,
        )
        governing = effective_governing_revisions(live_revisions, evaluated_at=replay_ts)
        rev_by_key = {(r.revision.exception_id, r.revision.revision): r for r in live_revisions}

        # Pick original (earliest) decision record per decision_id so v1 history is preserved cleanly
        original_by_id: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        for c in sorted(convs, key=lambda x: x.get("created_at", "")):
            meta = c.get("metadata") or {}
            if meta.get("record_type") != "decision_record":
                continue
            did = str(meta.get("decision_id") or "")
            if not did:
                continue
            if decision_ids is not None and did not in decision_ids:
                continue
            if did in original_by_id:
                continue
            art_sha = meta.get("artifact_sha256")
            if not art_sha:
                continue
            payload, _ = client.artifact_get_json(
                datapack_id=dp_id,
                conversation_id=session_cid,
                agent_id=self.agent_id,
                content_hash=art_sha,
            )
            original_by_id[did] = (c, {**payload, "decision_artifact_sha256": art_sha})

        results: list[dict[str, Any]] = []
        for did in sorted(original_by_id.keys()):
            orig_conv, orig = original_by_id[did]
            intake_sha = (orig.get("intake_evidence") or {}).get("intake_artifact_sha256")
            if intake_sha:
                intake_payload, _ = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=session_cid,
                    agent_id=self.agent_id,
                    content_hash=intake_sha,
                )
                request = ReturnRequest.from_dict(intake_payload)
            else:
                request = ReturnRequest.from_dict(orig["request"])

            # Run live Meko search during replay for complete retrieval trace (memory + promoted KB)
            query = (
                f"SUPPLIER_EXCEPTION {request.supplier_id} {request.supplier_name} "
                f"{request.sku} {request.lot_code}"
            ).strip()
            mem_hits = client.memory_search(
                datapack_id=dp_id,
                conversation_id=session_cid,
                agent_id=self.agent_id,
                query=query,
                limit=15,
            )
            ctx_hits = client.context_search(
                datapack_id=dp_id,
                conversation_id=session_cid,
                agent_id=self.agent_id,
                query=query,
                limit=10,
            )
            score_by_mid = {
                str(h["id"]): round(float(h["score"]), 4)
                for h in mem_hits
                if h.get("id") and isinstance(h.get("score"), (int, float))
            }
            for k in (ctx_hits.get("results") or {}).get("knowledge_base") or []:
                k_mid = (k.get("metadata_filters") or {}).get("memory_id")
                k_score = k.get("rerank_score")
                if k_mid and isinstance(k_score, (int, float)):
                    score_by_mid[str(k_mid)] = round(float(k_score), 4)
            scored_revs = [
                LoadedRevision(
                    revision=r.revision,
                    artifact_sha256=r.artifact_sha256,
                    memory_id=r.memory_id,
                    conversation_id=r.conversation_id,
                    promoted=r.promoted,
                    meko_search_score=score_by_mid.get(r.memory_id or ""),
                )
                for r in live_revisions
            ]

            # Compare the immutable original request against policy effective at replay_ts
            # (preserving original intake inputs and original historical v1 decision artifact).
            replay_eval = evaluate_return_policy(
                request,
                scored_revs,
                evaluated_at=replay_ts,
            )

            before_outcome = str(orig.get("outcome"))
            after_outcome = replay_eval.outcome
            before_applied = orig.get("applied_exception")
            after_applied = (
                {
                    "exception_id": replay_eval.applied_exception_id,
                    "revision": replay_eval.applied_revision,
                    "artifact_sha256": replay_eval.applied_artifact_sha256,
                    "memory_id": replay_eval.applied_memory_id,
                    "approved_by": replay_eval.applied_approved_by,
                }
                if replay_eval.applied_exception_id
                else None
            )

            stale_evidence = False
            lot_scope_diff: dict[str, Any] | None = None
            if before_applied and before_applied.get("exception_id"):
                eid = before_applied["exception_id"]
                old_num = int(before_applied["revision"])
                old_rev = rev_by_key.get((eid, old_num))
                gov_rev = governing.get(eid)
                if gov_rev and gov_rev.revision.revision > old_num:
                    stale_evidence = True
                    old_lots = set(old_rev.revision.lot_scope) if old_rev else set()
                    new_lots = (
                        set()
                        if gov_rev.revision.approval_status == ApprovalStatus.REVOKED.value
                        else set(gov_rev.revision.lot_scope)
                    )
                    lot_scope_diff = {
                        "exception_id": eid,
                        "from_revision": old_num,
                        "to_revision": gov_rev.revision.revision,
                        "to_status": gov_rev.revision.approval_status,
                        "removed_lots": sorted(old_lots - new_lots),
                        "added_lots": sorted(new_lots - old_lots),
                        "retained_lots": sorted(old_lots & new_lots),
                        "old_artifact_sha256": before_applied.get("artifact_sha256"),
                        "new_artifact_sha256": gov_rev.artifact_sha256,
                    }

            if before_outcome != after_outcome:
                delta_status = ReplayDeltaStatus.IMPACTED_OUTCOME_CHANGED.value
            elif after_outcome == DecisionOutcome.APPROVE_EXCEPTION_RETURN.value:
                delta_status = ReplayDeltaStatus.UNCHANGED_STILL_COVERED.value
            elif after_outcome == DecisionOutcome.HOLD_FOR_REVIEW.value:
                delta_status = ReplayDeltaStatus.UNCHANGED_HOLD.value
            else:
                delta_status = ReplayDeltaStatus.UNCHANGED_OUT_OF_SCOPE.value

            replay_conv_id = client.create_conversation(
                datapack_id=dp_id,
                agent_id=self.agent_id,
                session_id=f"replay-{did}-{batch_id}",
                title=f"Replay {did}: {before_outcome} -> {after_outcome} ({delta_status})",
                metadata={
                    "record_type": "replay_comparison_in_progress",
                    "decision_id": did,
                    "batch_id": batch_id,
                },
            )

            replay_record: dict[str, Any] = {
                "record_type": "replay_comparison",
                "replay_batch_id": batch_id,
                "decision_id": did,
                "request_id": request.request_id,
                "run_state": RunState.REPLAYED.value,
                "replayed_at": replay_ts,
                "reason": reason,
                "auditor_agent_id": self.agent_id,
                "replay_conversation_id": replay_conv_id,
                "delta_status": delta_status,
                "impacted": before_outcome != after_outcome,
                "stale_evidence_detected": stale_evidence,
                "historical_claim_preserved": True,
                "before": {
                    "outcome": before_outcome,
                    "restocking_fee_pct": orig.get("restocking_fee_pct"),
                    "return_window_days": orig.get("return_window_days"),
                    "reason_code": orig.get("reason_code"),
                    "summary": orig.get("summary"),
                    "applied_exception": before_applied,
                    "decision_artifact_sha256": orig.get("decision_artifact_sha256"),
                    "decision_conversation_id": orig_conv.get("id"),
                    "evaluated_at": orig.get("evaluated_at"),
                },
                "after": {
                    "outcome": after_outcome,
                    "restocking_fee_pct": replay_eval.restocking_fee_pct,
                    "return_window_days": replay_eval.return_window_days,
                    "reason_code": replay_eval.reason_code,
                    "summary": replay_eval.summary,
                    "applied_exception": after_applied,
                    "candidates_evaluated": [c.to_dict() for c in replay_eval.candidates],
                },
                "restocking_fee_delta_pct": int(replay_eval.restocking_fee_pct)
                - int(orig.get("restocking_fee_pct", 0)),
                "lot_scope_diff": lot_scope_diff,
                "request": request.to_dict(),
            }

            art = client.artifact_put_json(
                datapack_id=dp_id,
                conversation_id=replay_conv_id,
                agent_id=self.agent_id,
                filename=f"{did}-replay-{batch_id}.json",
                payload=replay_record,
            )

            mem_text = (
                f"REPLAY_RESULT {did} batch={batch_id} | delta={delta_status} "
                f"| impacted={replay_record['impacted']} stale={stale_evidence} "
                f"| before={before_outcome} after={after_outcome} "
                f"| supplier={request.supplier_id} sku={request.sku} lot={request.lot_code or 'MISSING'} "
                f"| replay_sha256={art['content_hash']}"
            )
            mem_id, _ = client.memory_add(
                datapack_id=dp_id,
                conversation_id=replay_conv_id,
                agent_id=self.agent_id,
                text=mem_text,
                metadata={
                    "record_type": "replay_comparison",
                    "decision_id": did,
                    "batch_id": batch_id,
                    "delta_status": delta_status,
                    "impacted": replay_record["impacted"],
                    "stale_evidence_detected": stale_evidence,
                    "artifact_sha256": art["content_hash"],
                },
            )

            client.update_conversation_metadata(
                datapack_id=dp_id,
                conversation_id=replay_conv_id,
                agent_id=self.agent_id,
                metadata={
                    "record_type": "replay_comparison",
                    "decision_id": did,
                    "batch_id": batch_id,
                    "delta_status": delta_status,
                    "impacted": replay_record["impacted"],
                    "stale_evidence_detected": stale_evidence,
                    "run_state": RunState.REPLAYED.value,
                    "artifact_sha256": art["content_hash"],
                    "artifact_id": art.get("artifact_id"),
                    "memory_id": mem_id,
                },
            )

            client.add_message(
                datapack_id=dp_id,
                conversation_id=replay_conv_id,
                agent_id=self.agent_id,
                input_text=(
                    f"Replay decision {did} (original artifact {orig.get('decision_artifact_sha256', '')[:12]}) "
                    f"against live approved Meko revisions. Reason: {reason}."
                ),
                output_text=(
                    f"Replay delta={delta_status}: {before_outcome} -> {after_outcome} "
                    f"(stale_evidence={stale_evidence}, historical_v1_preserved=True). "
                    f"Replay artifact sha256={art['content_hash']}."
                ),
                reasoning=replay_eval.summary,
                plan=[
                    "artifact_get original immutable decision & intake from Meko",
                    "memory_search & artifact_get current live approved revisions",
                    "re-run typed policy without mutating historical v1 artifact",
                    "artifact_put immutable before/after replay comparison",
                ],
                metadata={
                    "record_type": "replay_comparison",
                    "decision_id": did,
                    "delta_status": delta_status,
                    "impacted": replay_record["impacted"],
                    "artifact_sha256": art["content_hash"],
                },
                seed=f"replay-{did}-{art['content_hash'][:12]}",
            )

            results.append(
                {
                    **replay_record,
                    "replay_artifact_sha256": art["content_hash"],
                    "replay_memory_id": mem_id,
                }
            )

        impacted = [r for r in results if r["impacted"]]
        return {
            "replay_batch_id": batch_id,
            "replayed_at": replay_ts,
            "datapack_id": dp_id,
            "total_replayed": len(results),
            "impacted_count": len(impacted),
            "impacted_decision_ids": [r["decision_id"] for r in impacted],
            "stale_evidence_count": sum(1 for r in results if r["stale_evidence_detected"]),
            "results": results,
        }

    def generate_audit_report(self) -> dict[str, Any]:
        """Generate a human-readable + machine-verifiable Audit Report from live Meko traces."""
        snap = self.load_workspace_snapshot()
        client = _make_client(
            "exception-replay-audit-report",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = snap["datapack_id"]
        ts = utc_now_iso()
        report_id = f"AUDIT-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"

        lines: list[str] = [
            f"# Exception Replay Audit Report ({report_id})",
            "",
            f"- **Generated At**: `{ts}`",
            f"- **Meko Server**: `{snap['meko_server'].get('name')} {snap['meko_server'].get('version')}`",
            f"- **Meko Datapack**: `{snap['datapack_name']}` (`{dp_id}`)",
            f"- **Decisions Audited**: {snap['stats']['total_decisions']}",
            f"- **Exception Revisions Recorded**: {snap['stats']['total_revisions']}",
            f"- **Replay Comparisons Recorded**: {snap['stats']['total_replays']}",
            f"- **Impacted Decisions Flagged (Before/After Changed)**: {snap['stats']['impacted_decisions']}",
            f"- **Historical Decisions Citing Superseded Evidence**: {snap['stats']['stale_evidence_decisions']}",
            "",
            "## 1. Immutable Supplier Exception Revisions in Meko",
            "",
            "| Exception ID | Rev | Status | Supplier | SKU | Lot Scope | Approved By | Promoted | Artifact SHA-256 |",
            "|---|---:|---|---|---|---|---|---|---|",
        ]
        for rev in snap["revisions"]:
            state_badge = rev["approval_status"]
            if rev.get("is_superseded"):
                state_badge += " (SUPERSEDED)"
            elif rev.get("is_expired"):
                state_badge += " (EXPIRED)"
            elif rev.get("is_latest_approved"):
                state_badge += " (ACTIVE)"
            lines.append(
                f"| `{rev['exception_id']}` | v{rev['revision']} | {state_badge} | "
                f"`{rev['supplier_id']}` | `{rev['sku']}` | `{', '.join(rev['lot_scope'])}` | "
                f"{rev.get('approved_by') or '—'} | {'Yes' if rev.get('promoted') else 'No'} | "
                f"`{rev['artifact_sha256'][:16]}...` |"
            )

        lines.extend(
            [
                "",
                "## 2. Audited Decisions & Replay Impact Matrix",
                "",
                "| Decision ID | Supplier / SKU / Lot | Historical Outcome | Applied Rule | Replay Outcome | Delta Status | Stale? | Decision SHA-256 |",
                "|---|---|---|---|---|---|---|---|",
            ]
        )
        latest_replays = snap["latest_replay_by_decision"]
        for d in snap["decisions"]:
            req = d["request"]
            applied = d.get("applied_exception")
            applied_str = (
                f"`{applied['exception_id']} v{applied['revision']}`" if applied else "None"
            )
            rep = latest_replays.get(d["decision_id"])
            rep_out = rep["after"]["outcome"] if rep else "—"
            rep_delta = rep["delta_status"] if rep else "NOT_REPLAYED"
            stale_str = "YES" if d.get("stale_evidence") else "No"
            lines.append(
                f"| `{d['decision_id']}` ({d.get('run_label')}) | "
                f"`{req['supplier_id']}` / `{req['sku']}` / `{req['lot_code'] or 'MISSING'}` | "
                f"`{d['outcome']}` | {applied_str} | `{rep_out}` | `{rep_delta}` | {stale_str} | "
                f"`{d['decision_artifact_sha256'][:14]}...` |"
            )

        impacted_replays = [
            r
            for r in latest_replays.values()
            if r.get("delta_status") == ReplayDeltaStatus.IMPACTED_OUTCOME_CHANGED.value
        ]
        lines.extend(["", "## 3. Impacted Decisions Requiring Ops Follow-Up", ""])
        if not impacted_replays:
            lines.append("_No impacted decisions detected._")
        else:
            for r in sorted(impacted_replays, key=lambda x: x["decision_id"]):
                diff = r.get("lot_scope_diff") or {}
                lines.append(
                    f"- **`{r['decision_id']}`** (`{r['request']['supplier_id']}` / "
                    f"`{r['request']['sku']}` / `{r['request']['lot_code']}`): "
                    f"**Before**: `{r['before']['outcome']}` ({r['before']['restocking_fee_pct']}% fee, "
                    f"applied `{(r['before'].get('applied_exception') or {}).get('exception_id')} "
                    f"v{(r['before'].get('applied_exception') or {}).get('revision')}`, "
                    f"preserved artifact `{r['before']['decision_artifact_sha256'][:16]}...`) → "
                    f"**After Replay**: `{r['after']['outcome']}` ({r['after']['restocking_fee_pct']}% fee, "
                    f"reason `{r['after']['reason_code']}`). "
                    f"Removed lots: `{diff.get('removed_lots', [])}`."
                )

        markdown = "\n".join(lines) + "\n"
        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=f"audit-report-{report_id}",
            title=f"Generated Audit Report {report_id}",
            metadata={"record_type": "audit_report_in_progress", "report_id": report_id},
        )
        art = client.artifact_put_text(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            filename=f"{report_id}.md",
            text=markdown,
            content_type="text/markdown",
        )
        summary_str = (
            f"{snap['stats']['total_decisions']} decisions audited, "
            f"{snap['stats']['impacted_decisions']} impacted after replay"
        )
        client.update_conversation_metadata(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            metadata={
                "record_type": "audit_report",
                "report_id": report_id,
                "artifact_sha256": art["content_hash"],
                "artifact_id": art.get("artifact_id"),
                "summary": summary_str,
            },
        )
        client.add_message(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            input_text=f"Generate audit report {report_id} from live Meko traces.",
            output_text=f"Stored audit report {report_id}.md (sha256={art['content_hash']}): {summary_str}.",
            reasoning="Synthesized directly from SHA-256-verified Meko artifacts and multi-agent conversation traces.",
            plan=["load live snapshot from Meko", "render markdown audit report", "artifact_put report to Meko"],
            metadata={"record_type": "audit_report", "report_id": report_id, "artifact_sha256": art["content_hash"]},
            seed=f"audit-report-{art['content_hash'][:12]}",
        )

        return {
            "report_id": report_id,
            "conversation_id": conv_id,
            "artifact_id": art.get("artifact_id"),
            "artifact_sha256": art["content_hash"],
            "summary": summary_str,
            "markdown": markdown,
        }
