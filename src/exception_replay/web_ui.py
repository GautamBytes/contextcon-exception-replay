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
            f"{field_name} must be 2–64 characters matching [A-Za-z0-9._-] starting with alphanumeric (got '{s}')."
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


UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Exception Replay — Returns Audit Console</title>
<style>
  :root {
    --bg: #0b0f17;
    --panel: #121826;
    --panel-2: #171f31;
    --border: #253048;
    --text: #e6ecf8;
    --muted: #93a1be;
    --accent: #6aa6ff;
    --accent-2: #8c7bff;
    --green: #2fd18c;
    --amber: #f6b73c;
    --red: #ff6b7a;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: var(--sans); background: var(--bg); color: var(--text);
    line-height: 1.45; font-size: 14px;
  }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; padding: 14px 22px; background: var(--panel); border-bottom: 1px solid var(--border);
    position: sticky; top: 0; z-index: 20;
  }
  .brand { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .brand h1 { margin: 0; font-size: 18px; letter-spacing: -0.01em; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
    border-radius: 999px; font-size: 12px; font-weight: 600;
    background: #1a2438; border: 1px solid var(--border); color: var(--muted);
  }
  .pill.live { color: var(--green); border-color: rgba(47,209,140,.35); background: rgba(47,209,140,.08); }
  .pill.err { color: var(--red); border-color: rgba(255,107,122,.4); background: rgba(255,107,122,.1); }
  .actions { display: flex; gap: 8px; flex-wrap: wrap; }
  button {
    font-family: var(--sans); font-size: 13px; font-weight: 600; cursor: pointer;
    padding: 7px 13px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel-2); color: var(--text); transition: .15s ease;
  }
  button:hover { border-color: var(--accent); background: #1c2740; }
  button.primary { background: linear-gradient(135deg, #3c7dff, #6d5dfc); border-color: transparent; color: #fff; }
  button.primary:hover { filter: brightness(1.08); }
  button:disabled { opacity: .5; cursor: wait; }
  main { max-width: 1440px; margin: 0 auto; padding: 18px 22px 48px; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 12px; margin-bottom: 18px;
  }
  .kpi {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 13px 15px;
  }
  .kpi .label { font-size: 11.5px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
  .kpi .val { font-size: 26px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }
  .kpi .sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .tabs { display: flex; gap: 8px; border-bottom: 1px solid var(--border); margin-bottom: 16px; }
  .tab {
    background: transparent; border: none; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 9px 14px; color: var(--muted); font-weight: 600;
  }
  .tab.active { color: var(--text); border-bottom-color: var(--accent); }
  .split { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(390px, 1fr); gap: 16px; align-items: start; }
  @media (max-width: 1080px) { .split { grid-template-columns: 1fr; } }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; overflow: hidden;
  }
  .card-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 12px 15px; border-bottom: 1px solid var(--border); background: rgba(255,255,255,.015);
  }
  .card-head h2 { margin: 0; font-size: 14.5px; }
  .card-body { padding: 14px 15px; }
  .filters { display: flex; gap: 6px; flex-wrap: wrap; padding: 10px 14px; border-bottom: 1px solid var(--border); }
  .chip { padding: 4px 10px; font-size: 12px; border-radius: 999px; background: var(--panel-2); }
  .chip.active { background: rgba(106,166,255,.2); border-color: var(--accent); color: #fff; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 9px 11px; text-align: left; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { font-size: 11.5px; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); background: rgba(255,255,255,.02); }
  tr.clickable { cursor: pointer; }
  tr.clickable:hover { background: rgba(106,166,255,.06); }
  tr.selected { background: rgba(106,166,255,.13); }
  .mono { font-family: var(--mono); font-size: 12px; }
  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 11.5px; font-weight: 600;
    white-space: nowrap;
  }
  .b-approve { background: rgba(47,209,140,.14); color: var(--green); border: 1px solid rgba(47,209,140,.35); }
  .b-standard { background: rgba(106,166,255,.14); color: var(--accent); border: 1px solid rgba(106,166,255,.35); }
  .b-hold { background: rgba(246,183,60,.15); color: var(--amber); border: 1px solid rgba(246,183,60,.4); }
  .b-impact { background: rgba(255,107,122,.16); color: var(--red); border: 1px solid rgba(255,107,122,.45); }
  .b-muted { background: rgba(147,161,190,.12); color: var(--muted); border: 1px solid var(--border); }
  .b-stale { background: rgba(140,123,255,.16); color: #cbbdff; border: 1px solid rgba(140,123,255,.45); }
  .diff-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 10px 0 14px; }
  .diff-box { background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; padding: 11px; }
  .diff-box h4 { margin: 0 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); }
  .trace-item {
    border-left: 3px solid var(--accent-2); background: var(--panel-2); border-radius: 0 8px 8px 0;
    padding: 9px 11px; margin-bottom: 9px;
  }
  .trace-meta { font-size: 11.5px; color: var(--muted); margin-bottom: 4px; }
  pre {
    background: #080c13; border: 1px solid var(--border); border-radius: 8px;
    padding: 10px; overflow-x: auto; font-family: var(--mono); font-size: 11.5px; color: #c7d4ee;
    max-height: 280px;
  }
  .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
  input, select, textarea {
    background: #0c1220; border: 1px solid var(--border); color: var(--text);
    border-radius: 7px; padding: 7px 9px; font-family: var(--sans); font-size: 13px;
  }
  .toast {
    position: fixed; bottom: 18px; right: 18px; padding: 11px 16px; border-radius: 10px;
    background: #1b2742; border: 1px solid var(--accent); color: #fff; font-size: 13px;
    box-shadow: 0 10px 30px rgba(0,0,0,.45); z-index: 50; display: none; max-width: 460px;
  }
  .hidden { display: none !important; }
  .muted { color: var(--muted); }
  details { margin-top: 6px; }
  summary { cursor: pointer; color: var(--accent); font-size: 12px; font-weight: 600; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>Exception Replay</h1>
    <span class="pill" id="meko-pill">Connecting to local Meko…</span>
    <span class="pill mono" id="dp-pill">datapack: —</span>
    <span class="pill hidden" id="yb-pill">YugabyteDB YSQL</span>
  </div>
  <div class="actions">
    <button id="btn-refresh">Refresh Live Meko</button>
    <button class="primary" id="btn-replay">Replay Decisions Against Current Policy</button>
    <button id="btn-report">Generate Audit Report</button>
  </div>
</header>

<main>
  <div class="kpis" id="kpi-strip"></div>

  <div class="tabs" id="tab-bar">
    <button class="tab active" data-tab="decisions">Audited Decisions &amp; Replay</button>
    <button class="tab" data-tab="revisions">Supplier Exception Revisions</button>
    <button class="tab" data-tab="new-return">Live Return Intake &amp; Evaluate</button>
    <button class="tab" data-tab="report">Audit Report</button>
  </div>

  <!-- TAB 1: DECISIONS & EVIDENCE -->
  <section id="tab-decisions">
    <div class="split">
      <div class="card">
        <div class="card-head">
          <h2>Audited Replacement-Part Return Decisions (Live from Meko)</h2>
          <span class="muted mono" id="decision-count">—</span>
        </div>
        <div class="filters" id="filter-bar">
          <button class="chip active" data-filter="ALL">All</button>
          <button class="chip" data-filter="IMPACTED">Changed After Policy Correction</button>
          <button class="chip" data-filter="STALE">Used Superseded Rule</button>
          <button class="chip" data-filter="APPROVE_EXCEPTION_RETURN">Exception Waiver Approved</button>
          <button class="chip" data-filter="STANDARD_POLICY_RETURN">Standard Policy Applied</button>
          <button class="chip" data-filter="HOLD_FOR_REVIEW">Held for Human Review</button>
        </div>
        <div style="overflow-x:auto">
          <table>
            <thead>
              <tr>
                <th>Decision</th>
                <th>Supplier / Part / Lot</th>
                <th>Original Decision</th>
                <th>Replay Under Current Policy</th>
                <th>Proof</th>
              </tr>
            </thead>
            <tbody id="decisions-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="card" id="inspector-card">
        <div class="card-head">
          <h2 id="inspector-title">Decision Evidence &amp; Meko Trace</h2>
          <span class="pill" id="inspector-verify">Select a decision</span>
        </div>
        <div class="card-body" id="inspector-body">
          <p class="muted">Select any return decision to inspect its plain-English outcome, before-and-after replay comparison, candidate rejection reasoning, and SHA-256-verified Meko traces.</p>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 2: REVISIONS -->
  <section id="tab-revisions" class="hidden">
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <h2>Immutable Supplier Exception Revisions in Meko</h2>
        <span class="muted">Older v1 rules stay immutable in Meko so past claims remain verifiable</span>
      </div>
      <div style="overflow-x:auto">
        <table>
          <thead>
            <tr>
              <th>Exception / Rev</th>
              <th>Rule State</th>
              <th>Supplier &amp; Part SKU</th>
              <th>Covered Lot Scope</th>
              <th>Approved By &amp; Bulletin</th>
              <th>Meko Artifact &amp; Memory ID</th>
            </tr>
          </thead>
          <tbody id="revisions-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>Record New Human-Approved Revision Correction (Live Meko Write)</h2>
        <span class="muted">Published by <code>supplier-policy-steward</code></span>
      </div>
      <div class="card-body">
        <form id="rev-form">
          <div class="form-grid">
            <label>Exception ID <input name="exception_id" value="EXC-NB-402" required /></label>
            <label>Revision # <input name="revision" type="number" value="3" min="1" required /></label>
            <label>Supersedes Rev # <input name="supersedes_revision" type="number" value="2" /></label>
            <label>Supplier ID <input name="supplier_id" value="SUP-NORTHBAY" required /></label>
            <label>Supplier Name <input name="supplier_name" value="NorthBay Precision Components" required /></label>
            <label>Exact SKU <input name="sku" value="BRG-4402-SEAL" required /></label>
            <label>Lot Scope (comma-separated) <input name="lot_scope" value="LOT-2026-Q4-A, LOT-2026-Q4-B" /></label>
            <label>Approval Status
              <select name="approval_status">
                <option value="approved">Approved (promote to shared memory)</option>
                <option value="draft_pending_ops">Draft — pending ops sign-off (holds returns)</option>
                <option value="revoked">Revoked (retires older approval, no fallback)</option>
              </select>
            </label>
            <label>Approved By <input name="approved_by" value="ops-director-priya" /></label>
            <label>Bulletin Ref <input name="bulletin_ref" value="NB-RMA-2026-114-REV3" required /></label>
            <label>Effective From (ISO UTC) <input name="effective_from" value="2026-12-11T00:00:00Z" required /></label>
            <label>Effective Until (ISO UTC) <input name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
          </div>
          <label style="margin-top:10px">Reason <input name="reason" value="Supplemental supplier lab update adjusting covered lot scope." required /></label>
          <div style="margin-top:12px">
            <button type="submit" class="primary">Write Revision to Meko</button>
          </div>
        </form>
      </div>
    </div>
    <div class="card" style="margin-top:16px">
      <div class="card-head">
        <h2>Governed Intake Alias Learnings (Meko Collective Memory)</h2>
        <span class="muted">Helps interpret messy warehouse notes only; typed policy still controls waivers</span>
      </div>
      <div style="overflow-x:auto">
        <table>
          <thead>
            <tr>
              <th>Mapping / Rev</th>
              <th>Governance State</th>
              <th>Source Phrase &amp; Warehouse Scope</th>
              <th>Canonical Target</th>
              <th>Supplier Evidence &amp; Approver</th>
              <th>Meko Artifact SHA-256</th>
            </tr>
          </thead>
          <tbody id="learnings-tbody"></tbody>
        </table>
      </div>
      <div class="card-body" style="border-top:1px solid var(--border)">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px">
          <h3 style="margin:0;font-size:13.5px">Meko KB Supplier Bulletins (Verified Source Evidence)</h3>
          <div class="actions" id="bulletin-preset-bar">
            <button type="button" data-bpreset="v1">Preset: Bulletin v1</button>
            <button type="button" data-bpreset="v2">Preset: Supersede v2</button>
          </div>
        </div>
        <div style="overflow-x:auto;margin-bottom:12px">
          <table>
            <thead>
              <tr>
                <th>Bulletin / Ver</th>
                <th>State</th>
                <th>Supplier &amp; SKU</th>
                <th>Meko KB Document ID</th>
                <th>Artifact SHA-256</th>
              </tr>
            </thead>
            <tbody id="bulletins-tbody"></tbody>
          </table>
        </div>
        <form id="bulletin-form" style="margin-bottom:16px;padding-bottom:14px;border-bottom:1px solid var(--border)">
          <div class="form-grid">
            <label>Bulletin ID <input name="bulletin_id" id="bul-id" value="SUP-XREF-NB-4402" required /></label>
            <label>Version # <input name="version" id="bul-ver" type="number" value="1" min="1" required /></label>
            <label>Supersedes Ver # <input name="supersedes_version" id="bul-sup-ver" type="number" value="" /></label>
            <label>Supplier ID <input name="supplier_id" id="bul-sup-id" value="SUP-NORTHBAY" required /></label>
            <label>Supplier Name <input name="supplier_name" id="bul-sup-name" value="NorthBay Precision Components" /></label>
            <label>SKU <input name="sku" id="bul-sku" value="BRG-4402-SEAL" required /></label>
            <label>Title <input name="title" id="bul-title" value="NorthBay 4402 Nitrile Lip Cross-Reference v1" required /></label>
            <label>Effective From (ISO UTC) <input name="effective_from" id="bul-from" value="2026-12-01T00:00:00Z" required /></label>
            <label>Effective Until (ISO UTC) <input name="effective_until" id="bul-until" value="2027-03-31T23:59:59Z" required /></label>
          </div>
          <label style="margin-top:8px">Original Supplier Bulletin Text (indexed in Meko KB + SHA-256 artifact)
            <textarea name="body_text" id="bul-body" rows="3" required># Supplier Bulletin SUP-XREF-NB-4402 v1

NorthBay Precision Components (SUP-NORTHBAY) confirms that warehouse shorthand "NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL (sealed radial ball bearing 4402 with nitrile rubber lip). Open-cage BRG-4402-OPEN is excluded.</textarea>
          </label>
          <div style="margin-top:10px">
            <button type="submit">Index &amp; Activate Bulletin in Meko KB</button>
          </div>
        </form>

        <h3 style="margin:0 0 10px;font-size:13.5px">Approve &amp; Promote Scoped Intake Learning (Requires Verified Meko KB Clause)</h3>
        <form id="learning-form">
          <div class="form-grid">
            <label>Mapping ID <input name="mapping_id" value="MAP-NB-4402-WH01" required /></label>
            <label>Revision # <input name="revision" type="number" value="1" min="1" required /></label>
            <label>Source Phrase <input name="source_phrase" value="NorthBay 4402 nitrile lip bearing" required /></label>
            <label>Warehouse Scope <input name="warehouse_scope" value="WH-MIDWEST-01, WH-EAST-02" required /></label>
            <label>Canonical Supplier ID <input name="canonical_supplier_id" value="SUP-NORTHBAY" required /></label>
            <label>Canonical Supplier Name <input name="canonical_supplier_name" value="NorthBay Precision Components" /></label>
            <label>Canonical SKU <input name="canonical_sku" value="BRG-4402-SEAL" required /></label>
            <label>Evidence Bulletin ID <input name="evidence_bulletin_id" id="learn-bul-id" value="SUP-XREF-NB-4402" required /></label>
            <label>Evidence Bulletin Version <input name="evidence_bulletin_version" id="learn-bul-ver" type="number" value="1" min="1" required /></label>
            <label>Required Qualifiers <input name="required_qualifiers" value="seal, sealed, nitrile, lip" /></label>
            <label>Forbidden Qualifiers <input name="forbidden_qualifiers" value="open, unsealed, open-cage, shielded" /></label>
            <label>Supplier Aliases <input name="supplier_aliases" value="northbay, north bay, nb" /></label>
            <label>Approval Status
              <select name="approval_status">
                <option value="approved">Approved (promote to Meko Collective Memory)</option>
                <option value="draft_pending_ops">Draft (unpromoted — holds)</option>
                <option value="revoked">Revoked (retires older mapping)</option>
              </select>
            </label>
            <label>Approved By <input name="approved_by" value="ops-director-priya" /></label>
            <label>Effective From (ISO UTC) <input name="effective_from" value="2026-12-01T00:00:00Z" required /></label>
            <label>Effective Until (ISO UTC) <input name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
          </div>
          <label style="margin-top:10px">Reason <input name="reason" value="Verified against Meko KB supplier bulletin cross-reference after recurring dock hold." required /></label>
          <div id="evidence-preview-box" class="diff-box hidden" style="margin-top:10px"></div>
          <div class="actions" style="margin-top:12px">
            <button type="button" id="btn-preview-evidence">Preview Supporting Clause in Meko KB</button>
            <button type="submit" class="primary">Approve &amp; Publish Learning to Meko</button>
          </div>
        </form>
      </div>
    </div>
  </section>
  <!-- TAB 3: LIVE RETURN INTAKE & EVALUATE -->
  <section id="tab-new-return" class="hidden">
    <div class="card">
      <div class="card-head">
        <h2>Submit Synthetic Replacement-Part Return (2 Independent Meko Agents)</h2>
        <div class="actions" id="preset-bar">
          <button type="button" data-preset="covered">Preset: Covered Lot A</button>
          <button type="button" data-preset="narrowed">Preset: Narrowed Lot B</button>
          <button type="button" data-preset="nearmatch">Preset: Near-Match SKU</button>
          <button type="button" data-preset="messy_hold">Preset: Messy Raw Note</button>
          <button type="button" data-preset="paraphrase">Preset: Held-Out Paraphrase</button>
          <button type="button" data-preset="missing">Preset: Missing Lot (Hold)</button>
        </div>
      </div>
      <div class="card-body">
        <p class="muted" style="margin-top:0">Runs <code>returns-intake-agent</code> to store the intake snapshot in Meko, then starts an independent <code>returns-evaluator-agent</code> session that retrieves live approved Meko learnings and revisions and evaluates with deterministic policy. Ordinary synthetic parts only; zero PII or ERP writes.</p>
        <form id="return-form">
          <div class="form-grid">
            <label>Decision ID <input name="decision_id" id="ret-did" value="DEC-RET-LIVE-01" required /></label>
            <label>Supplier ID (blank for raw note) <input name="supplier_id" id="ret-sup" value="SUP-NORTHBAY" /></label>
            <label>Supplier Name <input name="supplier_name" id="ret-sup-name" value="NorthBay Precision Components" /></label>
            <label>SKU (blank for raw note) <input name="sku" id="ret-sku" value="BRG-4402-SEAL" /></label>
            <label>Part Description <input name="part_description" id="ret-desc" value="Sealed radial ball bearing 4402 (nitrile lip)" /></label>
            <label>Lot Code (leave blank to test Hold) <input name="lot_code" id="ret-lot" value="LOT-2026-Q4-B" /></label>
            <label>Quantity <input name="quantity" type="number" value="10" min="1" required /></label>
            <label>Warehouse <input name="warehouse_code" id="ret-wh" value="WH-MIDWEST-01" /></label>
          </div>
          <label style="margin-top:10px">Raw Unstructured Warehouse / Supplier Note <input name="raw_intake_text" id="ret-raw" value="" placeholder="Optional raw text when Supplier ID / SKU are unknown" /></label>
          <label style="margin-top:10px">Intake Notes <input name="intake_notes" id="ret-notes" value="Live operator console submission testing current active Meko revision." /></label>
          <div style="margin-top:12px">
            <button type="submit" class="primary">Run Intake Agent → Independent Evaluator Agent</button>
          </div>
        </form>
      </div>
    </div>
  </section>

  <!-- TAB 4: AUDIT REPORT -->
  <section id="tab-report" class="hidden">
    <div class="card">
      <div class="card-head">
        <h2>Generated Audit Report (Stored as Immutable Meko Artifact)</h2>
        <div class="actions">
          <button class="primary" id="btn-regen-report">Regenerate &amp; Save to Meko</button>
        </div>
      </div>
      <div class="card-body">
        <div id="report-meta" class="muted mono" style="margin-bottom:10px"></div>
        <pre id="report-md" style="max-height:580px; white-space:pre-wrap">Click "Generate Audit Report" to synthesize and verify from live Meko traces.</pre>
      </div>
    </div>
  </section>
</main>

<div class="toast" id="toast"></div>

<script>
let SNAPSHOT = null;
let CURRENT_FILTER = 'ALL';
let SELECTED_DECISION = null;

const SCENARIO_LABELS = {
  covered_v1_and_v2: 'Covered in both v1 and v2',
  impacted_narrowed_out_v2: 'Affected when v2 narrowed lot scope',
  near_match_sku_rejected: 'Near-match part SKU (must not match)',
  unrelated_similar_supplier_rejected: 'Similar-sounding unrelated supplier',
  missing_lot_hold: 'Missing lot label on carton',
  ambiguous_lot_hold: 'Mixed / ambiguous lot carton',
  unapproved_draft_hold: 'Draft bulletin awaiting human approval',
  expired_exception_fallback: 'Expired supplier bulletin window',
  fresh_post_restart_uses_v2: 'Fresh return after Meko restart (uses v2)',
  live_operator_submission: 'Submitted from Operator Console',
};

const REJECTION_LABELS = {
  superseded_revision: 'Superseded by newer revision',
  superseded_by_revocation: 'Retired by revocation',
  revoked_revision: 'Revoked rule',
  not_yet_effective: 'Scheduled for future',
  lot_out_of_scope: 'Lot excluded by scope',
  sku_near_match_mismatch: 'Near-match SKU rejected',
  supplier_similar_unrelated: 'Unrelated similar supplier',
  supplier_mismatch: 'Different supplier',
  sku_mismatch: 'Different SKU',
  expired_revision: 'Bulletin expired',
  unapproved_draft_revision: 'Unapproved draft',
  unpromoted_approved_revision: 'Unpromoted (blocked)',
  contradictory_duplicate_revision: 'Contradictory duplicate',
  intake_evidence_incomplete: 'Incomplete carton lot evidence',
};

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

function showToast(msg, isErr=false) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.style.borderColor = isErr ? '#ff6b7a' : '#6aa6ff';
  t.style.display = 'block';
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => { t.style.display = 'none'; }, 4500);
}

function outcomeBadge(o) {
  if (o === 'APPROVE_EXCEPTION_RETURN') return `<span class="badge b-approve">Exception Waiver Approved · 0% Fee</span>`;
  if (o === 'STANDARD_POLICY_RETURN') return `<span class="badge b-standard">Standard Return Policy · 15% Fee</span>`;
  if (o === 'HOLD_FOR_REVIEW') return `<span class="badge b-hold">Held for Human Review</span>`;
  return `<span class="badge b-muted">${esc(o || '—')}</span>`;
}

function deltaBadge(d) {
  if (!d) return `<span class="badge b-muted">Not Replayed Yet</span>`;
  if (d === 'IMPACTED_OUTCOME_CHANGED') return `<span class="badge b-impact">Changed After Policy Correction</span>`;
  if (d === 'UNCHANGED_STILL_COVERED') return `<span class="badge b-approve">Still Covered Under Current Policy</span>`;
  if (d === 'UNCHANGED_HOLD') return `<span class="badge b-hold">Still Held for Review</span>`;
  return `<span class="badge b-muted">Remained Standard Policy</span>`;
}

function switchTab(name) {
  document.querySelectorAll('#tab-bar .tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  ['decisions', 'revisions', 'new-return', 'report'].forEach(t => {
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
  });
}

function setFilter(f) {
  CURRENT_FILTER = f;
  document.querySelectorAll('#filter-bar .chip').forEach(c => c.classList.toggle('active', c.dataset.filter === f));
  renderDecisions();
}

async function loadSnapshot() {
  const pill = document.getElementById('meko-pill');
  try {
    const res = await fetch('/api/snapshot');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to load Meko snapshot');
    SNAPSHOT = data;
    const st = data.meko_status || {};
    const store = st.storage || {};
    pill.className = 'pill live';
    pill.textContent = `● Meko ${data.meko_server?.version || ''} · PID ${st.pid || '?'} · ${(store.used_bytes || 0).toLocaleString()} B persisted`;
    document.getElementById('dp-pill').textContent = `datapack: ${data.datapack_name} (${(data.datapack_id || '').slice(0,8)})`;
    const ybPill = document.getElementById('yb-pill');
    if (data.yugabyte_index && data.yugabyte_index.enabled) {
      ybPill.className = 'pill live';
      ybPill.textContent = `● YugabyteDB YSQL :${data.yugabyte_index.port} · ${data.yugabyte_index.decisions_indexed} indexed · ${data.yugabyte_index.ops_followup_open} follow-up`;
    } else {
      ybPill.className = 'pill hidden';
    }
    renderKpis();
    renderDecisions();
    renderRevisions();
    renderBulletins();
    renderLearnings();
    if (SELECTED_DECISION) {
      inspectDecision(SELECTED_DECISION);
    } else if (data.decisions?.length) {
      const firstImpacted = data.decisions.find(d => data.latest_replay_by_decision?.[d.decision_id]?.impacted);
      inspectDecision((firstImpacted || data.decisions[0]).decision_id);
    }
    if (data.audit_reports?.length) {
      loadLatestReport(data.audit_reports[0].artifact_sha256);
    }
  } catch (e) {
    pill.className = 'pill err';
    pill.textContent = `✗ Meko Dependency Failed (Fail-Closed)`;
    showToast(e.message, true);
  }
}

function renderKpis() {
  const s = SNAPSHOT.stats;
  const cards = [
    ['Audited Returns', s.total_decisions, `${s.total_intakes} verified intake records in Meko`],
    ['Changed on Replay', s.impacted_decisions, 'Flagged for ops follow-up · historical claim preserved'],
    ['Used Superseded Rule', s.stale_evidence_decisions, 'Historical claims citing retired revisions'],
    ['Waiver Approved (0%)', s.approved_exception_decisions, 'Matched live approved supplier bulletin'],
    ['Standard Policy (15%)', s.standard_policy_decisions, 'Near-match, unrelated, expired, or excluded'],
    ['Held for Review', s.hold_for_review_decisions, 'Missing/mixed lot, draft rule, or fault'],
  ];
  document.getElementById('kpi-strip').innerHTML = cards.map(([l,v,sub]) => `
    <div class="kpi">
      <div class="label">${esc(l)}</div>
      <div class="val">${esc(v)}</div>
      <div class="sub">${esc(sub)}</div>
    </div>
  `).join('');
}

function renderDecisions() {
  const tbody = document.getElementById('decisions-tbody');
  const replays = SNAPSHOT.latest_replay_by_decision || {};
  const rows = (SNAPSHOT.decisions || []).filter(d => {
    const rep = replays[d.decision_id];
    if (CURRENT_FILTER === 'ALL') return true;
    if (CURRENT_FILTER === 'IMPACTED') return rep?.delta_status === 'IMPACTED_OUTCOME_CHANGED';
    if (CURRENT_FILTER === 'STALE') return !!d.stale_evidence;
    return d.outcome === CURRENT_FILTER;
  });
  document.getElementById('decision-count').textContent = `${rows.length} shown`;
  tbody.innerHTML = rows.map(d => {
    const req = d.request || {};
    const rep = replays[d.decision_id];
    const applied = d.applied_exception ? `${d.applied_exception.exception_id} v${d.applied_exception.revision}` : 'Base policy (no waiver)';
    const sel = SELECTED_DECISION === d.decision_id ? 'selected' : '';
    const humanScenario = SCENARIO_LABELS[req.scenario_tag] || req.scenario_tag || d.run_label || '';
    return `
      <tr class="clickable ${sel}" data-decision-id="${esc(d.decision_id)}">
        <td>
          <div class="mono" style="font-weight:700">${esc(d.decision_id)}</div>
          <div class="muted" style="font-size:11.5px">${esc(humanScenario)}</div>
        </td>
        <td>
          <div style="font-weight:600">${esc(req.supplier_name || req.supplier_id)}</div>
          <div class="mono muted" style="font-size:11.5px">${esc(req.supplier_id)} · ${esc(req.sku)} · Lot: ${esc(req.lot_code || 'MISSING')}</div>
        </td>
        <td>
          ${outcomeBadge(d.outcome)}
          <div class="muted" style="font-size:11.5px;margin-top:3px">Rule: <span class="mono">${esc(applied)}</span></div>
          ${d.stale_evidence ? '<div style="margin-top:3px"><span class="badge b-stale">Historical Rule Superseded</span></div>' : ''}
        </td>
        <td>
          ${rep ? `${outcomeBadge(rep.after.outcome)}<div style="margin-top:3px">${deltaBadge(rep.delta_status)}</div>` : deltaBadge(null)}
        </td>
        <td class="mono muted" style="font-size:11.5px">
          <div>sha:${esc((d.decision_artifact_sha256 || '').slice(0,10))}</div>
          <div>Verified</div>
        </td>
      </tr>
    `;
  }).join('');
}

function renderRevisions() {
  const tbody = document.getElementById('revisions-tbody');
  tbody.innerHTML = (SNAPSHOT.revisions || []).map(r => {
    let badge = `<span class="badge b-muted">${esc(r.approval_status)}</span>`;
    if (r.approval_status === 'revoked') badge = `<span class="badge b-impact">Revoked (Retires Older Rule)</span>`;
    else if (r.is_superseded) badge = `<span class="badge b-stale">Superseded · Preserved for Audit</span>`;
    else if (r.is_expired) badge = `<span class="badge b-muted">Expired Bulletin</span>`;
    else if (r.is_latest_approved) badge = `<span class="badge b-approve">Active Approved Rule</span>`;
    else if (r.approval_status === 'draft_pending_ops') badge = `<span class="badge b-hold">Unapproved Draft (Holds Returns)</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(r.exception_id)} v${esc(r.revision)}</strong><div class="muted" style="font-size:11px">${r.supersedes_revision ? 'supersedes v'+r.supersedes_revision : 'initial revision'}</div></td>
        <td>${badge}<div class="muted" style="font-size:11px;margin-top:3px">${r.promoted ? 'Promoted to shared Meko memory' : 'Not promoted'}</div></td>
        <td><div class="mono">${esc(r.supplier_id)} / ${esc(r.sku)}</div><div class="muted" style="font-size:11.5px">${esc(r.supplier_name)}</div></td>
        <td class="mono">${esc((r.lot_scope || []).join(', ') || '—')}</td>
        <td><div>${esc(r.approved_by || 'Pending sign-off')}</div><div class="muted mono" style="font-size:11.5px">${esc(r.bulletin_ref)} · until ${esc((r.effective_until||'').slice(0,10))}</div></td>
        <td class="mono muted" style="font-size:11px"><div>sha: ${esc((r.artifact_sha256||'').slice(0,18))}…</div><div>mem: ${esc((r.memory_id||'').slice(0,18))}…</div></td>
      </tr>
    `;
  }).join('');
}

function renderBulletins() {
  const tbody = document.getElementById('bulletins-tbody');
  if (!tbody) return;
  const rows = SNAPSHOT.bulletins || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">No supplier bulletins indexed in Meko KB yet. Upload v1 below before approving a learning.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(b => {
    let badge = `<span class="badge b-muted">Indexed</span>`;
    if (b.is_superseded) badge = `<span class="badge b-stale">Superseded</span>`;
    else if (b.is_expired) badge = `<span class="badge b-muted">Expired</span>`;
    else if (b.is_future) badge = `<span class="badge b-hold">Future Effective</span>`;
    else if (b.is_latest_governing) badge = `<span class="badge b-approve">Active Governing</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(b.bulletin_id)} v${esc(b.version)}</strong><div class="muted" style="font-size:11px">${esc(b.title)}</div></td>
        <td>${badge}</td>
        <td class="mono">${esc(b.supplier_id)} / ${esc(b.sku)}</td>
        <td class="mono muted" style="font-size:11px">${esc(b.document_id)}</td>
        <td class="mono muted" style="font-size:11px">sha: ${esc((b.artifact_sha256||'').slice(0,18))}…</td>
      </tr>
    `;
  }).join('');
}

function fillBulletinPreset(kind) {
  if (kind === 'v1') {
    document.getElementById('bul-id').value = 'SUP-XREF-NB-4402';
    document.getElementById('bul-ver').value = '1';
    document.getElementById('bul-sup-ver').value = '';
    document.getElementById('bul-sup-id').value = 'SUP-NORTHBAY';
    document.getElementById('bul-sup-name').value = 'NorthBay Precision Components';
    document.getElementById('bul-sku').value = 'BRG-4402-SEAL';
    document.getElementById('bul-title').value = 'NorthBay 4402 Nitrile Lip Cross-Reference v1';
    document.getElementById('bul-from').value = '2026-12-01T00:00:00Z';
    document.getElementById('bul-body').value = '# Supplier Bulletin SUP-XREF-NB-4402 v1\n\nNorthBay Precision Components (SUP-NORTHBAY) confirms that warehouse shorthand "NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL (sealed radial ball bearing 4402 with nitrile rubber lip). Open-cage BRG-4402-OPEN is excluded.';
  } else if (kind === 'v2') {
    document.getElementById('bul-id').value = 'SUP-XREF-NB-4402';
    document.getElementById('bul-ver').value = '2';
    document.getElementById('bul-sup-ver').value = '1';
    document.getElementById('bul-sup-id').value = 'SUP-NORTHBAY';
    document.getElementById('bul-sup-name').value = 'NorthBay Precision Components';
    document.getElementById('bul-sku').value = 'BRG-4402-SEAL';
    document.getElementById('bul-title').value = 'NorthBay 4402 Cross-Reference Revision v2 (Supersedes v1)';
    document.getElementById('bul-from').value = '2026-12-01T00:00:00Z';
    document.getElementById('bul-body').value = '# Supplier Bulletin SUP-XREF-NB-4402 v2\n\nNorthBay Precision Components (SUP-NORTHBAY) supersedes v1 for BRG-4402-SEAL: warehouse shorthand now requires explicit elastomer compound confirmation (NBR vs FKM) before mapping.';
  }
}

async function submitBulletin(ev) {
  ev.preventDefault();
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  try {
    const res = await fetch('/api/bulletins', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to index supplier bulletin');
    showToast(`Indexed & activated ${body.bulletin_id} v${body.version} in Meko KB (doc=${(data.document_id||'').slice(0,12)}…, sha=${(data.artifact_sha256||'').slice(0,12)}…).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  }
}

async function previewEvidence() {
  const form = document.getElementById('learning-form');
  const box = document.getElementById('evidence-preview-box');
  const fd = new FormData(form);
  const body = Object.fromEntries(fd.entries());
  box.classList.remove('hidden');
  box.style.borderColor = 'rgba(106,166,255,.45)';
  box.innerHTML = '<div class="muted">Querying Meko Knowledge Base &amp; verifying SHA-256 artifact…</div>';
  try {
    const res = await fetch('/api/learnings/preview-evidence', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Bulletin verification failed');
    box.style.borderColor = 'rgba(47,209,140,.5)';
    box.innerHTML = `
      <h4>✓ Verified Supporting Clause in Meko KB (${esc(data.bulletin_id)} v${esc(data.version)})</h4>
      <div style="font-size:12.5px;margin:4px 0">"${esc(data.clause_excerpt)}"</div>
      <div class="mono muted" style="font-size:11px">KB document_id=${esc(data.document_id)} · artifact_sha256=${esc((data.artifact_sha256||'').slice(0,20))}… · diagnostic KB score=${esc(data.diagnostic_kb_score)}</div>
    `;
  } catch (e) {
    box.style.borderColor = 'rgba(255,107,122,.55)';
    box.innerHTML = `<h4>✗ Evidence Verification Rejected</h4><div style="font-size:12.5px;color:#ff8f9b">${esc(e.message)}</div>`;
  }
}

function renderLearnings() {
  const tbody = document.getElementById('learnings-tbody');
  if (!tbody) return;
  const rows = SNAPSHOT.alias_mappings || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">No governed intake alias learnings published yet.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(m => {
    let badge = `<span class="badge b-muted">${esc(m.approval_status)}</span>`;
    if (m.approval_status === 'revoked') badge = `<span class="badge b-impact">Revoked</span>`;
    else if (m.is_superseded) badge = `<span class="badge b-stale">Superseded</span>`;
    else if (m.is_expired) badge = `<span class="badge b-muted">Expired</span>`;
    else if (m.is_latest_approved) badge = `<span class="badge b-approve">Active Promoted Learning</span>`;
    else if (m.approval_status === 'draft_pending_ops') badge = `<span class="badge b-hold">Draft (Unpromoted)</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(m.mapping_id)} v${esc(m.revision)}</strong></td>
        <td>${badge}<div class="muted" style="font-size:11px;margin-top:3px">${m.promoted ? 'In Meko Collective Memory' : 'Not promoted'}</div></td>
        <td><div>"${esc(m.source_phrase)}"</div><div class="muted mono" style="font-size:11px">Warehouses: ${esc((m.warehouse_scope||[]).join(', '))}</div></td>
        <td class="mono">${esc(m.canonical_supplier_id)} / ${esc(m.canonical_sku)}</td>
        <td><div class="mono">${esc(m.supplier_evidence_ref)}</div><div class="muted" style="font-size:11.5px">Approved by ${esc(m.approved_by || 'Pending')}</div></td>
        <td class="mono muted" style="font-size:11px">sha: ${esc((m.artifact_sha256||'').slice(0,18))}…</td>
      </tr>
    `;
  }).join('');
}

async function submitLearning(ev) {
  ev.preventDefault();
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  try {
    const res = await fetch('/api/learnings', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to publish learning');
    showToast(`Published learning ${body.mapping_id} v${body.revision} to Meko (promoted=${data.promoted}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  }
}

async function inspectDecision(did) {
  SELECTED_DECISION = did;
  renderDecisions();
  document.getElementById('inspector-title').textContent = `Audit Reconstruction: ${did}`;
  const vpill = document.getElementById('inspector-verify');
  vpill.className = 'pill';
  vpill.textContent = 'Verifying SHA-256 artifacts…';
  try {
    const res = await fetch('/api/decision/' + encodeURIComponent(did));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Audit lookup failed');
    vpill.className = data.all_sha256_verified ? 'pill live' : 'pill err';
    vpill.textContent = data.all_sha256_verified ? `✓ ${data.verified_artifacts.length} Meko SHA-256 Artifacts Verified` : '✗ Integrity Mismatch';

    const orig = data.historical_decisions[0] || {};
    const rep = data.replays.length ? data.replays[data.replays.length - 1] : null;
    const recState = (SNAPSHOT?.reconciliation_by_decision || {})[did] || null;
    const req = orig.request || {};
    const lres = orig.learning_resolution || null;

    let html = `
      <div style="margin-bottom:10px">
        <div style="font-weight:700">${esc(req.supplier_name || req.supplier_id || 'Unresolved Supplier')} · <span class="mono">${esc(req.sku || 'UNRESOLVED_SKU')}</span></div>
        <div class="muted">Supplier ID: <span class="mono">${esc(req.supplier_id || '(UNRESOLVED)')}</span> · Lot: <span class="mono">${esc(req.lot_code || '(MISSING)')}</span> · Qty ${esc(req.quantity)}</div>
        <div class="muted" style="font-size:12.5px;margin-top:2px">${esc(req.raw_intake_text || req.intake_notes)}</div>
      </div>
    `;

    if (lres && lres.mode && lres.mode !== 'already_canonical') {
      html += `
        <div class="diff-box" style="margin-bottom:12px;border-color:${lres.resolved ? 'rgba(47,209,140,.45)' : 'rgba(246,183,60,.45)'}">
          <h4>Governed Shared Learning Interpretation (${esc(lres.mode)})</h4>
          <div style="font-size:12.5px">${esc(lres.summary)}</div>
          <div class="mono muted" style="font-size:11.5px;margin-top:4px">Raw intake: "${esc(lres.raw_phrase)}"</div>
          ${lres.applied_mapping_id ? `<div class="mono" style="font-size:11.5px;margin-top:4px;color:var(--green)">Used ${esc(lres.applied_mapping_id)} v${esc(lres.applied_mapping_revision)} · Evidence: ${esc(lres.applied_supplier_evidence_ref)} · Meko score: ${esc(lres.applied_meko_score)} · Approved by: ${esc(lres.applied_approved_by)}</div>` : ''}
          ${lres.applied_evidence_bulletin_id ? `<div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border);font-size:12px"><div><strong>Verified Backing Bulletin:</strong> <span class="mono">${esc(lres.applied_evidence_bulletin_id)} v${esc(lres.applied_evidence_bulletin_version)}</span> · KB doc <span class="mono">${esc((lres.applied_evidence_document_id||'').slice(0,14))}…</span> · SHA <span class="mono">${esc((lres.applied_evidence_artifact_sha256||'').slice(0,16))}…</span> · diag KB score <span class="mono">${esc(lres.applied_evidence_kb_score)}</span></div><div class="muted" style="margin-top:3px">Supporting clause: "${esc(lres.applied_evidence_clause_excerpt)}"</div></div>` : ''}
        </div>
      `;
    }

    if (rep) {
      const diff = rep.lot_scope_diff;
      html += `
        <div class="diff-grid">
          <div class="diff-box">
            <h4>Before (Preserved Historical Claim)</h4>
            ${outcomeBadge(rep.before.outcome)}
            <div class="muted" style="margin-top:5px;font-size:12px">Fee: <strong>${esc(rep.before.restocking_fee_pct)}%</strong> · Rule: <span class="mono">${esc(rep.before.applied_exception ? rep.before.applied_exception.exception_id+' v'+rep.before.applied_exception.revision : 'Base policy')}</span></div>
            <div class="muted" style="font-size:12px;margin-top:4px">${esc(rep.before.summary)}</div>
            <div class="mono muted" style="font-size:11px;margin-top:4px">Preserved SHA: ${esc((rep.before.decision_artifact_sha256||'').slice(0,18))}…</div>
          </div>
          <div class="diff-box" style="${rep.impacted ? 'border-color:rgba(255,107,122,.5)' : ''}">
            <h4>After (Replay Against Current Policy)</h4>
            ${outcomeBadge(rep.after.outcome)} <div style="margin-top:4px">${deltaBadge(rep.delta_status)}</div>
            <div class="muted" style="margin-top:5px;font-size:12px">Fee: <strong>${esc(rep.after.restocking_fee_pct)}%</strong> (change: ${rep.restocking_fee_delta_pct >= 0 ? '+' : ''}${esc(rep.restocking_fee_delta_pct)}%)</div>
            <div class="muted" style="font-size:12px;margin-top:4px">${esc(rep.after.summary)}</div>
            ${diff ? `<div class="mono" style="font-size:11.5px;margin-top:5px;color:#ff9aa4">v${diff.from_revision}→v${diff.to_revision} removed lots: [${esc(diff.removed_lots.join(', '))}]</div>` : ''}
          </div>
        </div>
      `;
      if (recState && recState.reconciliation_state === 'RECONCILED_BY_OPS') {
        html += `
          <div class="diff-box" style="margin-bottom:12px;border-color:rgba(47,209,140,.45)" id="reconcile-status-box">
            <h4>Operator Reconciliation (YugabyteDB YSQL + Meko Evidence)</h4>
            <span class="badge b-approve">Reconciled by Ops</span>
            <div class="muted" style="font-size:12px;margin-top:5px">By <strong>${esc(recState.reconciled_by || 'ops')}</strong> · Note: ${esc(recState.reconciliation_note || '')}</div>
            <div class="mono muted" style="font-size:11px;margin-top:3px">Meko reconciliation SHA: ${esc((recState.meko_reconciliation_sha256 || '').slice(0,22))}… · Batch: ${esc(recState.replay_batch_id)}</div>
          </div>
        `;
      } else if (recState && recState.reconciliation_state === 'OPS_FOLLOWUP_REQUIRED') {
        html += `
          <div class="diff-box" style="margin-bottom:12px;border-color:rgba(246,183,60,.45)" id="reconcile-action-box">
            <h4>Open Follow-Up Reconciliation (YugabyteDB YSQL + Meko)</h4>
            <div class="form-grid" style="margin-top:6px">
              <label>Operator <input id="rec-operator" value="ops-director-priya" /></label>
              <label>Reconciliation Note <input id="rec-note" value="Verified fee delta against preserved v1 and live v2 evidence." /></label>
            </div>
            <div style="margin-top:8px">
              <button type="button" class="primary" id="btn-mark-reconciled" data-reconcile-did="${esc(did)}" data-reconcile-batch="${esc(recState.replay_batch_id)}">Mark Reconciled</button>
            </div>
          </div>
        `;
      }
    } else {
      html += `
        <div class="diff-box" style="margin-bottom:12px">
          <h4>Evaluated Decision</h4>
          ${outcomeBadge(orig.outcome)}
          <div class="muted" style="font-size:12.5px;margin-top:6px">${esc(orig.summary)}</div>
        </div>
      `;
    }

    const cands = (rep ? rep.after.candidates_evaluated : orig.candidates_evaluated) || [];
    html += `<h3 style="margin:12px 0 6px;font-size:13px">Candidate Rules Checked (Meko Retrieval + Deterministic Policy)</h3>`;
    html += `<div style="overflow-x:auto"><table><thead><tr><th>Rule Revision</th><th>Meko Score</th><th>Policy Decision</th><th>Why</th></tr></thead><tbody>`;
    html += cands.map(c => `
      <tr>
        <td class="mono">${esc(c.exception_id)} v${esc(c.revision)}<div class="muted" style="font-size:11px">${esc(c.supplier_id)} · ${esc(c.sku)}</div></td>
        <td class="mono">${c.meko_search_score != null ? esc(c.meko_search_score) : '—'}</td>
        <td>${c.matched ? '<span class="badge b-approve">Matched</span>' : `<span class="badge b-muted">${esc(REJECTION_LABELS[c.rejection_code] || c.rejection_code)}</span>`}</td>
        <td style="font-size:12px">${esc(c.rejection_detail)}</td>
      </tr>
    `).join('') + `</tbody></table></div>`;

    html += `<h3 style="margin:14px 0 6px;font-size:13px">Independent Meko Agent Traces (${data.multi_agent_traces.length} conversations)</h3>`;
    html += data.multi_agent_traces.map(t => {
      const msgs = (t.messages || []).map(m => `
        <div style="margin-top:5px;font-size:12px">
          <div><strong>Recorded output:</strong> ${esc(m.output)}</div>
          <div class="muted"><strong>Reasoning:</strong> ${esc(m.reasoning)}</div>
          <div class="mono muted" style="font-size:11px">message_id=${esc(m.message_id)}</div>
        </div>
      `).join('');
      return `
        <div class="trace-item">
          <div class="trace-meta mono"><strong>${esc(t.stage)}</strong> · agent=<code>${esc(t.owner_agent_id)}</code> · conv=${esc((t.conversation_id||'').slice(0,14))}…</div>
          ${msgs || '<div class="muted" style="font-size:12px">(metadata-only conversation)</div>'}
        </div>
      `;
    }).join('');

    html += `<h3 style="margin:14px 0 6px;font-size:13px">SHA-256-Verified Meko Artifacts</h3>`;
    html += data.verified_artifacts.map(a => `
      <details>
        <summary class="mono">✓ ${esc(a.role)} (${esc(a.filename || '')}) · sha256=${esc((a.content_hash||'').slice(0,20))}…</summary>
        <pre>${esc(JSON.stringify(a.payload, null, 2))}</pre>
      </details>
    `).join('');

    document.getElementById('inspector-body').innerHTML = html;
  } catch (e) {
    vpill.className = 'pill err';
    vpill.textContent = 'Error';
    document.getElementById('inspector-body').innerHTML = `<p style="color:#ff6b7a">${esc(e.message)}</p>`;
  }
}

async function triggerReplay() {
  const btn = document.getElementById('btn-replay');
  btn.disabled = true;
  try {
    const res = await fetch('/api/replay', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({reason: 'Operator console live replay against current Meko revisions'}) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Replay failed');
    showToast(`Replay complete: ${data.total_replayed} checked, ${data.impacted_count} changed (${data.impacted_decision_ids.join(', ') || 'none'}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function triggerReport() {
  const btn = document.getElementById('btn-report');
  btn.disabled = true;
  try {
    const res = await fetch('/api/report', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({}) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Report generation failed');
    document.getElementById('report-meta').textContent = `Report ${data.report_id} · Meko artifact sha256=${data.artifact_sha256} · ${data.summary}`;
    document.getElementById('report-md').textContent = data.markdown;
    switchTab('report');
    showToast(`Audit report ${data.report_id} saved to Meko (${data.artifact_sha256.slice(0,12)}…).`);
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function loadLatestReport(sha) {
  try {
    const res = await fetch('/api/artifact-text/' + encodeURIComponent(sha));
    const data = await res.json();
    if (res.ok && data.text) {
      document.getElementById('report-meta').textContent = `Latest Meko Audit Report · sha256=${sha}`;
      document.getElementById('report-md').textContent = data.text;
    }
  } catch (_) {}
}

async function submitRevision(ev) {
  ev.preventDefault();
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  try {
    const res = await fetch('/api/revisions', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to record revision');
    showToast(`Recorded ${body.exception_id} v${body.revision} in Meko (sha256=${data.artifact_sha256.slice(0,12)}…, promoted=${data.promoted}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  }
}

function fillPreset(kind) {
  const rand = Math.floor(10 + Math.random() * 89);
  const presets = {
    covered: ['DEC-RET-LIVE-A'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-A', '', 'Covered lot A under active EXC-NB-402'],
    narrowed: ['DEC-RET-LIVE-B'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-B', '', 'Lot B excluded by EXC-NB-402 v2 narrowing'],
    nearmatch: ['DEC-RET-LIVE-NM'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-OPEN', 'Open-cage radial ball bearing 4402', 'LOT-2026-Q4-A', '', 'Near-match SKU BRG-4402-OPEN vs SEAL'],
    messy_hold: ['DEC-RET-RAW-HOLD'+rand, '', '', '', '', 'LOT-2026-Q4-A', 'NorthBay 4402 nitrile lip bearing weeping on bench test', 'Raw warehouse slip without canonical IDs'],
    paraphrase: ['DEC-RET-RAW-PARA'+rand, '', '', '', '', 'LOT-2026-Q4-A', 'NB sealed radial ball bearing 4402 rubber-lip cure issue', 'Held-out paraphrase testing promoted Meko learning'],
    missing: ['DEC-RET-LIVE-HOLD'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', '', '', 'Lot barcode torn/missing on carton'],
  };
  const p = presets[kind];
  if (!p) return;
  document.getElementById('ret-did').value = p[0];
  document.getElementById('ret-sup').value = p[1];
  document.getElementById('ret-sup-name').value = p[2];
  document.getElementById('ret-sku').value = p[3];
  document.getElementById('ret-desc').value = p[4];
  document.getElementById('ret-lot').value = p[5];
  document.getElementById('ret-raw').value = p[6];
  document.getElementById('ret-notes').value = p[7];
}

async function submitReturn(ev) {
  ev.preventDefault();
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  try {
    const res = await fetch('/api/returns', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Return evaluation failed');
    const dec = data.decision;
    showToast(`${dec.decision_id}: ${dec.outcome} (${dec.reason_code})`);
    SELECTED_DECISION = dec.decision_id;
    switchTab('decisions');
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  }
}

async function submitReconcile(did, batchId) {
  const op = (document.getElementById('rec-operator')?.value || 'ops-director-priya').trim();
  const note = (document.getElementById('rec-note')?.value || 'Reconciled by ops.').trim();
  try {
    const res = await fetch('/api/reconcile', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({decision_id: did, replay_batch_id: batchId, operator: op, note})
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Reconciliation failed');
    showToast(`Reconciled ${did} (${data.idempotent_retry ? 'idempotent retry' : 'recorded in YSQL + Meko'}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  }
}

// Delegated event bindings (no inline JS interpolating stored IDs)
document.getElementById('inspector-body').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-reconcile-did]');
  if (btn && btn.dataset.reconcileDid) {
    submitReconcile(btn.dataset.reconcileDid, btn.dataset.reconcileBatch || '');
  }
});
document.getElementById('decisions-tbody').addEventListener('click', (ev) => {
  const row = ev.target.closest('tr[data-decision-id]');
  if (row && row.dataset.decisionId) {
    inspectDecision(row.dataset.decisionId);
  }
});
document.getElementById('tab-bar').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-tab]');
  if (btn && btn.dataset.tab) switchTab(btn.dataset.tab);
});
document.getElementById('filter-bar').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-filter]');
  if (btn && btn.dataset.filter) setFilter(btn.dataset.filter);
});
document.getElementById('preset-bar').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-preset]');
  if (btn && btn.dataset.preset) fillPreset(btn.dataset.preset);
});
document.getElementById('btn-refresh').addEventListener('click', () => loadSnapshot());
document.getElementById('btn-replay').addEventListener('click', () => triggerReplay());
document.getElementById('btn-report').addEventListener('click', () => triggerReport());
document.getElementById('btn-regen-report').addEventListener('click', () => triggerReport());
document.getElementById('bulletin-preset-bar').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-bpreset]');
  if (btn && btn.dataset.bpreset) fillBulletinPreset(btn.dataset.bpreset);
});
document.getElementById('bulletin-form').addEventListener('submit', submitBulletin);
document.getElementById('btn-preview-evidence').addEventListener('click', previewEvidence);
document.getElementById('rev-form').addEventListener('submit', submitRevision);
document.getElementById('learning-form').addEventListener('submit', submitLearning);
document.getElementById('return-form').addEventListener('submit', submitReturn);

loadSnapshot();
</script>
</body>
</html>
"""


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
