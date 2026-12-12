"""Compact live Operator UI for Exception Replay (pure Python stdlib, zero build step).

Reads and writes exclusively through live local Meko MCP agents (`AuditReplayAgent`,
`SupplierPolicyStewardAgent`, `ReturnsIntakeAgent`, `ReturnsEvaluatorAgent`).

Security hardening:
- Browser writes (`POST`) require `Content-Type: application/json` and same-origin
  loopback headers (`Host`, `Origin`/`Referer`, `Sec-Fetch-Site`).
- Strict input validation for IDs, dates, counts, and approval status.
- Decision selection uses `data-decision-id` attributes with a delegated DOM listener
  (zero inline JS event handlers interpolating stored IDs).
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .agents import (
    AuditReplayAgent,
    ReturnsEvaluatorAgent,
    ReturnsIntakeAgent,
    SupplierPolicyStewardAgent,
)
from .meko_client import (
    DEFAULT_DATAPACK_NAME,
    MekoConnectionError,
    MekoMCPClient,
    default_data_dir,
)
from .models import (
    ApprovalStatus,
    DecisionOutcome,
    IntakeAliasMapping,
    ReturnRequest,
    SupplierExceptionRevision,
    utc_now_iso,
)
from .yugabyte_index import YugabyteConfig, YugabyteIndexError, YugabyteOperationalIndex

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
LOT_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_APPROVAL_STATUSES = {s.value for s in ApprovalStatus}


def _parse_iso_strict(raw: str, field_name: str) -> datetime:
    s = (raw or "").strip()
    if not s:
        raise ValueError(f"{field_name} is required and must be an ISO-8601 UTC timestamp.")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid ISO-8601 timestamp (got '{s}').") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _validate_id(val: Any, field_name: str, *, allow_empty: bool = False) -> str:
    s = str(val or "").strip()
    if not s:
        if allow_empty:
            return ""
        raise ValueError(f"{field_name} is required.")
    if not ID_PATTERN.match(s):
        raise ValueError(
            f"{field_name} must be 2 to 64 characters matching [A-Za-z0-9._-] starting with a letter or number (got '{s}')."
        )
    return s


def validate_revision_payload(body: dict[str, Any]) -> SupplierExceptionRevision:
    exception_id = _validate_id(body.get("exception_id"), "exception_id")
    supplier_id = _validate_id(body.get("supplier_id"), "supplier_id")
    sku = _validate_id(body.get("sku"), "sku")
    bulletin_ref = _validate_id(body.get("bulletin_ref", "OPS-REV"), "bulletin_ref")
    supplier_name = str(body.get("supplier_name") or "").strip()
    if not supplier_name or len(supplier_name) > 120:
        raise ValueError("supplier_name is required (max 120 chars).")
    reason = str(body.get("reason") or "").strip()
    if not reason or len(reason) > 500:
        raise ValueError("reason is required (max 500 chars).")

    try:
        revision = int(body.get("revision"))
    except (TypeError, ValueError) as exc:
        raise ValueError("revision must be a positive integer.") from exc
    if revision < 1 or revision > 1000:
        raise ValueError("revision must be between 1 and 1000.")

    sup_raw = body.get("supersedes_revision")
    supersedes_revision: int | None = None
    if sup_raw is not None and str(sup_raw).strip() != "":
        try:
            supersedes_revision = int(sup_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("supersedes_revision must be an integer.") from exc
        if supersedes_revision < 1 or supersedes_revision >= revision:
            raise ValueError("supersedes_revision must be >= 1 and strictly less than revision.")

    approval_status = str(body.get("approval_status", ApprovalStatus.APPROVED.value)).strip()
    if approval_status not in ALLOWED_APPROVAL_STATUSES:
        raise ValueError(f"approval_status must be one of {sorted(ALLOWED_APPROVAL_STATUSES)}.")

    approved_by_raw = str(body.get("approved_by") or "").strip()
    approved_by: str | None = None
    if approval_status == ApprovalStatus.APPROVED.value:
        approved_by = _validate_id(approved_by_raw, "approved_by")
    elif approved_by_raw:
        approved_by = _validate_id(approved_by_raw, "approved_by")

    raw_lots = body.get("lot_scope", "")
    if isinstance(raw_lots, list):
        lots = [str(x).strip() for x in raw_lots if str(x).strip()]
    else:
        lots = [x.strip() for x in str(raw_lots).split(",") if x.strip()]
    for lt in lots:
        if not LOT_TOKEN_PATTERN.match(lt):
            raise ValueError(f"Invalid lot code in lot_scope: '{lt}'.")
    if approval_status == ApprovalStatus.APPROVED.value and not lots:
        raise ValueError("lot_scope must include at least one valid lot code for an approved revision.")

    eff_from_str = str(body.get("effective_from") or utc_now_iso()).strip()
    eff_until_str = str(body.get("effective_until") or "2027-03-31T23:59:59Z").strip()
    eff_from_dt = _parse_iso_strict(eff_from_str, "effective_from")
    eff_until_dt = _parse_iso_strict(eff_until_str, "effective_until")
    if eff_until_dt < eff_from_dt:
        raise ValueError("effective_until must be on or after effective_from.")

    return SupplierExceptionRevision(
        exception_id=exception_id,
        revision=revision,
        supplier_id=supplier_id,
        supplier_name=supplier_name,
        sku=sku,
        part_description=str(body.get("part_description") or "Replacement part").strip()[:160],
        lot_scope=lots,
        approval_status=approval_status,
        action=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
        restocking_fee_pct=0,
        return_window_days=90,
        bulletin_ref=bulletin_ref,
        reason=reason,
        approved_by=approved_by,
        approved_at=utc_now_iso() if approval_status == ApprovalStatus.APPROVED.value else None,
        effective_from=eff_from_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        effective_until=eff_until_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        supersedes_revision=supersedes_revision,
    )


def validate_return_payload(body: dict[str, Any]) -> ReturnRequest:
    decision_id = _validate_id(body.get("decision_id"), "decision_id")
    request_id = _validate_id(body.get("request_id") or f"RMA-{decision_id}", "request_id")
    raw_intake_text = str(body.get("raw_intake_text") or "").strip()[:500]
    raw_supplier_text = str(body.get("raw_supplier_text") or "").strip()[:160]
    raw_part_text = str(body.get("raw_part_text") or "").strip()[:160]
    has_raw = bool(raw_intake_text or raw_supplier_text or raw_part_text)
    supplier_id = _validate_id(body.get("supplier_id"), "supplier_id", allow_empty=has_raw)
    sku = _validate_id(body.get("sku"), "sku", allow_empty=has_raw)
    warehouse_code = _validate_id(body.get("warehouse_code") or "WH-MIDWEST-01", "warehouse_code")
    supplier_name = str(body.get("supplier_name") or supplier_id).strip()[:120]
    lot_code = str(body.get("lot_code") or "").strip()
    if len(lot_code) > 80 or any(ord(ch) < 32 for ch in lot_code):
        raise ValueError("lot_code contains invalid characters or exceeds 80 chars.")

    try:
        quantity = int(body.get("quantity", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("quantity must be a positive integer.") from exc
    if quantity < 1 or quantity > 100000:
        raise ValueError("quantity must be between 1 and 100000.")

    try:
        unit_cost = float(body.get("unit_cost_usd", 18.50))
    except (TypeError, ValueError) as exc:
        raise ValueError("unit_cost_usd must be a number.") from exc
    if not math.isfinite(unit_cost) or unit_cost < 0 or unit_cost > 1_000_000:
        raise ValueError("unit_cost_usd must be finite and between 0 and 1,000,000.")

    try:
        days = int(body.get("days_since_delivery", 10))
    except (TypeError, ValueError) as exc:
        raise ValueError("days_since_delivery must be an integer.") from exc
    if days < 0 or days > 3650:
        raise ValueError("days_since_delivery must be between 0 and 3650.")

    return ReturnRequest(
        decision_id=decision_id,
        request_id=request_id,
        warehouse_code=warehouse_code,
        supplier_id=supplier_id,
        supplier_name=supplier_name,
        sku=sku,
        part_description=str(body.get("part_description") or ("Replacement part" if sku else "")).strip()[:160],
        lot_code=lot_code,
        quantity=quantity,
        unit_cost_usd=unit_cost,
        days_since_delivery=days,
        intake_notes=str(body.get("intake_notes") or raw_intake_text).strip()[:500],
        requested_at=utc_now_iso(),
        scenario_tag=str(body.get("scenario_tag") or "live_operator_submission").strip()[:80],
        raw_intake_text=raw_intake_text,
        raw_supplier_text=raw_supplier_text,
        raw_part_text=raw_part_text,
    )


def validate_bulletin_payload(body: dict[str, Any]) -> dict[str, Any]:
    bulletin_id = _validate_id(body.get("bulletin_id"), "bulletin_id")
    supplier_id = _validate_id(body.get("supplier_id"), "supplier_id")
    sku = _validate_id(body.get("sku"), "sku")
    uploaded_by = _validate_id(body.get("uploaded_by") or "ops-director-priya", "uploaded_by")
    try:
        version = int(body.get("version", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("version must be a positive integer.") from exc
    if version < 1 or version > 1000:
        raise ValueError("version must be between 1 and 1000.")
    sup_raw = body.get("supersedes_version")
    supersedes_version = None
    if str(sup_raw or "").strip():
        try:
            supersedes_version = int(sup_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("supersedes_version must be an integer.") from exc
        if supersedes_version < 1 or supersedes_version >= version:
            raise ValueError("supersedes_version must be >= 1 and less than version.")
    title = str(body.get("title") or f"{bulletin_id} v{version}").strip()[:180]
    body_text = str(body.get("body_text") or "").strip()
    if len(body_text) < 20 or len(body_text) > 20000:
        raise ValueError("body_text must be between 20 and 20000 characters.")
    eff_from_dt = _parse_iso_strict(str(body.get("effective_from") or "2026-12-01T00:00:00Z"), "effective_from")
    eff_until_dt = _parse_iso_strict(str(body.get("effective_until") or "2027-03-31T23:59:59Z"), "effective_until")
    if eff_until_dt < eff_from_dt:
        raise ValueError("effective_until must be on or after effective_from.")
    return {
        "bulletin_id": bulletin_id,
        "version": version,
        "supersedes_version": supersedes_version,
        "supplier_id": supplier_id,
        "supplier_name": str(body.get("supplier_name") or supplier_id).strip()[:120],
        "sku": sku,
        "title": title,
        "body_text": body_text,
        "effective_from": eff_from_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "effective_until": eff_until_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "uploaded_by": uploaded_by,
        "notes": str(body.get("notes") or "").strip()[:300],
    }


def validate_learning_payload(body: dict[str, Any]) -> IntakeAliasMapping:
    mapping_id = _validate_id(body.get("mapping_id"), "mapping_id")
    canonical_supplier_id = _validate_id(body.get("canonical_supplier_id"), "canonical_supplier_id")
    canonical_sku = _validate_id(body.get("canonical_sku"), "canonical_sku")
    bid_raw = str(body.get("evidence_bulletin_id") or "").strip()
    evidence_bulletin_id = _validate_id(bid_raw, "evidence_bulletin_id") if bid_raw else None
    bver_raw = str(body.get("evidence_bulletin_version") or "").strip()
    evidence_bulletin_version: int | None = None
    if bver_raw:
        try:
            evidence_bulletin_version = int(bver_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("evidence_bulletin_version must be a positive integer.") from exc
        if evidence_bulletin_version < 1 or evidence_bulletin_version > 1000:
            raise ValueError("evidence_bulletin_version must be between 1 and 1000.")
    ref_raw = str(body.get("supplier_evidence_ref") or "").strip()
    if not ref_raw and evidence_bulletin_id and evidence_bulletin_version is not None:
        ref_raw = f"{evidence_bulletin_id}-v{evidence_bulletin_version}"
    supplier_evidence_ref = _validate_id(ref_raw, "supplier_evidence_ref", allow_empty=True)
    if not supplier_evidence_ref and not evidence_bulletin_id:
        raise ValueError("evidence_bulletin_id (and version) or supplier_evidence_ref is required.")
    source_phrase = str(body.get("source_phrase") or "").strip()
    if not source_phrase or len(source_phrase) > 240:
        raise ValueError("source_phrase is required (max 240 chars).")
    reason = str(body.get("reason") or "").strip()
    if not reason or len(reason) > 500:
        raise ValueError("reason is required (max 500 chars).")
    try:
        revision = int(body.get("revision", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("revision must be a positive integer.") from exc
    if revision < 1 or revision > 1000:
        raise ValueError("revision must be between 1 and 1000.")
    approval_status = str(body.get("approval_status", ApprovalStatus.APPROVED.value)).strip()
    if approval_status not in ALLOWED_APPROVAL_STATUSES:
        raise ValueError(f"approval_status must be one of {sorted(ALLOWED_APPROVAL_STATUSES)}.")
    approved_by_raw = str(body.get("approved_by") or "").strip()
    approved_by = _validate_id(approved_by_raw, "approved_by") if approval_status == ApprovalStatus.APPROVED.value else (_validate_id(approved_by_raw, "approved_by") if approved_by_raw else None)

    raw_wh = body.get("warehouse_scope", "*")
    wh_list = [str(x).strip() for x in (raw_wh if isinstance(raw_wh, list) else str(raw_wh).split(",")) if str(x).strip()]
    if not wh_list:
        raise ValueError("warehouse_scope requires '*' or at least one warehouse code.")
    for w in wh_list:
        if w != "*" and not ID_PATTERN.match(w):
            raise ValueError(f"Invalid warehouse code in warehouse_scope: '{w}'.")

    def _split_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        return [x.strip() for x in str(val or "").split(",") if x.strip()]

    eff_from_dt = _parse_iso_strict(str(body.get("effective_from") or utc_now_iso()), "effective_from")
    eff_until_dt = _parse_iso_strict(str(body.get("effective_until") or "2027-03-31T23:59:59Z"), "effective_until")
    if eff_until_dt < eff_from_dt:
        raise ValueError("effective_until must be on or after effective_from.")

    src_did_raw = str(body.get("source_decision_id") or "").strip()
    src_did = _validate_id(src_did_raw, "source_decision_id") if src_did_raw else None
    sup_raw = body.get("supersedes_revision")
    supersedes_revision = int(sup_raw) if str(sup_raw or "").strip() else None

    return IntakeAliasMapping(
        mapping_id=mapping_id,
        revision=revision,
        source_phrase=source_phrase,
        warehouse_scope=wh_list,
        canonical_supplier_id=canonical_supplier_id,
        canonical_supplier_name=str(body.get("canonical_supplier_name") or canonical_supplier_id).strip()[:120],
        canonical_sku=canonical_sku,
        canonical_part_description=str(body.get("canonical_part_description") or "Replacement part").strip()[:160],
        supplier_evidence_ref=supplier_evidence_ref or (f"{evidence_bulletin_id}-v{evidence_bulletin_version}" if evidence_bulletin_id and evidence_bulletin_version else ""),
        approval_status=approval_status,
        reason=reason,
        approved_by=approved_by,
        approved_at=utc_now_iso() if approval_status == ApprovalStatus.APPROVED.value else None,
        effective_from=eff_from_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        effective_until=eff_until_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        required_qualifiers=_split_list(body.get("required_qualifiers")),
        forbidden_qualifiers=_split_list(body.get("forbidden_qualifiers")),
        supplier_aliases=_split_list(body.get("supplier_aliases")),
        source_decision_id=src_did,
        supersedes_revision=supersedes_revision,
        evidence_bulletin_id=evidence_bulletin_id,
        evidence_bulletin_version=evidence_bulletin_version,
    )


from .ui_template import UI_HTML


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    datapack_name: str = DEFAULT_DATAPACK_NAME,
    data_dir: Path | None = None,
    yugabyte_config: YugabyteConfig | None = None,
) -> ThreadingHTTPServer:
    dd = data_dir or default_data_dir()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _write_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self._write_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str, status: int = 200) -> None:
            raw = html.encode("utf-8")
            self.send_response(status)
            self._write_security_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_write_origin_and_json(self) -> tuple[bool, int, str]:
            # 1. Require application/json content type
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return False, HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Write endpoints require Content-Type: application/json."

            # 2. Enforce loopback Host header
            bound_port = self.server.server_address[1]
            allowed_hosts = {f"127.0.0.1:{bound_port}", f"localhost:{bound_port}"}
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            if host_hdr not in allowed_hosts:
                return False, HTTPStatus.FORBIDDEN, f"Invalid Host header '{host_hdr}' (loopback same-origin required)."

            allowed_origins = {f"http://{h}" for h in allowed_hosts}
            # 3. Enforce Fetch Metadata if present
            sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_site and sec_site not in ("same-origin", "none"):
                return False, HTTPStatus.FORBIDDEN, f"Cross-site request blocked (Sec-Fetch-Site={sec_site})."

            # 4. Require same-origin Origin (or Referer when Origin absent)
            origin = (self.headers.get("Origin") or "").strip().lower()
            referer = (self.headers.get("Referer") or "").strip()
            if origin:
                if origin not in allowed_origins:
                    return False, HTTPStatus.FORBIDDEN, f"Cross-origin write rejected (Origin={origin})."
            elif referer:
                parsed_ref = urllib.parse.urlparse(referer)
                ref_origin = f"{parsed_ref.scheme.lower()}://{parsed_ref.netloc.lower()}"
                if ref_origin not in allowed_origins:
                    return False, HTTPStatus.FORBIDDEN, f"Cross-origin Referer rejected ({ref_origin})."
            else:
                return False, HTTPStatus.FORBIDDEN, "Missing Origin header: browser writes require same-origin JSON."

            return True, HTTPStatus.OK, ""

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length < 0 or length > 1_000_000:
                raise ValueError("Request body size out of allowed bounds.")
            if length == 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            parsed = json.loads(raw) if raw.strip() else {}
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object.")
            return parsed

        def do_OPTIONS(self) -> None:
            self._send_json({"error": "CORS preflight not permitted on local-only UI"}, status=HTTPStatus.METHOD_NOT_ALLOWED)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path in ("/", "/index.html"):
                    self._send_html(UI_HTML)
                    return
                if path == "/api/snapshot":
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    snap = auditor.load_workspace_snapshot()
                    yb_cfg = yugabyte_config or YugabyteConfig.from_env()
                    if yb_cfg:
                        try:
                            yb = YugabyteOperationalIndex(yb_cfg)
                            snap["yugabyte_index"] = yb.sync_from_meko_snapshot(snap)
                            snap["reconciliation_by_decision"] = yb.get_all_latest_replay_states(snap["datapack_id"])
                        except YugabyteIndexError:
                            snap["yugabyte_index"] = {"enabled": False}
                            snap["reconciliation_by_decision"] = {}
                    self._send_json(snap)
                    return
                if path.startswith("/api/decision/"):
                    did = urllib.parse.unquote(path.removeprefix("/api/decision/"))
                    _validate_id(did, "decision_id")
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(auditor.reconstruct_decision_audit(did))
                    return
                if path.startswith("/api/artifact-text/"):
                    sha = urllib.parse.unquote(path.removeprefix("/api/artifact-text/")).strip().lower()
                    if not SHA256_PATTERN.match(sha):
                        self._send_json({"error": "Invalid SHA-256 content hash."}, status=HTTPStatus.BAD_REQUEST)
                        return
                    client = MekoMCPClient("exception-replay-ui-artifact", data_dir=dd)
                    client.initialize()
                    dp_id = client.ensure_datapack(datapack_name, bootstrap_agent_id="audit-replay-agent")
                    cid = client.create_conversation(
                        datapack_id=dp_id,
                        agent_id="audit-replay-agent",
                        session_id=f"ui-art-{sha[:12]}",
                        title=f"UI Artifact Read {sha[:12]}",
                    )
                    text, meta = client.artifact_get_text(
                        datapack_id=dp_id,
                        conversation_id=cid,
                        agent_id="audit-replay-agent",
                        content_hash=sha,
                    )
                    self._send_json({"content_hash": sha, "filename": meta.get("filename"), "text": text})
                    return
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            except KeyError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            except MekoConnectionError as exc:
                self._send_json(
                    {"error": str(exc), "run_state": "DEPENDENCY_FAILED", "outcome": "HOLD_FOR_REVIEW"},
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self) -> None:
            ok, status, err = self._check_write_origin_and_json()
            if not ok:
                self._send_json({"error": err}, status=status)
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/replay":
                    dids = body.get("decision_ids")
                    if dids is not None:
                        if not isinstance(dids, list):
                            raise ValueError("decision_ids must be a list of decision IDs.")
                        dids = [_validate_id(x, "decision_id") for x in dids]
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    res = auditor.replay_decisions(
                        decision_ids=dids,
                        reason=str(body.get("reason") or "Operator UI live replay")[:300],
                    )
                    self._send_json(res)
                    return
                if path == "/api/report":
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(auditor.generate_audit_report())
                    return
                if path == "/api/revisions":
                    rev = validate_revision_payload(body)
                    steward = SupplierPolicyStewardAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(steward.record_exception_revision(rev), status=HTTPStatus.CREATED)
                    return
                if path == "/api/bulletins":
                    bdata = validate_bulletin_payload(body)
                    steward = SupplierPolicyStewardAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(steward.upload_supplier_bulletin(**bdata), status=HTTPStatus.CREATED)
                    return
                if path == "/api/learnings/preview-evidence":
                    mp = validate_learning_payload(body)
                    if not mp.evidence_bulletin_id or mp.evidence_bulletin_version is None:
                        raise ValueError("missing_verified_bulletin_evidence: evidence_bulletin_id and evidence_bulletin_version are required.")
                    steward = SupplierPolicyStewardAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(
                        steward.preview_bulletin_evidence(
                            bulletin_id=mp.evidence_bulletin_id,
                            version=int(mp.evidence_bulletin_version),
                            mapping=mp,
                            query=str(body.get("query") or "").strip() or None,
                        ),
                        status=HTTPStatus.OK,
                    )
                    return
                if path == "/api/learnings":
                    mp = validate_learning_payload(body)
                    steward = SupplierPolicyStewardAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(
                        steward.record_alias_mapping(
                            mp,
                            require_verified_bulletin=(mp.approval_status == ApprovalStatus.APPROVED.value),
                        ),
                        status=HTTPStatus.CREATED,
                    )
                    return
                if path == "/api/reconcile":
                    did = _validate_id(body.get("decision_id"), "decision_id")
                    op = _validate_id(body.get("operator") or "ops-director-priya", "operator")
                    note = str(body.get("note") or "").strip()
                    if not note or len(note) > 300:
                        raise ValueError("note is required (max 300 chars).")
                    rb_raw = str(body.get("replay_batch_id") or "").strip()
                    rb = _validate_id(rb_raw, "replay_batch_id") if rb_raw else None
                    yb_cfg = yugabyte_config or YugabyteConfig.from_env()
                    if not yb_cfg:
                        self._send_json(
                            {"error": "YugabyteDB YSQL is not configured; reconciliation requires YSQL index."},
                            status=HTTPStatus.SERVICE_UNAVAILABLE,
                        )
                        return
                    yb = YugabyteOperationalIndex(yb_cfg)
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    res = auditor.reconcile_decision_with_evidence(
                        yb, decision_id=did, note=note, operator=op, replay_batch_id=rb
                    )
                    self._send_json(res, status=HTTPStatus.OK)
                    return
                if path == "/api/returns":
                    req = validate_return_payload(body)
                    intake = ReturnsIntakeAgent(datapack_name=datapack_name, data_dir=dd).capture_intake(req)
                    decision = ReturnsEvaluatorAgent(datapack_name=datapack_name, data_dir=dd).evaluate_decision(
                        req.decision_id, run_label="live-ui"
                    )
                    self._send_json({"intake": intake, "decision": decision}, status=HTTPStatus.CREATED)
                    return
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            except MekoConnectionError as exc:
                self._send_json(
                    {"error": str(exc), "run_state": "DEPENDENCY_FAILED", "outcome": "HOLD_FOR_REVIEW"},
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    return ThreadingHTTPServer((host, port), Handler)
