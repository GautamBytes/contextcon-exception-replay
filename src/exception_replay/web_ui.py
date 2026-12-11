"""Compact live Operator UI for Exception Replay (pure Python stdlib, zero build step).

Reads and writes exclusively through live local Meko MCP agents (`AuditReplayAgent`,
`SupplierPolicyStewardAgent`, `ReturnsIntakeAgent`, `ReturnsEvaluatorAgent`).
"""

from __future__ import annotations

import json
import urllib.parse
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
    ReturnRequest,
    SupplierExceptionRevision,
    utc_now_iso,
)

UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Exception Replay — Meko Audit Console</title>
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
  .brand { display: flex; align-items: center; gap: 12px; }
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
  .split { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(380px, 1fr); gap: 16px; align-items: start; }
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
  </div>
  <div class="actions">
    <button onclick="loadSnapshot()">Refresh Live Meko</button>
    <button class="primary" id="btn-replay" onclick="triggerReplay()">Replay Decisions Against Live v2</button>
    <button id="btn-report" onclick="triggerReport()">Generate Audit Report</button>
  </div>
</header>

<main>
  <div class="kpis" id="kpi-strip"></div>

  <div class="tabs">
    <button class="tab active" data-tab="decisions" onclick="switchTab('decisions')">Audited Decisions &amp; Replay</button>
    <button class="tab" data-tab="revisions" onclick="switchTab('revisions')">Supplier Exception Revisions</button>
    <button class="tab" data-tab="new-return" onclick="switchTab('new-return')">Live Return Intake &amp; Evaluate</button>
    <button class="tab" data-tab="report" onclick="switchTab('report')">Audit Report</button>
  </div>

  <!-- TAB 1: DECISIONS & EVIDENCE -->
  <section id="tab-decisions">
    <div class="split">
      <div class="card">
        <div class="card-head">
          <h2>Audited Synthetic Decisions (Live from Meko)</h2>
          <span class="muted mono" id="decision-count">—</span>
        </div>
        <div class="filters" id="filter-bar">
          <button class="chip active" data-filter="ALL" onclick="setFilter('ALL')">All</button>
          <button class="chip" data-filter="IMPACTED" onclick="setFilter('IMPACTED')">Impacted by Replay</button>
          <button class="chip" data-filter="STALE" onclick="setFilter('STALE')">Stale v1 Evidence</button>
          <button class="chip" data-filter="APPROVE_EXCEPTION_RETURN" onclick="setFilter('APPROVE_EXCEPTION_RETURN')">Approved Exception</button>
          <button class="chip" data-filter="STANDARD_POLICY_RETURN" onclick="setFilter('STANDARD_POLICY_RETURN')">Standard Policy</button>
          <button class="chip" data-filter="HOLD_FOR_REVIEW" onclick="setFilter('HOLD_FOR_REVIEW')">Hold for Review</button>
        </div>
        <div style="overflow-x:auto">
          <table>
            <thead>
              <tr>
                <th>Decision ID</th>
                <th>Supplier / SKU / Lot</th>
                <th>Historical Outcome</th>
                <th>Replay (Live v2)</th>
                <th>Evidence</th>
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
          <p class="muted">Click any decision row to reconstruct its live multi-agent Meko conversation traces, candidate near-match rejections, and SHA-256-verified immutable artifacts.</p>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 2: REVISIONS -->
  <section id="tab-revisions" class="hidden">
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <h2>Immutable Supplier Exception Revisions in Meko</h2>
        <span class="muted">Superseded v1 revisions stay immutable in Meko for audit reconstruction</span>
      </div>
      <div style="overflow-x:auto">
        <table>
          <thead>
            <tr>
              <th>Exception / Rev</th>
              <th>Governance State</th>
              <th>Supplier &amp; SKU</th>
              <th>Approved Lot Scope</th>
              <th>Approved By &amp; Bulletin</th>
              <th>Meko Artifact SHA-256 &amp; Memory ID</th>
            </tr>
          </thead>
          <tbody id="revisions-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>Record New Human-Approved Revision Correction (Live Meko Write)</h2>
        <span class="muted">Writes immutable artifact + promoted memory as <code>supplier-policy-steward</code></span>
      </div>
      <div class="card-body">
        <form id="rev-form" onsubmit="submitRevision(event)">
          <div class="form-grid">
            <label>Exception ID <input name="exception_id" value="EXC-NB-402" required /></label>
            <label>Revision # <input name="revision" type="number" value="3" min="1" required /></label>
            <label>Supersedes Rev # <input name="supersedes_revision" type="number" value="2" /></label>
            <label>Supplier ID <input name="supplier_id" value="SUP-NORTHBAY" required /></label>
            <label>Supplier Name <input name="supplier_name" value="NorthBay Precision Components" required /></label>
            <label>Exact SKU <input name="sku" value="BRG-4402-SEAL" required /></label>
            <label>Lot Scope (comma-separated) <input name="lot_scope" value="LOT-2026-Q4-A, LOT-2026-Q4-B" required /></label>
            <label>Approval Status
              <select name="approval_status">
                <option value="approved">approved (promotes to shared memory)</option>
                <option value="draft_pending_ops">draft_pending_ops (unpromoted, holds)</option>
                <option value="revoked">revoked</option>
              </select>
            </label>
            <label>Approved By <input name="approved_by" value="ops-director-priya" /></label>
            <label>Bulletin Ref <input name="bulletin_ref" value="NB-RMA-2026-114-REV3" required /></label>
            <label>Effective Until (ISO UTC) <input name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
          </div>
          <label style="margin-top:10px">Reason <input name="reason" value="Supplemental supplier lab update adjusting covered lot scope." required /></label>
          <div style="margin-top:12px">
            <button type="submit" class="primary">Write Revision to Meko</button>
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
        <div class="actions">
          <button onclick="fillPreset('covered')">Preset: Covered Lot A</button>
          <button onclick="fillPreset('narrowed')">Preset: Narrowed Lot B</button>
          <button onclick="fillPreset('nearmatch')">Preset: Near-Match SKU</button>
          <button onclick="fillPreset('supplier')">Preset: Unrelated Supplier</button>
          <button onclick="fillPreset('missing')">Preset: Missing Lot (Hold)</button>
        </div>
      </div>
      <div class="card-body">
        <p class="muted" style="margin-top:0">Runs <code>returns-intake-agent</code> (writes intake artifact + trace to Meko), then launches an independent <code>returns-evaluator-agent</code> session that retrieves live Meko revisions and evaluates with the deterministic typed policy engine. Synthetic ordinary parts only; no customer PII or ERP writes.</p>
        <form id="return-form" onsubmit="submitReturn(event)">
          <div class="form-grid">
            <label>Decision ID <input name="decision_id" id="ret-did" value="DEC-RET-LIVE-01" required /></label>
            <label>Supplier ID <input name="supplier_id" id="ret-sup" value="SUP-NORTHBAY" required /></label>
            <label>Supplier Name <input name="supplier_name" id="ret-sup-name" value="NorthBay Precision Components" required /></label>
            <label>SKU <input name="sku" id="ret-sku" value="BRG-4402-SEAL" required /></label>
            <label>Part Description <input name="part_description" id="ret-desc" value="Sealed radial ball bearing 4402 (nitrile lip)" /></label>
            <label>Lot Code (leave blank to test Hold) <input name="lot_code" id="ret-lot" value="LOT-2026-Q4-B" /></label>
            <label>Quantity <input name="quantity" type="number" value="10" min="1" required /></label>
            <label>Warehouse <input name="warehouse_code" value="WH-MIDWEST-01" /></label>
          </div>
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
          <button class="primary" onclick="triggerReport()">Regenerate &amp; Save to Meko</button>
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
  if (o === 'APPROVE_EXCEPTION_RETURN') return `<span class="badge b-approve">APPROVE EXCEPTION</span>`;
  if (o === 'STANDARD_POLICY_RETURN') return `<span class="badge b-standard">STANDARD POLICY</span>`;
  if (o === 'HOLD_FOR_REVIEW') return `<span class="badge b-hold">HOLD FOR REVIEW</span>`;
  return `<span class="badge b-muted">${esc(o || '—')}</span>`;
}

function deltaBadge(d) {
  if (!d) return `<span class="badge b-muted">NOT REPLAYED</span>`;
  if (d === 'IMPACTED_OUTCOME_CHANGED') return `<span class="badge b-impact">IMPACTED · CHANGED</span>`;
  if (d === 'UNCHANGED_STILL_COVERED') return `<span class="badge b-approve">STILL COVERED</span>`;
  if (d === 'UNCHANGED_HOLD') return `<span class="badge b-hold">STILL HELD</span>`;
  return `<span class="badge b-muted">OUT OF SCOPE</span>`;
}

function switchTab(name) {
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  ['decisions', 'revisions', 'new-return', 'report'].forEach(t => {
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
  });
}

function setFilter(f) {
  CURRENT_FILTER = f;
  document.querySelectorAll('.chip').forEach(c => c.classList.toggle('active', c.dataset.filter === f));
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
    renderKpis();
    renderDecisions();
    renderRevisions();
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
    ['Audited Decisions', s.total_decisions, `${s.total_intakes} intake artifacts in Meko`],
    ['Impacted by v2 Replay', s.impacted_decisions, 'Outcome changed · v1 preserved'],
    ['Stale v1 Evidence', s.stale_evidence_decisions, 'Historical claims citing superseded v1'],
    ['Approved Exceptions', s.approved_exception_decisions, '0% restocking fee under live rule'],
    ['Standard Policy Fallback', s.standard_policy_decisions, 'Near-match / unrelated / out-of-scope'],
    ['Held for Review', s.hold_for_review_decisions, 'Missing / ambiguous / draft / fault'],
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
    const applied = d.applied_exception ? `${d.applied_exception.exception_id} v${d.applied_exception.revision}` : 'None';
    const sel = SELECTED_DECISION === d.decision_id ? 'selected' : '';
    return `
      <tr class="clickable ${sel}" onclick="inspectDecision('${esc(d.decision_id)}')">
        <td>
          <div class="mono" style="font-weight:700">${esc(d.decision_id)}</div>
          <div class="muted" style="font-size:11.5px">${esc(req.scenario_tag || d.run_label || '')}</div>
        </td>
        <td>
          <div class="mono">${esc(req.supplier_id)} · ${esc(req.sku)}</div>
          <div class="muted" style="font-size:12px">Lot: <span class="mono">${esc(req.lot_code || '(MISSING)')}</span> · Qty ${esc(req.quantity)}</div>
        </td>
        <td>
          ${outcomeBadge(d.outcome)}
          <div class="muted mono" style="font-size:11.5px;margin-top:3px">Rule: ${esc(applied)} (${esc(d.restocking_fee_pct)}% fee)</div>
          ${d.stale_evidence ? '<div style="margin-top:3px"><span class="badge b-stale">STALE v1 SUPERSEDED</span></div>' : ''}
        </td>
        <td>
          ${rep ? `${outcomeBadge(rep.after.outcome)}<div style="margin-top:3px">${deltaBadge(rep.delta_status)}</div>` : deltaBadge(null)}
        </td>
        <td class="mono muted" style="font-size:11.5px">
          <div>sha:${esc((d.decision_artifact_sha256 || '').slice(0,10))}</div>
          <div>${esc(d.run_state)}</div>
        </td>
      </tr>
    `;
  }).join('');
}

function renderRevisions() {
  const tbody = document.getElementById('revisions-tbody');
  tbody.innerHTML = (SNAPSHOT.revisions || []).map(r => {
    let badge = `<span class="badge b-muted">${esc(r.approval_status)}</span>`;
    if (r.is_latest_approved) badge = `<span class="badge b-approve">ACTIVE APPROVED</span>`;
    else if (r.is_superseded) badge = `<span class="badge b-stale">SUPERSEDED (PRESERVED)</span>`;
    else if (r.approval_status === 'draft_pending_ops') badge = `<span class="badge b-hold">UNAPPROVED DRAFT</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(r.exception_id)} v${esc(r.revision)}</strong><div class="muted" style="font-size:11px">${r.supersedes_revision ? 'supersedes v'+r.supersedes_revision : 'initial rev'}</div></td>
        <td>${badge}<div class="muted" style="font-size:11px;margin-top:3px">${r.promoted ? 'Promoted to shared memory' : 'Not promoted'}</div></td>
        <td><div class="mono">${esc(r.supplier_id)} / ${esc(r.sku)}</div><div class="muted" style="font-size:11.5px">${esc(r.supplier_name)}</div></td>
        <td class="mono">${esc((r.lot_scope || []).join(', '))}</td>
        <td><div>${esc(r.approved_by || '—')}</div><div class="muted mono" style="font-size:11.5px">${esc(r.bulletin_ref)} · until ${esc((r.effective_until||'').slice(0,10))}</div></td>
        <td class="mono muted" style="font-size:11px"><div>sha: ${esc((r.artifact_sha256||'').slice(0,18))}…</div><div>mem: ${esc((r.memory_id||'').slice(0,18))}…</div></td>
      </tr>
    `;
  }).join('');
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
    const req = orig.request || {};

    let html = `
      <div style="margin-bottom:10px">
        <div class="mono" style="font-weight:700">${esc(req.supplier_id)} (${esc(req.supplier_name)}) · ${esc(req.sku)}</div>
        <div class="muted">Lot: <span class="mono">${esc(req.lot_code || '(MISSING)')}</span> · Qty ${esc(req.quantity)} · ${esc(req.intake_notes)}</div>
      </div>
    `;

    if (rep) {
      const diff = rep.lot_scope_diff;
      html += `
        <div class="diff-grid">
          <div class="diff-box">
            <h4>Before (Historical Preserved Claim)</h4>
            ${outcomeBadge(rep.before.outcome)}
            <div class="mono muted" style="margin-top:5px">Fee: ${esc(rep.before.restocking_fee_pct)}% · Rule: ${esc(rep.before.applied_exception ? rep.before.applied_exception.exception_id+' v'+rep.before.applied_exception.revision : 'None')}</div>
            <div class="muted" style="font-size:12px;margin-top:4px">${esc(rep.before.summary)}</div>
            <div class="mono muted" style="font-size:11px;margin-top:4px">Preserved SHA: ${esc((rep.before.decision_artifact_sha256||'').slice(0,18))}…</div>
          </div>
          <div class="diff-box" style="${rep.impacted ? 'border-color:rgba(255,107,122,.5)' : ''}">
            <h4>After (Replay Against Live Meko v2)</h4>
            ${outcomeBadge(rep.after.outcome)} ${deltaBadge(rep.delta_status)}
            <div class="mono muted" style="margin-top:5px">Fee: ${esc(rep.after.restocking_fee_pct)}% (Δ ${rep.restocking_fee_delta_pct >= 0 ? '+' : ''}${esc(rep.restocking_fee_delta_pct)}%)</div>
            <div class="muted" style="font-size:12px;margin-top:4px">${esc(rep.after.summary)}</div>
            ${diff ? `<div class="mono" style="font-size:11.5px;margin-top:5px;color:#ff9aa4">v${diff.from_revision}→v${diff.to_revision} removed lots: [${esc(diff.removed_lots.join(', '))}]</div>` : ''}
          </div>
        </div>
      `;
    } else {
      html += `
        <div class="diff-box" style="margin-bottom:12px">
          <h4>Evaluated Outcome (${esc(orig.run_label || 'live')})</h4>
          ${outcomeBadge(orig.outcome)}
          <div class="muted" style="font-size:12.5px;margin-top:6px">${esc(orig.summary)}</div>
        </div>
      `;
    }

    // Candidates evaluated (shows Meko semantic scores + exact typed rejection reasons!)
    const cands = (rep ? rep.after.candidates_evaluated : orig.candidates_evaluated) || [];
    html += `<h3 style="margin:12px 0 6px;font-size:13px">Candidate Revisions Evaluated (Meko Search + Typed Policy)</h3>`;
    html += `<div style="overflow-x:auto"><table><thead><tr><th>Revision</th><th>Meko Score</th><th>Result</th><th>Policy Reason / Near-Match Note</th></tr></thead><tbody>`;
    html += cands.map(c => `
      <tr>
        <td class="mono">${esc(c.exception_id)} v${esc(c.revision)}<div class="muted" style="font-size:11px">${esc(c.supplier_id)} · ${esc(c.sku)}</div></td>
        <td class="mono">${c.meko_search_score != null ? esc(c.meko_search_score) : '—'}</td>
        <td>${c.matched ? '<span class="badge b-approve">MATCH</span>' : `<span class="badge b-muted">${esc(c.rejection_code)}</span>`}</td>
        <td style="font-size:12px">${esc(c.rejection_detail)}</td>
      </tr>
    `).join('') + `</tbody></table></div>`;

    // Multi-agent Meko conversation traces
    html += `<h3 style="margin:14px 0 6px;font-size:13px">Multi-Agent Meko Traces (${data.multi_agent_traces.length} conversations)</h3>`;
    html += data.multi_agent_traces.map(t => {
      const msgs = (t.messages || []).map(m => `
        <div style="margin-top:5px;font-size:12px">
          <div><strong>Output:</strong> ${esc(m.output)}</div>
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

    // Verified SHA-256 artifacts
    html += `<h3 style="margin:14px 0 6px;font-size:13px">Verified Immutable Meko Artifacts</h3>`;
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
    const res = await fetch('/api/replay', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({reason: 'Operator UI live replay against current Meko revisions'}) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Replay failed');
    showToast(`Replay complete: ${data.total_replayed} replayed, ${data.impacted_count} impacted (${data.impacted_decision_ids.join(', ') || 'none'}).`);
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
    const res = await fetch('/api/report', { method: 'POST' });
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
    covered: ['DEC-RET-LIVE-A'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-A', 'Covered lot A under active EXC-NB-402 v2'],
    narrowed: ['DEC-RET-LIVE-B'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-B', 'Lot B removed by EXC-NB-402 v2 narrowing'],
    nearmatch: ['DEC-RET-LIVE-NM'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-OPEN', 'Open-cage radial ball bearing 4402', 'LOT-2026-Q4-A', 'Near-match SKU BRG-4402-OPEN vs SEAL'],
    supplier: ['DEC-RET-LIVE-SUP'+rand, 'SUP-NORTHBAY-IND', 'NorthBay Industrial Fasteners', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-A', 'Similar unrelated supplier SUP-NORTHBAY-IND'],
    missing: ['DEC-RET-LIVE-HOLD'+rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', '', 'Lot barcode torn/missing on carton'],
  };
  const p = presets[kind];
  document.getElementById('ret-did').value = p[0];
  document.getElementById('ret-sup').value = p[1];
  document.getElementById('ret-sup-name').value = p[2];
  document.getElementById('ret-sku').value = p[3];
  document.getElementById('ret-desc').value = p[4];
  document.getElementById('ret-lot').value = p[5];
  document.getElementById('ret-notes').value = p[6];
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
) -> ThreadingHTTPServer:
    dd = data_dir or default_data_dir()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str, status: int = 200) -> None:
            raw = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path in ("/", "/index.html"):
                    self._send_html(UI_HTML)
                    return
                if path == "/api/snapshot":
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(auditor.load_workspace_snapshot())
                    return
                if path.startswith("/api/decision/"):
                    did = urllib.parse.unquote(path.removeprefix("/api/decision/"))
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(auditor.reconstruct_decision_audit(did))
                    return
                if path.startswith("/api/artifact-text/"):
                    sha = urllib.parse.unquote(path.removeprefix("/api/artifact-text/"))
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
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/replay":
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    res = auditor.replay_decisions(
                        decision_ids=body.get("decision_ids"),
                        reason=body.get("reason") or "Operator UI live replay",
                    )
                    self._send_json(res)
                    return
                if path == "/api/report":
                    auditor = AuditReplayAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(auditor.generate_audit_report())
                    return
                if path == "/api/revisions":
                    lots = [x.strip() for x in str(body.get("lot_scope", "")).split(",") if x.strip()]
                    sup_rev = body.get("supersedes_revision")
                    rev = SupplierExceptionRevision(
                        exception_id=str(body["exception_id"]).strip(),
                        revision=int(body["revision"]),
                        supplier_id=str(body["supplier_id"]).strip(),
                        supplier_name=str(body.get("supplier_name", "")).strip(),
                        sku=str(body["sku"]).strip(),
                        part_description=str(body.get("part_description", "Replacement part")).strip(),
                        lot_scope=lots,
                        approval_status=str(body.get("approval_status", ApprovalStatus.APPROVED.value)),
                        action=DecisionOutcome.APPROVE_EXCEPTION_RETURN.value,
                        restocking_fee_pct=0,
                        return_window_days=90,
                        bulletin_ref=str(body.get("bulletin_ref", "OPS-REV")).strip(),
                        reason=str(body.get("reason", "")).strip(),
                        approved_by=str(body.get("approved_by") or "").strip() or None,
                        approved_at=utc_now_iso()
                        if body.get("approval_status") == ApprovalStatus.APPROVED.value
                        else None,
                        effective_from=utc_now_iso(),
                        effective_until=str(body.get("effective_until", "2027-03-31T23:59:59Z")).strip(),
                        supersedes_revision=int(sup_rev) if str(sup_rev or "").strip() else None,
                    )
                    steward = SupplierPolicyStewardAgent(datapack_name=datapack_name, data_dir=dd)
                    self._send_json(steward.record_exception_revision(rev), status=HTTPStatus.CREATED)
                    return
                if path == "/api/returns":
                    did = str(body["decision_id"]).strip()
                    req = ReturnRequest(
                        decision_id=did,
                        request_id=str(body.get("request_id") or f"RMA-{did}"),
                        warehouse_code=str(body.get("warehouse_code", "WH-MIDWEST-01")),
                        supplier_id=str(body.get("supplier_id", "")).strip(),
                        supplier_name=str(body.get("supplier_name", "")).strip(),
                        sku=str(body.get("sku", "")).strip(),
                        part_description=str(body.get("part_description", "Replacement part")),
                        lot_code=str(body.get("lot_code", "")).strip(),
                        quantity=int(body.get("quantity", 1)),
                        unit_cost_usd=float(body.get("unit_cost_usd", 18.50)),
                        days_since_delivery=int(body.get("days_since_delivery", 10)),
                        intake_notes=str(body.get("intake_notes", "")),
                        requested_at=utc_now_iso(),
                        scenario_tag="live_operator_submission",
                    )
                    intake = ReturnsIntakeAgent(datapack_name=datapack_name, data_dir=dd).capture_intake(req)
                    decision = ReturnsEvaluatorAgent(datapack_name=datapack_name, data_dir=dd).evaluate_decision(
                        did, run_label="live-ui"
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
