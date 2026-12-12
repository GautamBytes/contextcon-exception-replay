"""Four independently-started Meko MCP agents for Exception Replay.

Each agent class opens its own fresh `MekoMCPClient` session with its own `agent_id`
and communicates exclusively through Meko (datapack, artifacts, memories, knowledge base,
and conversation traces). There is no hidden in-process database or seeded JSON fallback.
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from dataclasses import replace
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
    IntakeAliasMapping,
    ReplayDeltaStatus,
    ReturnRequest,
    RunState,
    SupplierBulletinVersion,
    SupplierExceptionRevision,
    sha256_json,
    utc_now_iso,
)
from .policy import (
    LoadedAliasMapping,
    LoadedRevision,
    LoadedSupplierBulletin,
    _parse_iso,
    clause_exists_in_artifact,
    clause_supports_mapping,
    effective_governing_bulletins,
    effective_governing_mappings,
    effective_governing_revisions,
    evaluate_return_policy,
    find_contradictory_bulletin_keys,
    latest_approved_revisions_by_exception,
    resolve_intake_learning,
    strip_meko_chunk_headers,
    verify_mapping_bulletin_evidence,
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


def _load_all_alias_mappings_from_meko(
    client: MekoMCPClient,
    *,
    datapack_id: str,
    conversation_id: str,
    agent_id: str,
    score_by_memory_id: dict[str, float] | None = None,
) -> list[LoadedAliasMapping]:
    """Load and SHA-256-verify every governed intake alias mapping directly from Meko."""
    convs = client.list_all_conversations(
        datapack_id=datapack_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
    )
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
    loaded: list[LoadedAliasMapping] = []
    for conv in convs:
        meta = conv.get("metadata") or {}
        if meta.get("record_type") != "intake_alias_mapping":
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
        mapping = IntakeAliasMapping.from_dict(payload)
        dedup_key = (mapping.mapping_id, mapping.revision, art_sha)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        mem_id = meta.get("memory_id")
        is_promoted = False
        if promoted_shape_valid and bool(meta.get("promoted", False)) and mem_id:
            if promoted_ids_page1 is not None and str(mem_id) in promoted_ids_page1:
                is_promoted = True
            elif not promoted_list_complete:
                receipt_ok = bool(meta.get("promote_verified_at")) and str(mem_id) in set(
                    meta.get("promote_receipt_ids") or []
                )
                if receipt_ok:
                    kb_check = client.context_search(
                        datapack_id=datapack_id,
                        conversation_id=conversation_id,
                        agent_id=agent_id,
                        query=f"{mapping.mapping_id} rev={mapping.revision} {art_sha[:16]}",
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
            LoadedAliasMapping(
                mapping=mapping,
                artifact_sha256=art_sha,
                memory_id=mem_id,
                conversation_id=str(conv.get("id")),
                promoted=is_promoted,
                meko_search_score=score,
            )
        )
    loaded.sort(key=lambda x: (x.mapping.mapping_id, x.mapping.revision))
    return loaded


def _load_all_bulletins_from_meko(
    client: MekoMCPClient,
    *,
    datapack_id: str,
    conversation_id: str,
    agent_id: str,
) -> list[LoadedSupplierBulletin]:
    """Load all active SHA-256-verified supplier bulletins (manifest + original text) from Meko."""
    convs = client.list_all_conversations(
        datapack_id=datapack_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
    )
    loaded: list[LoadedSupplierBulletin] = []
    seen_keys: set[tuple[str, int, str, str]] = set()
    for conv in convs:
        meta = conv.get("metadata") or {}
        if meta.get("record_type") != "supplier_bulletin":
            continue
        manifest_sha = meta.get("manifest_artifact_sha256")
        if not manifest_sha:
            continue
        manifest_payload, _ = client.artifact_get_json(
            datapack_id=datapack_id,
            conversation_id=conversation_id,
            agent_id=agent_id,
            content_hash=manifest_sha,
        )
        bulletin = SupplierBulletinVersion.from_dict(manifest_payload)
        if not bulletin.artifact_sha256 or not bulletin.document_id:
            continue
        dedup_key = (
            bulletin.bulletin_id.strip().upper(),
            int(bulletin.version),
            bulletin.artifact_sha256.strip().lower(),
            bulletin.document_id.strip(),
        )
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        body_text, _ = client.artifact_get_text(
            datapack_id=datapack_id,
            conversation_id=conversation_id,
            agent_id=agent_id,
            content_hash=bulletin.artifact_sha256,
        )
        loaded.append(
            LoadedSupplierBulletin(
                bulletin=bulletin,
                artifact_sha256=bulletin.artifact_sha256,
                artifact_text=body_text,
                conversation_id=str(conv.get("id")),
                indexing_completed=bool(meta.get("indexing_completed", False)),
            )
        )
    loaded.sort(key=lambda x: (x.bulletin.bulletin_id, x.bulletin.version))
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

    def upload_supplier_bulletin(
        self,
        *,
        bulletin_id: str,
        version: int,
        supplier_id: str,
        supplier_name: str,
        sku: str,
        title: str,
        body_text: str,
        effective_from: str = "2026-12-01T00:00:00Z",
        effective_until: str = "2027-03-31T23:59:59Z",
        uploaded_by: str = "ops-director-priya",
        supersedes_version: int | None = None,
        notes: str = "",
        wait_seconds: float = 20.0,
    ) -> dict[str, Any]:
        """Index a supplier bulletin in Meko KB and store its original contents as an immutable artifact.

        Activates the version (`record_type='supplier_bulletin'`) ONLY after KB indexing reaches
        `completed` and the real Meko KB `document_id` is bound to the SHA-256-verified artifact.
        """
        cleaned_body = (body_text or "").strip()
        if not cleaned_body or len(cleaned_body) < 20:
            raise ValueError("Supplier bulletin body_text must be at least 20 characters.")
        if version < 1:
            raise ValueError("Bulletin version must be >= 1.")
        if _parse_iso(effective_from) is None or _parse_iso(effective_until) is None:
            raise ValueError("effective_from and effective_until must be valid ISO-8601 UTC timestamps.")

        client = _make_client(
            f"exception-replay-steward-bulletin-{bulletin_id}-v{version}",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        body_sha = hashlib.sha256(cleaned_body.encode("utf-8")).hexdigest()
        filename = f"{bulletin_id}-v{version}-{body_sha[:12]}.md"
        session_id = f"bulletin-{bulletin_id}-v{version}-{body_sha[:12]}"

        # Start as pending — never active until KB indexing succeeds and real document_id is bound!
        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=session_id,
            title=f"Supplier Bulletin {bulletin_id} v{version}: {title}",
            metadata={
                "record_type": "supplier_bulletin_pending",
                "bulletin_id": bulletin_id,
                "version": version,
                "supplier_id": supplier_id,
                "sku": sku,
                "artifact_sha256": body_sha,
                "indexing_completed": False,
            },
        )

        # 1. Store original bulletin text as an immutable SHA-256 artifact
        text_art = client.artifact_put_text(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            filename=filename,
            text=cleaned_body,
            content_type="text/markdown",
        )
        if text_art["content_hash"] != body_sha:
            raise MekoIntegrityError("Bulletin artifact SHA-256 mismatch.")

        # 2. Index the exact original bytes in Meko's Knowledge Base and wait until state == completed
        with tempfile.TemporaryDirectory(prefix="meko-bulletin-") as tmpdir:
            tmp_file = Path(tmpdir) / filename
            tmp_file.write_text(cleaned_body, encoding="utf-8")
            up = client.upload_knowledge_file(
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                file_path=tmp_file,
                wait_seconds=wait_seconds,
            )

        final_st = up.get("final_status") or up
        final_state = str(final_st.get("state") or "").lower()
        doc_key = str(final_st.get("document_key") or up.get("document_key") or "")
        if final_state != "completed" or not doc_key:
            raise MekoConnectionError(
                f"Meko KB indexing did not complete for {bulletin_id} v{version}: state='{final_state}', detail={final_st}"
            )

        # 3. Resolve the real Meko KB document_id via knowledgebase_search (verified against SHA-256 bytes!)
        # Build a targeted query using the filename stem + bulletin id + first non-heading line
        body_lines = [ln.strip() for ln in cleaned_body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        probe_excerpt = body_lines[0][:140] if body_lines else cleaned_body[:140]
        probe_query = f"{Path(filename).stem} {bulletin_id} v{version} {sku} {probe_excerpt}"
        kb_hits = client.knowledgebase_search(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            query=probe_query,
            limit=10,
        )
        bound_doc_id = ""
        bound_chunk_sample = ""
        for hit in kb_hits:
            mf = hit.get("metadata_filters") or {}
            if mf.get("source") == "memory":
                continue
            doc_id = str(hit.get("document_id") or "").strip()
            chunk_text = str(hit.get("chunk_text") or "")
            if not doc_id:
                continue
            # Prefer hit whose Meko chunk header cites our exact uploaded filename stem AND matches artifact bytes verbatim
            if clause_exists_in_artifact(chunk_text, cleaned_body):
                if f"Document: {Path(filename).stem}" in chunk_text or not bound_doc_id:
                    bound_doc_id = doc_id
                    bound_chunk_sample = strip_meko_chunk_headers(chunk_text)
                    if f"Document: {Path(filename).stem}" in chunk_text:
                        break

        if not bound_doc_id:
            raise MekoIntegrityError(
                f"Could not bind a real Meko KB document_id verified against artifact bytes for {bulletin_id} v{version}."
            )

        uploaded_at = utc_now_iso()
        manifest = SupplierBulletinVersion(
            bulletin_id=bulletin_id,
            version=version,
            supplier_id=supplier_id,
            supplier_name=supplier_name,
            sku=sku,
            title=title,
            filename=filename,
            document_id=bound_doc_id,
            document_key=doc_key,
            artifact_sha256=body_sha,
            effective_from=effective_from,
            effective_until=effective_until,
            uploaded_by=uploaded_by,
            uploaded_at=uploaded_at,
            supersedes_version=supersedes_version,
            notes=notes,
        )
        manifest_art = client.artifact_put_json(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            filename=f"{bulletin_id}-v{version}-manifest.json",
            payload=manifest.to_dict(),
        )

        # 4. Activate the bulletin version ONLY now that indexing completed & document_id + SHA-256 are bound
        client.update_conversation_metadata(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            metadata={
                "record_type": "supplier_bulletin",
                "bulletin_id": bulletin_id,
                "version": version,
                "supersedes_version": supersedes_version,
                "supplier_id": supplier_id,
                "sku": sku,
                "document_id": bound_doc_id,
                "document_key": doc_key,
                "artifact_sha256": body_sha,
                "manifest_artifact_sha256": manifest_art["content_hash"],
                "filename": filename,
                "indexing_completed": True,
                "uploaded_by": uploaded_by,
                "uploaded_at": uploaded_at,
            },
        )
        msg = client.add_message(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            input_text=(
                f"Index supplier bulletin {bulletin_id} v{version} ({title}) for {supplier_id}/{sku} "
                f"in Meko Knowledge Base and store immutable original artifact."
            ),
            output_text=(
                f"Indexed and activated {bulletin_id} v{version}: kb_document_id={bound_doc_id}, "
                f"artifact_sha256={body_sha}, chunks={final_st.get('chunks_processed', 1)}."
            ),
            reasoning=(
                f"Activated only after Meko KB indexing reached state=completed and knowledgebase_search "
                f"bound real document_id={bound_doc_id} verified against original artifact SHA-256."
            ),
            plan=[
                f"artifact_put original {filename} (sha256={body_sha[:12]}...)",
                "knowledgebase_upload_file & poll until state=completed",
                "knowledgebase_search to bind real document_id against SHA-verified bytes",
                "activate supplier_bulletin version manifest",
            ],
            metadata={
                "record_type": "supplier_bulletin",
                "bulletin_id": bulletin_id,
                "version": version,
                "document_id": bound_doc_id,
                "artifact_sha256": body_sha,
            },
            seed=f"steward-bulletin-{bulletin_id}-v{version}-{body_sha[:12]}",
        )
        return {
            "agent_id": self.agent_id,
            "datapack_id": dp_id,
            "conversation_id": conv_id,
            "message_id": msg.get("message_id"),
            "bulletin": manifest.to_dict(),
            "document_id": bound_doc_id,
            "document_key": doc_key,
            "artifact_sha256": body_sha,
            "manifest_artifact_sha256": manifest_art["content_hash"],
            "indexing_state": final_state,
            "chunks_processed": final_st.get("chunks_processed"),
            "sample_clause": bound_chunk_sample,
        }

    def preview_bulletin_evidence(
        self,
        *,
        bulletin_id: str,
        version: int,
        mapping: IntakeAliasMapping,
        query: str | None = None,
        evaluated_at: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve and deterministically verify a supporting clause from Meko KB for a specific mapping.

        Checks:
        1. `(bulletin_id, version)` exists, is active/governing (not superseded, expired, pre-effective, or contradictory),
           and its artifact SHA-256 matches the immutable bytes read via `artifact_get_text`.
        2. `knowledgebase_search` returns a chunk from the EXACT bound `document_id` (not a promoted memory).
        3. The stripped clause appears verbatim inside the SHA-256-verified artifact text.
        4. The clause deterministically supports the mapping's canonical supplier and part/SKU.
        Treats `rerank_score` strictly as diagnostic metadata.
        """
        eval_ts = evaluated_at or utc_now_iso()
        bid = (bulletin_id or "").strip().upper()
        if not bid or version < 1:
            raise ValueError("Valid evidence_bulletin_id and evidence_bulletin_version (>= 1) are required.")

        client = _make_client(
            f"exception-replay-preview-ev-{bid}-v{version}",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=f"preview-ev-{bid}-v{version}-{uuid.uuid4().hex[:8]}",
            title=f"Preview Bulletin Evidence {bid} v{version}",
            metadata={"record_type": "bulletin_evidence_preview", "bulletin_id": bid, "version": version},
        )
        loaded_bulletins = _load_all_bulletins_from_meko(
            client, datapack_id=dp_id, conversation_id=conv_id, agent_id=self.agent_id
        )

        # Verify bulletin version exists, is non-contradictory, effective, and non-superseded
        eval_dt = _parse_iso(eval_ts) or datetime.now(timezone.utc)
        contradictory = find_contradictory_bulletin_keys(loaded_bulletins)
        for item in loaded_bulletins:
            b = item.bulletin
            if b.bulletin_id.strip().upper() != bid:
                continue
            eff_from = _parse_iso(b.effective_from)
            is_eff = eff_from is None or eval_dt >= eff_from
            if (bid, int(b.version)) in contradictory and (int(b.version) == int(version) or (is_eff and int(b.version) > int(version))):
                raise ValueError(
                    f"contradictory_duplicate_bulletin: Contradictory duplicate versions exist for {bid} v{b.version}."
                )

        target = next(
            (
                item
                for item in loaded_bulletins
                if item.bulletin.bulletin_id.strip().upper() == bid and int(item.bulletin.version) == int(version)
            ),
            None,
        )
        if target is None:
            raise ValueError(
                f"missing_verified_bulletin_evidence: Supplier bulletin '{bulletin_id}' v{version} is not indexed in Meko KB."
            )

        b = target.bulletin
        if not target.indexing_completed or not b.document_id.strip():
            raise ValueError(
                f"missing_verified_bulletin_evidence: Supplier bulletin {bid} v{version} has not completed KB indexing."
            )
        actual_sha = hashlib.sha256(target.artifact_text.encode("utf-8")).hexdigest().lower()
        if actual_sha != b.artifact_sha256.strip().lower() or actual_sha != target.artifact_sha256.strip().lower():
            raise ValueError(f"bulletin_artifact_hash_mismatch: SHA-256 mismatch for {bid} v{version}.")

        eff_from = _parse_iso(b.effective_from)
        if eff_from is not None and eval_dt < eff_from:
            raise ValueError(f"bulletin_not_yet_effective: {bid} v{version} is not effective until {b.effective_from}.")
        eff_until = _parse_iso(b.effective_until)
        if eff_until is not None and eval_dt > eff_until:
            raise ValueError(f"bulletin_expired: {bid} v{version} expired on {b.effective_until}.")

        gov = effective_governing_bulletins(loaded_bulletins, evaluated_at=eval_ts).get(bid)
        if gov is None or int(gov.bulletin.version) > int(version):
            newer = f"v{gov.bulletin.version}" if gov else "newer version"
            raise ValueError(
                f"backing_bulletin_superseded: Supplier bulletin {bid} v{version} was superseded by {newer}; cannot approve new learning against superseded bulletin."
            )

        # Query Meko Knowledge Base using existing knowledgebase_search helper
        search_q = (
            query
            or f"{mapping.source_phrase} {mapping.canonical_supplier_id} {mapping.canonical_supplier_name} {mapping.canonical_sku} {bid}"
        ).strip()
        hits = client.knowledgebase_search(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            query=search_q,
            limit=10,
        )

        bound_hits = [
            h
            for h in hits
            if (h.get("metadata_filters") or {}).get("source") != "memory"
            and str(h.get("document_id") or "").strip() == b.document_id.strip()
        ]
        if not bound_hits:
            raise ValueError(
                f"missing_verified_bulletin_evidence: Meko KB search returned no chunks from bound active document_id={b.document_id} for {bid} v{version}."
            )

        # Verify full bulletin text has no contradicting prohibition/uncertainty before trusting any individual chunk
        doc_ok, doc_code, doc_detail = clause_supports_mapping(target.artifact_text, mapping)
        if not doc_ok:
            err_code = doc_code or "prohibited_or_unclear_bulletin_clause"
            raise ValueError(
                f"{err_code}: Bulletin {bid} v{version} (doc={b.document_id}) "
                f"does not affirmatively support {mapping.canonical_supplier_id} / {mapping.canonical_sku} ({doc_detail})."
            )

        rejection_reasons: list[str] = []
        rejection_codes: list[str] = []
        for hit in bound_hits:
            raw_chunk = str(hit.get("chunk_text") or "")
            clause = strip_meko_chunk_headers(raw_chunk)
            if not clause_exists_in_artifact(clause, target.artifact_text):
                rejection_reasons.append("chunk did not match SHA-256 artifact verbatim")
                continue
            sup_ok, sup_code, sup_detail = clause_supports_mapping(clause, mapping)
            if not sup_ok:
                if sup_code:
                    rejection_codes.append(sup_code)
                rejection_reasons.append(f"{sup_code}: {sup_detail}")
                continue
            raw_score = hit.get("rerank_score")
            diag_score = round(float(raw_score), 4) if isinstance(raw_score, (int, float)) else None
            return {
                "verified": True,
                "bulletin_id": b.bulletin_id,
                "version": b.version,
                "title": b.title,
                "filename": b.filename,
                "document_id": b.document_id,
                "artifact_sha256": b.artifact_sha256,
                "effective_from": b.effective_from,
                "effective_until": b.effective_until,
                "clause_excerpt": clause,
                "diagnostic_kb_score": diag_score,
                "match_type": hit.get("match_type"),
                "query": search_q,
            }

        top_code = (
            "prohibited_or_unclear_bulletin_clause"
            if "prohibited_or_unclear_bulletin_clause" in rejection_codes
            else "unrelated_bulletin_clause"
        )
        raise ValueError(
            f"{top_code}: Retrieved chunk(s) from {bid} v{version} (doc={b.document_id}) "
            f"did not support {mapping.canonical_supplier_id} / {mapping.canonical_sku} "
            f"({'; '.join(rejection_reasons[:3])})."
        )

    def record_alias_mapping(
        self,
        mapping: IntakeAliasMapping,
        *,
        require_verified_bulletin: bool = False,
        evaluated_at: str | None = None,
    ) -> dict[str, Any]:
        """Store an immutable operator-reviewed intake learning and promote ONLY if explicitly approved."""
        verified_evidence: dict[str, Any] | None = None
        if mapping.approval_status == ApprovalStatus.APPROVED.value and (
            require_verified_bulletin or mapping.evidence_bulletin_id
        ):
            if not (mapping.evidence_bulletin_id and mapping.evidence_bulletin_id.strip()) or mapping.evidence_bulletin_version is None:
                raise ValueError(
                    "missing_verified_bulletin_evidence: Approved learning requires an active Meko KB "
                    "evidence_bulletin_id and evidence_bulletin_version."
                )
            verified_evidence = self.preview_bulletin_evidence(
                bulletin_id=mapping.evidence_bulletin_id,
                version=int(mapping.evidence_bulletin_version),
                mapping=mapping,
                evaluated_at=evaluated_at,
            )
            mapping = replace(
                mapping,
                supplier_evidence_ref=f"{verified_evidence['bulletin_id']}-v{verified_evidence['version']}",
                evidence_bulletin_id=verified_evidence["bulletin_id"],
                evidence_bulletin_version=int(verified_evidence["version"]),
                evidence_document_id=verified_evidence["document_id"],
                evidence_artifact_sha256=verified_evidence["artifact_sha256"],
                evidence_clause_excerpt=verified_evidence["clause_excerpt"],
                evidence_kb_score=verified_evidence["diagnostic_kb_score"],
            )

        client = _make_client(
            f"exception-replay-steward-map-{mapping.mapping_id}-v{mapping.revision}",
            mcp_url=self.mcp_url,
            data_dir=self.data_dir,
            token=self.token,
        )
        dp_id = client.ensure_datapack(self.datapack_name, bootstrap_agent_id=self.agent_id)
        payload = mapping.to_dict()
        expected_sha = sha256_json(payload)
        session_id = f"alias-map-{mapping.mapping_id}-v{mapping.revision}-{expected_sha[:12]}"

        conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=session_id,
            title=f"Intake Learning {mapping.mapping_id} v{mapping.revision} ({mapping.approval_status})",
            metadata={
                "record_type": "intake_alias_mapping_pending",
                "mapping_id": mapping.mapping_id,
                "revision": mapping.revision,
                "canonical_supplier_id": mapping.canonical_supplier_id,
                "canonical_sku": mapping.canonical_sku,
                "approval_status": mapping.approval_status,
                "artifact_sha256": expected_sha,
                "promoted": False,
            },
        )

        art = client.artifact_put_json(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            filename=f"{mapping.mapping_id}-v{mapping.revision}.json",
            payload=payload,
        )

        aliases_str = ", ".join(mapping.supplier_aliases) if mapping.supplier_aliases else ""
        req_q_str = ", ".join(mapping.required_qualifiers) if mapping.required_qualifiers else ""
        mem_text = (
            f"INTAKE_LEARNING_MAPPING {mapping.mapping_id} rev={mapping.revision} status={mapping.approval_status} "
            f"| phrase={mapping.source_phrase} "
            f"| warehouse={','.join(mapping.warehouse_scope)} "
            f"| canonical_supplier={mapping.canonical_supplier_id} ({mapping.canonical_supplier_name}) "
            f"| aliases={aliases_str} "
            f"| canonical_sku={mapping.canonical_sku} ({mapping.canonical_part_description}) "
            f"| qualifiers={req_q_str} "
            f"| evidence={mapping.supplier_evidence_ref} "
            f"| approved_by={mapping.approved_by or 'UNAPPROVED'} "
            f"| artifact_sha256={art['content_hash']}"
        )
        mem_id, _ = client.memory_add(
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
            text=mem_text,
            metadata={
                "record_type": "intake_alias_mapping",
                "mapping_id": mapping.mapping_id,
                "revision": mapping.revision,
                "supersedes_revision": mapping.supersedes_revision,
                "warehouse_scope": mapping.warehouse_scope,
                "canonical_supplier_id": mapping.canonical_supplier_id,
                "canonical_sku": mapping.canonical_sku,
                "supplier_evidence_ref": mapping.supplier_evidence_ref,
                "approval_status": mapping.approval_status,
                "approved_by": mapping.approved_by,
                "artifact_sha256": art["content_hash"],
            },
        )

        promoted = False
        promote_result: dict[str, Any] | None = None
        if mapping.approval_status == ApprovalStatus.APPROVED.value:
            if (
                not (mapping.approved_by and mapping.approved_by.strip())
                or not mapping.approved_at
                or not (mapping.supplier_evidence_ref and mapping.supplier_evidence_ref.strip())
            ):
                raise ValueError(
                    f"Cannot publish approved mapping {mapping.mapping_id} v{mapping.revision} "
                    "without approved_by, approved_at, and supplier_evidence_ref."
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
                    f"memory_promote verification failed for {mapping.mapping_id} v{mapping.revision}: {promote_result}"
                )
            promoted = True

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
                "record_type": "intake_alias_mapping",
                "mapping_id": mapping.mapping_id,
                "revision": mapping.revision,
                "supersedes_revision": mapping.supersedes_revision,
                "source_phrase": mapping.source_phrase,
                "warehouse_scope": mapping.warehouse_scope,
                "canonical_supplier_id": mapping.canonical_supplier_id,
                "canonical_sku": mapping.canonical_sku,
                "supplier_evidence_ref": mapping.supplier_evidence_ref,
                "approval_status": mapping.approval_status,
                "approved_by": mapping.approved_by,
                "source_decision_id": mapping.source_decision_id,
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
                f"Record intake learning {mapping.mapping_id} v{mapping.revision}: "
                f"'{mapping.source_phrase}' -> {mapping.canonical_supplier_id}/{mapping.canonical_sku} "
                f"(warehouse={mapping.warehouse_scope}, evidence={mapping.supplier_evidence_ref}, status={mapping.approval_status})."
            ),
            output_text=(
                f"Stored immutable learning artifact sha256={art['content_hash']}, memory_id={mem_id}, promoted={promoted}."
            ),
            reasoning=(
                f"Supplier evidence {mapping.supplier_evidence_ref}: {mapping.reason}. "
                + (
                    f"Operator {mapping.approved_by} approved at {mapping.approved_at}; promoted to Meko Collective Memory."
                    if promoted
                    else "Not approved by operator; kept unpromoted so intake learning remains inactive."
                )
            ),
            plan=[
                f"artifact_put {mapping.mapping_id}-v{mapping.revision}.json",
                "memory_add intake alias learning",
                "memory_promote" if promoted else "skip memory_promote (unapproved/revoked)",
            ],
            metadata={
                "record_type": "intake_alias_mapping",
                "mapping_id": mapping.mapping_id,
                "revision": mapping.revision,
                "artifact_sha256": art["content_hash"],
                "memory_id": mem_id,
                "promoted": promoted,
            },
            seed=f"steward-map-{mapping.mapping_id}-v{mapping.revision}-{expected_sha[:12]}",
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
            "verified_evidence": verified_evidence,
            "mapping": payload,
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
        learning_mode: str = "meko_semantic",
    ) -> dict[str, Any]:
        """Independently start an MCP session, load intake & live Meko context, and decide."""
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
            raw_request = ReturnRequest.from_dict(intake_payload)

            # 2. If intake has unresolved raw supplier/part wording, retrieve governed Meko learnings first
            learning_query = ""
            learning_score_by_mid: dict[str, float] = {}
            if not (raw_request.supplier_id.strip() and raw_request.sku.strip()):
                raw_parts = " ".join(
                    p
                    for p in [
                        raw_request.raw_supplier_text,
                        raw_request.raw_part_text,
                        raw_request.raw_intake_text,
                        raw_request.supplier_name,
                        raw_request.part_description,
                        raw_request.intake_notes,
                    ]
                    if p and p.strip()
                )
                learning_query = f"INTAKE_LEARNING_MAPPING {raw_request.warehouse_code} {raw_parts}".strip()
                if learning_mode == "meko_semantic":
                    l_mem = client.memory_search(
                        datapack_id=dp_id,
                        conversation_id=conv_id,
                        agent_id=self.agent_id,
                        query=learning_query,
                        limit=15,
                    )
                    l_ctx = client.context_search(
                        datapack_id=dp_id,
                        conversation_id=conv_id,
                        agent_id=self.agent_id,
                        query=learning_query,
                        limit=12,
                    )
                    for hit in l_mem:
                        if hit.get("id") and isinstance(hit.get("score"), (int, float)):
                            learning_score_by_mid[str(hit["id"])] = round(float(hit["score"]), 4)
                    for k in (l_ctx.get("results") or {}).get("knowledge_base") or []:
                        k_mid = (k.get("metadata_filters") or {}).get("memory_id")
                        k_score = k.get("rerank_score")
                        if k_mid and isinstance(k_score, (int, float)):
                            learning_score_by_mid[str(k_mid)] = round(float(k_score), 4)

                loaded_mappings = _load_all_alias_mappings_from_meko(
                    client,
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    score_by_memory_id=learning_score_by_mid,
                )
                loaded_bulletins = _load_all_bulletins_from_meko(
                    client,
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                )
                request, learning_res = resolve_intake_learning(
                    raw_request,
                    loaded_mappings,
                    evaluated_at=eval_ts,
                    mode=learning_mode,
                    loaded_bulletins=loaded_bulletins,
                )
            else:
                request, learning_res = resolve_intake_learning(
                    raw_request,
                    [],
                    evaluated_at=eval_ts,
                    mode=learning_mode,
                )

            # 3. Live Meko retrieval for supplier exception revisions & base policy
            query = (
                f"SUPPLIER_EXCEPTION {request.supplier_id} {request.supplier_name} "
                f"{request.sku} {request.lot_code} {request.raw_intake_text} return restocking fee"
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

            # 4. Load and SHA-256-verify ALL supplier exception revision artifacts from Meko
            loaded_revisions = _load_all_revisions_from_meko(
                client,
                datapack_id=dp_id,
                conversation_id=conv_id,
                agent_id=self.agent_id,
                score_by_memory_id=score_by_mem_id,
            )

            # 5. Deterministic typed policy evaluation (if unresolved raw intake held on learning, fail closed!)
            if not learning_res.resolved:
                policy_res = evaluate_return_policy(
                    raw_request,
                    loaded_revisions,
                    evaluated_at=eval_ts,
                )
                # Preserve exact learning-resolution hold reason & summary
                policy_res.outcome = DecisionOutcome.HOLD_FOR_REVIEW.value
                policy_res.reason_code = learning_res.reason_code
                policy_res.summary = learning_res.summary
                policy_res.applied_exception_id = None
                policy_res.applied_revision = None
                policy_res.applied_artifact_sha256 = None
                policy_res.applied_memory_id = None
                policy_res.applied_approved_by = None
            else:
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
                "raw_request": raw_request.to_dict(),
                "request": request.to_dict(),
                "learning_resolution": learning_res.to_dict(),
                "outcome": policy_res.outcome,
                "restocking_fee_pct": policy_res.restocking_fee_pct,
                "return_window_days": policy_res.return_window_days,
                "reason_code": policy_res.reason_code,
                "summary": (
                    f"{learning_res.summary} {policy_res.summary}"
                    if learning_res.applied_mapping_id
                    else policy_res.summary
                ),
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
                    "learning_query": learning_query or None,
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
        alias_mappings = _load_all_alias_mappings_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
        )
        bulletins = _load_all_bulletins_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
        )
        now_iso = utc_now_iso()
        governing = effective_governing_revisions(revisions, evaluated_at=now_iso)
        latest_approved = latest_approved_revisions_by_exception(revisions, evaluated_at=now_iso)
        governing_maps = effective_governing_mappings(alias_mappings, evaluated_at=now_iso)
        governing_bulletins = effective_governing_bulletins(bulletins, evaluated_at=now_iso)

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

        map_dicts = []
        for lm in alias_mappings:
            mgov = governing_maps.get(lm.mapping.mapping_id)
            meff_until = _parse_iso(lm.mapping.effective_until)
            m_expired = meff_until is not None and now_dt > meff_until
            m_superseded = (
                lm.mapping.approval_status == ApprovalStatus.APPROVED.value
                and mgov is not None
                and lm.mapping.revision < mgov.mapping.revision
            )
            m_latest = (
                mgov is not None
                and mgov.mapping.approval_status == ApprovalStatus.APPROVED.value
                and mgov.mapping.revision == lm.mapping.revision
                and not m_expired
            )
            map_dicts.append(
                {
                    **lm.mapping.to_dict(),
                    "artifact_sha256": lm.artifact_sha256,
                    "memory_id": lm.memory_id,
                    "conversation_id": lm.conversation_id,
                    "promoted": lm.promoted,
                    "is_latest_approved": m_latest,
                    "is_expired": m_expired,
                    "is_superseded": m_superseded,
                }
            )

        bulletin_dicts = []
        for lb in bulletins:
            b = lb.bulletin
            bgov = governing_bulletins.get(b.bulletin_id.strip().upper())
            beff_from = _parse_iso(b.effective_from)
            beff_until = _parse_iso(b.effective_until)
            b_future = beff_from is not None and now_dt < beff_from
            b_expired = beff_until is not None and now_dt > beff_until
            b_superseded = bgov is not None and int(b.version) < int(bgov.bulletin.version)
            b_active = (
                bgov is not None
                and int(bgov.bulletin.version) == int(b.version)
                and not b_expired
                and not b_future
            )
            bulletin_dicts.append(
                {
                    **b.to_dict(),
                    "conversation_id": lb.conversation_id,
                    "indexing_completed": lb.indexing_completed,
                    "is_latest_governing": b_active,
                    "is_superseded": b_superseded,
                    "is_expired": b_expired,
                    "is_future": b_future,
                    "body_excerpt": lb.artifact_text[:280],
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
            "bulletins": bulletin_dicts,
            "revisions": rev_dicts,
            "alias_mappings": map_dicts,
            "decisions": decisions,
            "replays": replays,
            "latest_replay_by_decision": latest_replay_by_decision,
            "audit_reports": audit_reports,
            "stats": {
                "total_bulletins": len(bulletin_dicts),
                "total_revisions": len(rev_dicts),
                "total_alias_mappings": len(map_dicts),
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
        alias_mappings = _load_all_alias_mappings_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=conv_id,
            agent_id=self.agent_id,
        )
        rev_by_key = {(r.revision.exception_id, r.revision.revision): r for r in revisions}
        map_by_key = {(m.mapping.mapping_id, m.mapping.revision): m for m in alias_mappings}
        now_iso = utc_now_iso()
        governing = effective_governing_revisions(revisions, evaluated_at=now_iso)
        latest_approved = latest_approved_revisions_by_exception(revisions, evaluated_at=now_iso)
        referenced_map_keys: set[tuple[str, int]] = set()

        # Find all conversations belonging to this decision_id
        intake_convs = []
        decision_convs = []
        replay_convs = []
        reconcile_convs = []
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
            elif rt == "ops_reconciliation":
                reconcile_convs.append(c)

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
                lres = payload.get("learning_resolution") or {}
                if lres.get("applied_mapping_id") and lres.get("applied_mapping_revision"):
                    referenced_map_keys.add(
                        (str(lres["applied_mapping_id"]), int(lres["applied_mapping_revision"]))
                    )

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

        for mkey in sorted(referenced_map_keys):
            lm = map_by_key.get(mkey)
            if not lm:
                continue
            mconv = next((c for c in convs if str(c.get("id")) == lm.conversation_id), None)
            if mconv:
                traces.append(
                    _pull_trace(
                        mconv,
                        f"0b. Governed Intake Learning ({lm.mapping.mapping_id} v{lm.mapping.revision})",
                    )
                )
            verified_artifacts.append(
                {
                    "role": f"intake_learning_{lm.mapping.mapping_id}_v{lm.mapping.revision}",
                    "filename": f"{lm.mapping.mapping_id}-v{lm.mapping.revision}.json",
                    "content_hash": lm.artifact_sha256,
                    "sha256_verified": True,
                    "memory_id": lm.memory_id,
                    "promoted": lm.promoted,
                    "payload": lm.mapping.to_dict(),
                }
            )
            # Reconstruct & SHA-256-verify the original backing supplier bulletin (even after v2 supersedes v1 & restart!)
            ev_sha = lm.mapping.evidence_artifact_sha256
            ev_bid = lm.mapping.evidence_bulletin_id
            ev_ver = lm.mapping.evidence_bulletin_version
            if ev_sha and ev_bid and ev_ver is not None:
                bconv = next(
                    (
                        c
                        for c in convs
                        if (c.get("metadata") or {}).get("record_type") == "supplier_bulletin"
                        and str((c.get("metadata") or {}).get("artifact_sha256") or "").lower() == ev_sha.lower()
                    ),
                    None,
                )
                if bconv:
                    traces.append(
                        _pull_trace(
                            bconv,
                            f"0a. Supplier Bulletin Evidence ({ev_bid} v{ev_ver})",
                        )
                    )
                b_text, b_meta = client.artifact_get_text(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=ev_sha,
                )
                verified_artifacts.append(
                    {
                        "role": f"supplier_bulletin_{ev_bid}_v{ev_ver}",
                        "filename": b_meta.get("filename") or f"{ev_bid}-v{ev_ver}.md",
                        "content_hash": ev_sha,
                        "document_id": lm.mapping.evidence_document_id,
                        "sha256_verified": True,
                        "clause_in_artifact": clause_exists_in_artifact(lm.mapping.evidence_clause_excerpt, b_text),
                        "payload": {
                            "bulletin_id": ev_bid,
                            "version": ev_ver,
                            "document_id": lm.mapping.evidence_document_id,
                            "artifact_sha256": ev_sha,
                            "verified_clause_excerpt": lm.mapping.evidence_clause_excerpt,
                            "diagnostic_kb_score": lm.mapping.evidence_kb_score,
                            "original_bulletin_text": b_text,
                        },
                    }
                )

        reconcile_records: list[dict[str, Any]] = []
        for rec_c in sorted(reconcile_convs, key=lambda x: x.get("created_at", "")):
            traces.append(_pull_trace(rec_c, "4. Operator Reconciliation"))
            sha = (rec_c.get("metadata") or {}).get("artifact_sha256")
            if sha:
                payload, art_meta = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=conv_id,
                    agent_id=self.agent_id,
                    content_hash=sha,
                )
                reconcile_records.append({**payload, "reconciliation_artifact_sha256": sha})
                verified_artifacts.append(
                    {
                        "role": "ops_reconciliation",
                        "filename": art_meta.get("filename"),
                        "artifact_id": art_meta.get("artifact_id"),
                        "content_hash": sha,
                        "sha256_verified": True,
                        "payload": payload,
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
            "reconciliations": reconcile_records,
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

        # Load current live revisions & governed intake learnings from Meko (SHA-256 verified)
        live_revisions = _load_all_revisions_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=session_cid,
            agent_id=self.agent_id,
        )
        live_mappings = _load_all_alias_mappings_from_meko(
            client,
            datapack_id=dp_id,
            conversation_id=session_cid,
            agent_id=self.agent_id,
        )
        live_bulletins = _load_all_bulletins_from_meko(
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
                raw_request = ReturnRequest.from_dict(intake_payload)
            else:
                raw_request = ReturnRequest.from_dict(orig.get("raw_request") or orig["request"])

            if not (raw_request.supplier_id.strip() and raw_request.sku.strip()):
                l_query = (
                    f"INTAKE_LEARNING_MAPPING {raw_request.warehouse_code} "
                    f"{raw_request.raw_supplier_text} {raw_request.raw_part_text} {raw_request.raw_intake_text}"
                ).strip()
                l_ctx = client.context_search(
                    datapack_id=dp_id,
                    conversation_id=session_cid,
                    agent_id=self.agent_id,
                    query=l_query,
                    limit=12,
                )
                l_scores: dict[str, float] = {}
                for k in (l_ctx.get("results") or {}).get("knowledge_base") or []:
                    k_mid = (k.get("metadata_filters") or {}).get("memory_id")
                    k_sc = k.get("rerank_score")
                    if k_mid and isinstance(k_sc, (int, float)):
                        l_scores[str(k_mid)] = round(float(k_sc), 4)
                scored_maps = [
                    LoadedAliasMapping(
                        mapping=lm.mapping,
                        artifact_sha256=lm.artifact_sha256,
                        memory_id=lm.memory_id,
                        conversation_id=lm.conversation_id,
                        promoted=lm.promoted,
                        meko_search_score=l_scores.get(lm.memory_id or ""),
                    )
                    for lm in live_mappings
                ]
                request, replay_learning = resolve_intake_learning(
                    raw_request,
                    scored_maps,
                    evaluated_at=replay_ts,
                    mode="meko_semantic",
                    loaded_bulletins=live_bulletins,
                )
            else:
                request, replay_learning = resolve_intake_learning(
                    raw_request,
                    [],
                    evaluated_at=replay_ts,
                    mode="meko_semantic",
                )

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
            if not replay_learning.resolved:
                replay_eval = evaluate_return_policy(
                    raw_request,
                    scored_revs,
                    evaluated_at=replay_ts,
                )
                replay_eval.outcome = DecisionOutcome.HOLD_FOR_REVIEW.value
                replay_eval.reason_code = replay_learning.reason_code
                replay_eval.summary = replay_learning.summary
                replay_eval.applied_exception_id = None
                replay_eval.applied_revision = None
                replay_eval.applied_artifact_sha256 = None
                replay_eval.applied_memory_id = None
                replay_eval.applied_approved_by = None
            else:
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

    def replay_with_ysql_checkpoint(
        self,
        yb_index: Any,
        *,
        job_id: str | None = None,
        resume_job_id: str | None = None,
        target_exception_id: str | None = None,
        target_supplier_id: str | None = None,
        target_sku: str | None = None,
        reason: str = "YugabyteDB-driven selective replay with durable checkpoint",
        replayed_at: str | None = None,
        on_after_meko_before_sql_ack: Any = None,
    ) -> dict[str, Any]:
        """Selective or full replay driven by parameterized YSQL with frozen snapshot & idempotent crash/resume.

        Handles the vulnerable boundary after writing a Meko replay artifact/conversation and before
        acknowledging it in YSQL: on resume, checks Meko first for `(job_id, decision_id)` and
        acknowledges the existing verified Meko artifact into YSQL without duplicating Meko evidence.
        """
        active_job_id = resume_job_id or job_id or f"ybjob-{uuid.uuid4().hex[:10]}"
        client, dp_id, session_cid, convs = self._connect_and_list(active_job_id)

        all_revisions = _load_all_revisions_from_meko(
            client, datapack_id=dp_id, conversation_id=session_cid, agent_id=self.agent_id
        )
        all_mappings = _load_all_alias_mappings_from_meko(
            client, datapack_id=dp_id, conversation_id=session_cid, agent_id=self.agent_id
        )
        all_bulletins = _load_all_bulletins_from_meko(
            client, datapack_id=dp_id, conversation_id=session_cid, agent_id=self.agent_id
        )

        # Load earliest (original) decision record per decision_id from Meko
        original_by_id: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        existing_replays_for_job: dict[str, dict[str, Any]] = {}
        for c in sorted(convs, key=lambda x: x.get("created_at", "")):
            meta = c.get("metadata") or {}
            rtype = meta.get("record_type")
            did = str(meta.get("decision_id") or "")
            art_sha = meta.get("artifact_sha256")
            if rtype == "decision_record" and did and did not in original_by_id and art_sha:
                payload, _ = client.artifact_get_json(
                    datapack_id=dp_id, conversation_id=session_cid, agent_id=self.agent_id, content_hash=art_sha
                )
                original_by_id[did] = (c, {**payload, "decision_artifact_sha256": art_sha})
            elif rtype == "replay_comparison" and did and meta.get("batch_id") == active_job_id and art_sha:
                existing_replays_for_job[did] = {
                    "conversation_id": str(c.get("id")),
                    "artifact_sha256": str(art_sha),
                    "memory_id": meta.get("memory_id"),
                }

        yb_index.ensure_schema()

        if resume_job_id:
            job = yb_index.get_replay_job(resume_job_id)
            if not job:
                raise KeyError(f"Replay job '{resume_job_id}' not found in YugabyteDB.")
            if job["datapack_id"] != dp_id:
                raise ValueError(f"Replay job '{resume_job_id}' belongs to a different datapack.")
            replay_ts = str(job["frozen_replayed_at"])
            frozen_rule_shas = set(job.get("frozen_rule_shas") or [])
            frozen_mapping_shas = set(job.get("frozen_mapping_shas") or [])
            frozen_bulletin_shas = set(job.get("frozen_bulletin_shas") or [])
            scope_mode = str(job["scope_mode"])
            fallback_reason = None
            live_revisions = [r for r in all_revisions if r.artifact_sha256 in frozen_rule_shas]
            live_mappings = [m for m in all_mappings if m.artifact_sha256 in frozen_mapping_shas]
            live_bulletins = [b for b in all_bulletins if b.artifact_sha256 in frozen_bulletin_shas]
            if (
                {r.artifact_sha256 for r in live_revisions} != frozen_rule_shas
                or {m.artifact_sha256 for m in live_mappings} != frozen_mapping_shas
                or {b.artifact_sha256 for b in live_bulletins} != frozen_bulletin_shas
            ):
                raise ValueError(f"Frozen rule, learning, or bulletin evidence is missing for replay job '{resume_job_id}'.")
            reason = str(job.get("reason") or reason)
        else:
            replay_ts = replayed_at or utc_now_iso()
            sel = yb_index.select_replay_candidates(
                dp_id,
                exception_id=target_exception_id,
                supplier_id=target_supplier_id,
                sku=target_sku,
                expected_decision_count=len(original_by_id),
            )
            scope_mode = str(sel["scope_mode"])
            fallback_reason = sel.get("fallback_reason")
            cand_ids = (
                sorted(original_by_id.keys())
                if sel["candidate_ids"] is None
                else [d for d in sel["candidate_ids"] if d in original_by_id]
            )
            live_revisions = all_revisions
            live_mappings = all_mappings
            live_bulletins = all_bulletins
            job = yb_index.create_replay_job(
                job_id=active_job_id,
                datapack_id=dp_id,
                scope_mode=scope_mode,
                target_exception_id=target_exception_id,
                target_supplier_id=target_supplier_id,
                target_sku=target_sku,
                reason=reason,
                frozen_replayed_at=replay_ts,
                frozen_rule_shas=[r.artifact_sha256 for r in live_revisions],
                frozen_mapping_shas=[m.artifact_sha256 for m in live_mappings],
                frozen_bulletin_shas=[b.artifact_sha256 for b in live_bulletins],
                frozen_candidate_ids=cand_ids,
            )

        governing = effective_governing_revisions(live_revisions, evaluated_at=replay_ts)
        rev_by_key = {(r.revision.exception_id, r.revision.revision): r for r in live_revisions}

        results: list[dict[str, Any]] = []
        replayed_now = 0
        reused_existing_meko = 0
        already_completed = 0

        for item in job.get("items") or []:
            did = str(item["decision_id"])
            if item.get("status") == "COMPLETED":
                already_completed += 1
                if did in existing_replays_for_job:
                    ex = existing_replays_for_job[did]
                    existing_payload, _ = client.artifact_get_json(
                        datapack_id=dp_id,
                        conversation_id=session_cid,
                        agent_id=self.agent_id,
                        content_hash=ex["artifact_sha256"],
                    )
                    results.append(
                        {
                            **existing_payload,
                            "replay_artifact_sha256": ex["artifact_sha256"],
                            "replay_conversation_id": ex["conversation_id"],
                            "replay_memory_id": ex.get("memory_id"),
                        }
                    )
                else:
                    raise ValueError(f"Meko replay evidence for acknowledged decision '{did}' is missing.")
                continue
            if did not in original_by_id:
                raise ValueError(f"Frozen decision '{did}' is missing from datapack for replay job '{active_job_id}'.")

            # Vulnerable-boundary idempotency check: if Meko ALREADY holds this (job_id, decision_id)
            # replay artifact (from a crash right after Meko write and before SQL ack), verify & ack in SQL
            # without writing any duplicate Meko memory/artifact/conversation!
            if did in existing_replays_for_job:
                ex = existing_replays_for_job[did]
                existing_payload, _ = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=session_cid,
                    agent_id=self.agent_id,
                    content_hash=ex["artifact_sha256"],
                )
                rep_full = {
                    **existing_payload,
                    "replay_artifact_sha256": ex["artifact_sha256"],
                    "replay_conversation_id": ex["conversation_id"],
                    "replay_memory_id": ex.get("memory_id"),
                }
                yb_index.upsert_single_replay_outcome(dp_id, rep_full)
                reused_existing_meko += 1
                results.append(rep_full)
                continue

            orig_conv, orig = original_by_id[did]
            intake_sha = (orig.get("intake_evidence") or {}).get("intake_artifact_sha256")
            if intake_sha:
                intake_payload, _ = client.artifact_get_json(
                    datapack_id=dp_id,
                    conversation_id=session_cid,
                    agent_id=self.agent_id,
                    content_hash=intake_sha,
                )
                raw_request = ReturnRequest.from_dict(intake_payload)
            else:
                raw_request = ReturnRequest.from_dict(orig.get("raw_request") or orig["request"])

            if not (raw_request.supplier_id.strip() and raw_request.sku.strip()):
                l_query = (
                    f"INTAKE_LEARNING_MAPPING {raw_request.warehouse_code} "
                    f"{raw_request.raw_supplier_text} {raw_request.raw_part_text} {raw_request.raw_intake_text}"
                ).strip()
                l_ctx = client.context_search(
                    datapack_id=dp_id, conversation_id=session_cid, agent_id=self.agent_id, query=l_query, limit=12
                )
                l_scores: dict[str, float] = {}
                for k in (l_ctx.get("results") or {}).get("knowledge_base") or []:
                    k_mid = (k.get("metadata_filters") or {}).get("memory_id")
                    k_sc = k.get("rerank_score")
                    if k_mid and isinstance(k_sc, (int, float)):
                        l_scores[str(k_mid)] = round(float(k_sc), 4)
                scored_maps = [
                    LoadedAliasMapping(
                        mapping=lm.mapping,
                        artifact_sha256=lm.artifact_sha256,
                        memory_id=lm.memory_id,
                        conversation_id=lm.conversation_id,
                        promoted=lm.promoted,
                        meko_search_score=l_scores.get(lm.memory_id or ""),
                    )
                    for lm in live_mappings
                ]
                request, replay_learning = resolve_intake_learning(
                    raw_request,
                    scored_maps,
                    evaluated_at=replay_ts,
                    mode="meko_semantic",
                    loaded_bulletins=live_bulletins,
                )
            else:
                request, replay_learning = resolve_intake_learning(
                    raw_request, [], evaluated_at=replay_ts, mode="meko_semantic"
                )

            query = f"SUPPLIER_EXCEPTION {request.supplier_id} {request.supplier_name} {request.sku} {request.lot_code}".strip()
            ctx_hits = client.context_search(
                datapack_id=dp_id, conversation_id=session_cid, agent_id=self.agent_id, query=query, limit=10
            )
            score_by_mid: dict[str, float] = {}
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

            if not replay_learning.resolved:
                replay_eval = evaluate_return_policy(raw_request, scored_revs, evaluated_at=replay_ts)
                replay_eval.outcome = DecisionOutcome.HOLD_FOR_REVIEW.value
                replay_eval.reason_code = replay_learning.reason_code
                replay_eval.summary = replay_learning.summary
                replay_eval.applied_exception_id = None
                replay_eval.applied_revision = None
                replay_eval.applied_artifact_sha256 = None
                replay_eval.applied_memory_id = None
                replay_eval.applied_approved_by = None
            else:
                replay_eval = evaluate_return_policy(request, scored_revs, evaluated_at=replay_ts)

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
                session_id=f"replay-{did}-{active_job_id}",
                title=f"Replay {did}: {before_outcome} -> {after_outcome} ({delta_status})",
                metadata={
                    "record_type": "replay_comparison_in_progress",
                    "decision_id": did,
                    "batch_id": active_job_id,
                },
            )

            replay_record: dict[str, Any] = {
                "record_type": "replay_comparison",
                "replay_batch_id": active_job_id,
                "scope_mode": scope_mode,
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
                    "learning_resolution": replay_learning.to_dict(),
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
                filename=f"{did}-replay-{active_job_id}.json",
                payload=replay_record,
            )
            mem_text = (
                f"REPLAY_RESULT {did} batch={active_job_id} scope={scope_mode} | delta={delta_status} "
                f"| impacted={replay_record['impacted']} stale={stale_evidence} "
                f"| before={before_outcome} after={after_outcome} | replay_sha256={art['content_hash']}"
            )
            mem_id, _ = client.memory_add(
                datapack_id=dp_id,
                conversation_id=replay_conv_id,
                agent_id=self.agent_id,
                text=mem_text,
                metadata={
                    "record_type": "replay_comparison",
                    "decision_id": did,
                    "batch_id": active_job_id,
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
                    "batch_id": active_job_id,
                    "scope_mode": scope_mode,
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
                input_text=f"Checkpointed replay ({scope_mode}) for {did} job={active_job_id}.",
                output_text=f"Delta={delta_status}: {before_outcome} -> {after_outcome} (sha256={art['content_hash']}).",
                reasoning=replay_eval.summary,
                plan=["load frozen rule snapshot", "re-run typed policy", "artifact_put immutable replay", "acknowledge YSQL checkpoint"],
                metadata={"record_type": "replay_comparison", "decision_id": did, "batch_id": active_job_id, "artifact_sha256": art["content_hash"]},
                seed=f"replay-{did}-{active_job_id}",
            )

            rep_full = {
                **replay_record,
                "replay_artifact_sha256": art["content_hash"],
                "replay_memory_id": mem_id,
            }

            # Test hook right at the vulnerable boundary: Meko write succeeded, SQL ack has NOT happened yet!
            if on_after_meko_before_sql_ack is not None:
                on_after_meko_before_sql_ack(did)

            yb_index.upsert_single_replay_outcome(dp_id, rep_full)
            replayed_now += 1
            results.append(rep_full)

        final_job = yb_index.mark_replay_job_completed(active_job_id, datapack_id=dp_id)
        all_impacted_in_run = sorted({r["decision_id"] for r in results if r.get("impacted")})
        return {
            "job_id": active_job_id,
            "datapack_id": dp_id,
            "scope_mode": scope_mode,
            "fallback_reason": fallback_reason,
            "frozen_replayed_at": replay_ts,
            "candidate_ids": list(final_job.get("frozen_candidate_ids") or []),
            "candidate_count": len(final_job.get("frozen_candidate_ids") or []),
            "replayed_now_count": replayed_now,
            "reused_existing_meko_count": reused_existing_meko,
            "already_completed_count": already_completed,
            "job_status": final_job.get("status"),
            "impacted_decision_ids": all_impacted_in_run,
            "results": results,
        }

    def reconcile_decision_with_evidence(
        self,
        yb_index: Any,
        *,
        decision_id: str,
        note: str,
        operator: str = "ops-director-priya",
        replay_batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Reconcile the latest YSQL follow-up item and write an attributable Meko evidence event.

        Idempotent on retry: re-reconciling the same latest (replay_batch_id, decision_id)
        returns the existing reconciled state & Meko SHA-256 without duplicating Meko writes.
        """
        client, dp_id, session_cid, convs = self._connect_and_list(f"reconcile-{decision_id}")
        yb_index.ensure_schema()
        latest = yb_index.get_latest_replay_state(dp_id, decision_id)
        if not latest:
            raise KeyError(f"No replay outcome indexed in YugabyteDB for decision_id={decision_id}.")
        target_batch = str(latest["replay_batch_id"])
        if replay_batch_id and replay_batch_id != target_batch:
            raise ValueError(
                f"Stale replay_batch_id '{replay_batch_id}'; latest replay batch for {decision_id} is '{target_batch}'."
            )
        if not latest.get("impacted") and latest.get("reconciliation_state") == "RECONCILED_NO_ACTION":
            raise ValueError(f"Decision {decision_id} has no open follow-up action in latest batch {target_batch}.")

        # Idempotent retry check
        if latest.get("reconciliation_state") == "RECONCILED_BY_OPS" and latest.get("meko_reconciliation_sha256"):
            return {
                "idempotent_retry": True,
                "datapack_id": dp_id,
                "decision_id": decision_id,
                "replay_batch_id": target_batch,
                "reconciliation_state": "RECONCILED_BY_OPS",
                "reconciled_by": latest.get("reconciled_by"),
                "reconciliation_note": latest.get("reconciliation_note"),
                "meko_reconciliation_sha256": latest.get("meko_reconciliation_sha256"),
                "meko_reconciliation_conversation_id": latest.get("meko_reconciliation_conversation_id"),
            }

        # Check if Meko already holds a reconciliation event for this (target_batch, decision_id)
        existing_rec_conv = next(
            (
                c
                for c in convs
                if (c.get("metadata") or {}).get("record_type") == "ops_reconciliation"
                and (c.get("metadata") or {}).get("decision_id") == decision_id
                and (c.get("metadata") or {}).get("replay_batch_id") == target_batch
            ),
            None,
        )
        if existing_rec_conv and (existing_rec_conv.get("metadata") or {}).get("artifact_sha256"):
            rec_sha = str(existing_rec_conv["metadata"]["artifact_sha256"])
            rec_cid = str(existing_rec_conv["id"])
            updated = yb_index.mark_reconciled(
                datapack_id=dp_id,
                replay_batch_id=target_batch,
                decision_id=decision_id,
                note=note,
                reconciled_by=operator,
                meko_reconciliation_sha256=rec_sha,
                meko_reconciliation_conversation_id=rec_cid,
            )
            return {
                "idempotent_retry": True,
                "datapack_id": dp_id,
                **updated,
            }

        reconciled_at = utc_now_iso()
        rec_conv_id = client.create_conversation(
            datapack_id=dp_id,
            agent_id=self.agent_id,
            session_id=f"reconcile-{target_batch}-{decision_id}",
            title=f"Ops Reconciliation {decision_id} ({target_batch})",
            metadata={
                "record_type": "ops_reconciliation_in_progress",
                "decision_id": decision_id,
                "replay_batch_id": target_batch,
            },
        )
        rec_payload = {
            "record_type": "ops_reconciliation",
            "decision_id": decision_id,
            "replay_batch_id": target_batch,
            "reconciled_by": operator,
            "reconciled_at": reconciled_at,
            "reconciliation_note": note[:300],
            "before_outcome": latest.get("before_outcome"),
            "after_outcome": latest.get("after_outcome"),
            "meko_before_sha256": latest.get("meko_before_sha256"),
            "meko_replay_sha256": latest.get("meko_replay_sha256"),
        }
        art = client.artifact_put_json(
            datapack_id=dp_id,
            conversation_id=rec_conv_id,
            agent_id=self.agent_id,
            filename=f"{decision_id}-reconcile-{target_batch}.json",
            payload=rec_payload,
        )
        client.update_conversation_metadata(
            datapack_id=dp_id,
            conversation_id=rec_conv_id,
            agent_id=self.agent_id,
            metadata={
                "record_type": "ops_reconciliation",
                "decision_id": decision_id,
                "replay_batch_id": target_batch,
                "reconciled_by": operator,
                "reconciled_at": reconciled_at,
                "artifact_sha256": art["content_hash"],
                "artifact_id": art.get("artifact_id"),
            },
        )
        client.add_message(
            datapack_id=dp_id,
            conversation_id=rec_conv_id,
            agent_id=self.agent_id,
            input_text=f"Reconcile impacted decision {decision_id} for replay batch {target_batch} by {operator}.",
            output_text=(
                f"Marked RECONCILED_BY_OPS in YugabyteDB YSQL and archived immutable evidence "
                f"sha256={art['content_hash']} in Meko."
            ),
            reasoning=f"Operator note: {note[:300]}",
            plan=["verify latest YSQL follow-up state", "artifact_put reconciliation evidence", "update YSQL reconciliation_state"],
            metadata={
                "record_type": "ops_reconciliation",
                "decision_id": decision_id,
                "replay_batch_id": target_batch,
                "artifact_sha256": art["content_hash"],
            },
            seed=f"reconcile-{target_batch}-{decision_id}",
        )
        updated = yb_index.mark_reconciled(
            datapack_id=dp_id,
            replay_batch_id=target_batch,
            decision_id=decision_id,
            note=note,
            reconciled_by=operator,
            meko_reconciliation_sha256=art["content_hash"],
            meko_reconciliation_conversation_id=rec_conv_id,
        )
        return {
            "idempotent_retry": False,
            "datapack_id": dp_id,
            **updated,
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
                f"{rev.get('approved_by') or 'No approver'} | {'Yes' if rev.get('promoted') else 'No'} | "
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
            rep_out = rep["after"]["outcome"] if rep else "Not replayed"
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
