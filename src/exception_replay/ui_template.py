"""Modern dark-graphite Operator Console UI template for Exception Replay (zero build step).

Security invariants preserved:
- Zero inline JS event handlers (`onclick=`, etc.); all interaction uses `data-*` attributes
  with delegated event listeners.
- Every rendered string is HTML-escaped via `esc()`.
- Browser writes use same-origin JSON (`Content-Type: application/json`) against existing APIs.
"""

from __future__ import annotations

UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Exception Replay — Returns Audit Console</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #0b0c10;
    --surface: #12141a;
    --surface-2: #171a22;
    --surface-3: #1d212b;
    --border: rgba(255, 255, 255, 0.08);
    --border-strong: rgba(255, 255, 255, 0.15);
    --text: #f3f4f6;
    --text-2: #c2c8d4;
    --muted: #8b93a4;

    /* Single soft violet accent for primary actions & selected states */
    --accent: #a799ff;
    --accent-solid: #6952e8;
    --accent-hover: #5b44db;
    --accent-soft: rgba(167, 153, 255, 0.12);
    --accent-border: rgba(167, 153, 255, 0.36);

    /* Reserved semantic status palette */
    --green: #4ade80;
    --green-bg: rgba(74, 222, 128, 0.10);
    --green-border: rgba(74, 222, 128, 0.28);

    --amber: #fbbf24;
    --amber-bg: rgba(251, 191, 36, 0.10);
    --amber-border: rgba(251, 191, 36, 0.30);

    --coral: #fb7185;
    --coral-bg: rgba(251, 113, 133, 0.11);
    --coral-border: rgba(251, 113, 133, 0.32);

    --neutral-text: #cdd3df;
    --neutral-bg: rgba(255, 255, 255, 0.05);
    --neutral-border: rgba(255, 255, 255, 0.12);

    --sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    --mono: "JetBrains Mono", ui-monospace, "SF Mono", SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --radius: 10px;
    --radius-sm: 7px;
  }

  *, *::before, *::after { box-sizing: border-box; }

  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
    overflow-x: hidden;
    scrollbar-color: rgba(255, 255, 255, 0.16) transparent;
    scrollbar-width: thin;
  }

  ::-webkit-scrollbar { width: 7px; height: 7px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb {
    background: rgba(255, 255, 255, 0.14);
    border-radius: 999px;
  }
  ::-webkit-scrollbar-thumb:hover { background: rgba(255, 255, 255, 0.24); }

  /* Accessible focus ring everywhere */
  :focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .skip-link {
    position: absolute;
    left: -9999px;
    top: 8px;
    background: var(--accent-solid);
    color: #fff;
    padding: 8px 14px;
    border-radius: var(--radius-sm);
    font-weight: 600;
    z-index: 100;
    text-decoration: none;
  }
  .skip-link:focus { left: 16px; }

  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0,0,0,0);
    white-space: nowrap;
  }

  .mono { font-family: var(--mono); font-size: 12.5px; }
  .muted { color: var(--muted); }
  .text-2 { color: var(--text-2); }
  .hidden { display: none !important; }
  .wrap-any { overflow-wrap: anywhere; word-break: break-word; }

  /* Top Application Header */
  .topbar {
    position: sticky;
    top: 0;
    z-index: 30;
    background: rgba(18, 20, 26, 0.94);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
  }
  .topbar-inner {
    max-width: 1440px;
    margin: 0 auto;
    padding: 0 24px;
    min-height: 58px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
  }
  .brand-nav {
    display: flex;
    align-items: center;
    gap: 24px;
    min-width: 0;
    flex-wrap: wrap;
  }
  .brand {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    white-space: nowrap;
  }
  .brand-mark {
    width: 24px;
    height: 24px;
    border-radius: 6px;
    background: var(--accent-soft);
    border: 1px solid var(--accent-border);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--accent);
    font-family: var(--mono);
    font-size: 12px;
    font-weight: 700;
    flex-shrink: 0;
  }
  .brand h1 {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    letter-spacing: -0.015em;
    color: var(--text);
  }

  .nav-tabs {
    display: flex;
    align-items: center;
    gap: 4px;
    overflow-x: auto;
    max-width: 100%;
    scrollbar-width: none;
  }
  .nav-tabs::-webkit-scrollbar { display: none; }
  .tab {
    appearance: none;
    background: transparent;
    border: 1px solid transparent;
    color: var(--muted);
    font-family: var(--sans);
    font-size: 13.5px;
    font-weight: 500;
    padding: 7px 12px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    white-space: nowrap;
    transition: color 0.14s ease, background 0.14s ease, border-color 0.14s ease;
  }
  .tab:hover {
    color: var(--text);
    background: rgba(255, 255, 255, 0.04);
  }
  .tab.active {
    color: var(--text);
    background: var(--accent-soft);
    border-color: var(--accent-border);
    font-weight: 600;
  }

  .topbar-actions {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-shrink: 0;
  }

  /* Buttons */
  button {
    font-family: var(--sans);
    font-size: 13px;
    font-weight: 500;
    line-height: 1.25;
    cursor: pointer;
    padding: 8px 14px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    color: var(--text);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
  }
  button:hover:not(:disabled) {
    background: var(--surface-3);
    border-color: rgba(255, 255, 255, 0.24);
  }
  button.primary {
    background: var(--accent-solid);
    border-color: transparent;
    color: #ffffff;
    font-weight: 600;
  }
  button.primary:hover:not(:disabled) {
    background: var(--accent-hover);
    border-color: transparent;
  }
  button.ghost {
    background: transparent;
    border-color: var(--border);
    color: var(--text-2);
  }
  button.ghost:hover:not(:disabled) {
    background: rgba(255, 255, 255, 0.05);
    color: var(--text);
  }
  button.sm {
    padding: 5px 10px;
    font-size: 12px;
  }
  button:disabled {
    opacity: 0.55;
    cursor: wait;
  }

  .dot {
    width: 7px;
    height: 7px;
    border-radius: 999px;
    background: var(--muted);
    display: inline-block;
    flex-shrink: 0;
  }
  .dot.live { background: var(--green); }
  .dot.err { background: var(--coral); }
  .dot.warn { background: var(--amber); }

  /* Collapsible Runtime Drawer (out of primary reading path) */
  .runtime-drawer {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
  }
  .runtime-drawer-inner {
    max-width: 1440px;
    margin: 0 auto;
    padding: 12px 24px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .runtime-pills {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 500;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    max-width: 100%;
    overflow-wrap: anywhere;
  }
  .pill.live {
    color: var(--green);
    border-color: var(--green-border);
    background: var(--green-bg);
  }
  .pill.warn {
    color: var(--amber);
    border-color: var(--amber-border);
    background: var(--amber-bg);
  }
  .pill.err {
    color: var(--coral);
    border-color: var(--coral-border);
    background: var(--coral-bg);
  }

  /* Main Container */
  main {
    max-width: 1440px;
    margin: 0 auto;
    padding: 20px 24px 56px;
  }

  /* Badges */
  .badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 8px;
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 600;
    line-height: 1.3;
    white-space: nowrap;
    border: 1px solid transparent;
  }
  .b-green {
    color: var(--green);
    background: var(--green-bg);
    border-color: var(--green-border);
  }
  .b-amber {
    color: var(--amber);
    background: var(--amber-bg);
    border-color: var(--amber-border);
  }
  .b-coral {
    color: var(--coral);
    background: var(--coral-bg);
    border-color: var(--coral-border);
  }
  .b-neutral {
    color: var(--neutral-text);
    background: var(--neutral-bg);
    border-color: var(--neutral-border);
  }
  .b-accent {
    color: var(--accent);
    background: var(--accent-soft);
    border-color: var(--accent-border);
  }

  /* Dashboard Toolbar (Compact Metrics + Filters) */
  .dash-toolbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 16px;
  }
  .filters {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .chip {
    padding: 5px 11px;
    font-size: 12.5px;
    font-weight: 500;
    border-radius: 999px;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--text-2);
  }
  .chip:hover:not(:disabled) {
    background: var(--surface-2);
    color: var(--text);
    border-color: var(--border-strong);
  }
  .chip.active {
    background: var(--accent-soft);
    border-color: var(--accent-border);
    color: var(--text);
    font-weight: 600;
  }
  .chip .cnt {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--muted);
    margin-left: 2px;
  }
  .chip.active .cnt { color: var(--accent); }

  .summary-inline {
    display: flex;
    align-items: center;
    gap: 14px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: var(--muted);
  }
  .summary-stat {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .summary-stat strong {
    font-family: var(--mono);
    color: var(--text);
    font-weight: 600;
  }
  .summary-stat.coral strong { color: var(--coral); }
  .summary-stat.amber strong { color: var(--amber); }
  .summary-stat.green strong { color: var(--green); }

  /* Split Dashboard Layout */
  .split {
    display: grid;
    grid-template-columns: minmax(340px, 430px) minmax(0, 1fr);
    gap: 20px;
    align-items: start;
  }
  @media (max-width: 1080px) {
    .split { grid-template-columns: 1fr; }
  }

  /* Cards */
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
  }
  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 14px 18px;
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .card-head h2 {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    letter-spacing: -0.01em;
    color: var(--text);
  }
  .card-body { padding: 18px; }

  /* Left Returns List */
  .list-scroll {
    max-height: calc(100vh - 200px);
    overflow-y: auto;
  }
  @media (max-width: 1080px) {
    .list-scroll { max-height: 420px; }
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  .data-table th, .data-table td {
    padding: 10px 12px;
    text-align: left;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  .data-table th {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
    background: rgba(255, 255, 255, 0.015);
    white-space: nowrap;
  }
  .data-table tr:last-child td { border-bottom: none; }
  .table-wrap {
    width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }

  .returns-table td {
    padding: 0;
    border-bottom: 1px solid var(--border);
  }
  .returns-table tr:last-child td { border-bottom: none; }
  .return-row {
    cursor: pointer;
    transition: background 0.12s ease;
  }
  .return-row:hover { background: rgba(255, 255, 255, 0.025); }
  .return-row.selected { background: var(--accent-soft); }
  .return-row-inner {
    padding: 13px 16px;
    border-left: 3px solid transparent;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .return-row.selected .return-row-inner {
    border-left-color: var(--accent);
  }
  .row-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .row-id {
    font-family: var(--mono);
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text);
  }
  .row-badges {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .fee-chip {
    font-family: var(--mono);
    font-size: 11.5px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 5px;
    border: 1px solid transparent;
    white-space: nowrap;
  }
  .fee-chip.changed {
    color: var(--coral);
    background: var(--coral-bg);
    border-color: var(--coral-border);
  }
  .fee-chip.waived {
    color: var(--green);
    background: var(--green-bg);
    border-color: var(--green-border);
  }
  .fee-chip.hold {
    color: var(--amber);
    background: var(--amber-bg);
    border-color: var(--amber-border);
  }
  .fee-chip.standard {
    color: var(--neutral-text);
    background: var(--neutral-bg);
    border-color: var(--neutral-border);
  }
  .row-sub {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: var(--text-2);
  }
  .row-meta {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  .row-flags {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    font-size: 11.5px;
    color: var(--muted);
  }
  .flag-text { display: inline-flex; align-items: center; gap: 4px; }
  .flag-text.coral { color: var(--coral); }
  .flag-text.amber { color: var(--amber); }
  .flag-text.green { color: var(--green); }

  /* Decision Inspector */
  .inspector-head-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    width: 100%;
  }
  .inspector-id-group {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .inspector-hero {
    padding-bottom: 18px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 18px;
  }
  .outcome-row {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 8px;
  }
  .outcome-headline {
    margin: 0;
    font-size: 20px;
    font-weight: 650;
    letter-spacing: -0.02em;
    color: var(--text);
  }
  .one-line-reason {
    margin: 0 0 12px;
    font-size: 14px;
    color: var(--text-2);
    line-height: 1.5;
  }
  .context-bar {
    display: flex;
    align-items: center;
    gap: 8px 14px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: var(--muted);
  }
  .context-bar strong { color: var(--text); font-weight: 500; }
  .raw-quote {
    margin-top: 10px;
    padding: 9px 12px;
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    border: 1px solid var(--border);
    font-size: 12.5px;
    color: var(--text-2);
  }

  /* Comparison Grid: Original vs Current Policy */
  .section-label {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--muted);
    margin: 0 0 10px;
  }
  .compare-wrap {
    margin-bottom: 18px;
  }
  .fee-delta-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    padding: 10px 14px;
    border-radius: var(--radius-sm);
    margin-bottom: 10px;
    border: 1px solid var(--border);
    background: var(--surface-2);
  }
  .fee-delta-banner.coral {
    background: var(--coral-bg);
    border-color: var(--coral-border);
  }
  .fee-delta-banner.green {
    background: var(--green-bg);
    border-color: var(--green-border);
  }
  .fee-delta-banner.amber {
    background: var(--amber-bg);
    border-color: var(--amber-border);
  }
  .fee-delta-metric {
    font-family: var(--mono);
    font-size: 15px;
    font-weight: 700;
    color: var(--text);
  }
  .fee-delta-banner.coral .fee-delta-metric { color: var(--coral); }
  .fee-delta-banner.green .fee-delta-metric { color: var(--green); }
  .fee-delta-banner.amber .fee-delta-metric { color: var(--amber); }

  .compare-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
  }
  @media (max-width: 720px) {
    .compare-grid { grid-template-columns: 1fr; }
  }
  .compare-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 15px 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .compare-card.changed { border-color: var(--coral-border); }
  .compare-card.awaiting { border-color: var(--amber-border); border-style: dashed; }
  .compare-card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .compare-card-title {
    font-size: 11.5px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
  }
  .fee-big {
    font-family: var(--mono);
    font-size: 24px;
    font-weight: 700;
    letter-spacing: -0.02em;
    line-height: 1.15;
    color: var(--text);
  }
  .fee-big.green { color: var(--green); }
  .fee-big.coral { color: var(--coral); }
  .fee-big.amber { color: var(--amber); }
  .compare-rule {
    font-size: 12.5px;
    color: var(--text-2);
  }
  .compare-summary {
    font-size: 12.5px;
    color: var(--muted);
    line-height: 1.45;
  }
  .lot-diff-note {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--coral);
    background: var(--coral-bg);
    border: 1px solid var(--coral-border);
    border-radius: 6px;
    padding: 6px 9px;
    overflow-wrap: anywhere;
  }

  /* Source Bulletin / Evidence Block */
  .evidence-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px;
    margin-bottom: 18px;
  }
  .evidence-card.verified { border-color: var(--green-border); }
  .evidence-card.superseded { border-color: var(--coral-border); }
  .evidence-card.review { border-color: var(--amber-border); }
  .evidence-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 10px;
  }
  .evidence-clause {
    margin: 0 0 12px;
    padding: 10px 14px;
    border-left: 3px solid var(--accent);
    background: var(--surface);
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    color: var(--text);
    font-size: 13.5px;
    line-height: 1.55;
  }
  .evidence-card.verified .evidence-clause { border-left-color: var(--green); }
  .evidence-card.superseded .evidence-clause { border-left-color: var(--coral); }
  .evidence-card.review .evidence-clause { border-left-color: var(--amber); }

  .meta-kv {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 10px 16px;
  }
  .kv-item { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .kv-k {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
  }
  .kv-v {
    font-size: 13px;
    color: var(--text);
    font-weight: 500;
    overflow-wrap: anywhere;
  }

  /* Reconciliation Card */
  .reconcile-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 15px 16px;
    margin-bottom: 18px;
  }
  .reconcile-card.open { border-color: var(--amber-border); }
  .reconcile-card.done { border-color: var(--green-border); }

  /* Expandable Technical Details */
  .tech-section {
    border-top: 1px solid var(--border);
    padding-top: 16px;
  }
  details.tech-details {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    margin-bottom: 8px;
    overflow: hidden;
  }
  details.tech-details[open] {
    border-color: var(--border-strong);
  }
  details.tech-details > summary {
    list-style: none;
    cursor: pointer;
    padding: 11px 14px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-size: 13px;
    font-weight: 500;
    color: var(--text-2);
    user-select: none;
  }
  details.tech-details > summary::-webkit-details-marker { display: none; }
  details.tech-details > summary:hover { color: var(--text); background: rgba(255, 255, 255, 0.02); }
  details.tech-details > summary::after {
    content: "+";
    font-family: var(--mono);
    font-size: 14px;
    color: var(--muted);
    flex-shrink: 0;
  }
  details.tech-details[open] > summary::after { content: "−"; color: var(--accent); }
  .tech-body {
    padding: 0 14px 14px;
    border-top: 1px solid var(--border);
    padding-top: 12px;
  }

  .trace-item {
    border-left: 2px solid var(--accent-border);
    background: var(--surface);
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    padding: 10px 12px;
    margin-bottom: 8px;
  }
  .trace-item:last-child { margin-bottom: 0; }
  .trace-meta {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--muted);
    margin-bottom: 5px;
    overflow-wrap: anywhere;
  }
  .trace-meta strong { color: var(--text); }

  pre {
    background: #0a0b0e;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 12px;
    overflow-x: auto;
    font-family: var(--mono);
    font-size: 11.5px;
    line-height: 1.5;
    color: var(--text-2);
    max-height: 300px;
    margin: 8px 0 0;
  }

  /* Bulletin & Learning 3-Step Workflow */
  .stepper {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px;
    margin-bottom: 20px;
  }
  @media (max-width: 820px) {
    .stepper { grid-template-columns: 1fr; }
  }
  .step-pill {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px 16px;
    display: flex;
    align-items: flex-start;
    gap: 12px;
  }
  .step-pill.active-step { border-color: var(--accent-border); background: rgba(167, 153, 255, 0.05); }
  .step-pill.done-step { border-color: var(--green-border); }
  .step-num {
    width: 24px;
    height: 24px;
    border-radius: 999px;
    background: var(--surface-3);
    border: 1px solid var(--border-strong);
    color: var(--text);
    font-family: var(--mono);
    font-size: 12px;
    font-weight: 700;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    margin-top: 1px;
  }
  .step-pill.active-step .step-num {
    background: var(--accent-soft);
    border-color: var(--accent-border);
    color: var(--accent);
  }
  .step-pill.done-step .step-num {
    background: var(--green-bg);
    border-color: var(--green-border);
    color: var(--green);
  }
  .step-title { font-size: 13.5px; font-weight: 600; color: var(--text); margin-bottom: 2px; }
  .step-desc { font-size: 12px; color: var(--muted); }

  .workflow-stack {
    display: flex;
    flex-direction: column;
    gap: 20px;
  }

  /* Forms */
  .form-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 12px;
  }
  @media (max-width: 560px) {
    .form-grid { grid-template-columns: 1fr; }
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: 5px;
    min-width: 0;
  }
  .field label, label.field {
    display: flex;
    flex-direction: column;
    gap: 5px;
    font-size: 12px;
    font-weight: 500;
    color: var(--text-2);
    min-width: 0;
  }
  input, select, textarea {
    width: 100%;
    min-width: 0;
    background: var(--bg);
    border: 1px solid var(--border-strong);
    color: var(--text);
    border-radius: var(--radius-sm);
    padding: 8px 10px;
    font-family: var(--sans);
    font-size: 13.5px;
    line-height: 1.4;
    transition: border-color 0.14s ease, background 0.14s ease;
  }
  input.mono-in, textarea.mono-in { font-family: var(--mono); font-size: 12.5px; }
  input:hover, select:hover, textarea:hover { border-color: rgba(255, 255, 255, 0.24); }
  input:focus, select:focus, textarea:focus {
    outline: none;
    border-color: var(--accent);
    box-shadow: 0 0 0 2px rgba(167, 153, 255, 0.22);
  }
  textarea { resize: vertical; }

  details.adv-details {
    margin-top: 14px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }
  details.adv-details > summary {
    cursor: pointer;
    padding: 10px 14px;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--text-2);
    list-style: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  details.adv-details > summary::-webkit-details-marker { display: none; }
  details.adv-details > summary::after {
    content: "Show";
    font-size: 11.5px;
    color: var(--accent);
    font-weight: 600;
  }
  details.adv-details[open] > summary::after { content: "Hide"; }
  .adv-body {
    padding: 12px 14px 14px;
    border-top: 1px solid var(--border);
  }

  .actions-row {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-top: 14px;
  }

  /* Inline Status / Evidence Preview Banner */
  .status-box {
    margin-top: 14px;
    padding: 13px 15px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    font-size: 13px;
  }
  .status-box.loading { border-color: var(--accent-border); background: var(--accent-soft); }
  .status-box.verified { border-color: var(--green-border); background: var(--green-bg); }
  .status-box.rejected { border-color: var(--coral-border); background: var(--coral-bg); }
  .status-box.hold { border-color: var(--amber-border); background: var(--amber-bg); }
  .status-box-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    margin-bottom: 6px;
  }
  .status-box.verified .status-box-title { color: var(--green); }
  .status-box.rejected .status-box-title { color: var(--coral); }
  .status-box.hold .status-box-title { color: var(--amber); }
  .status-box.loading .status-box-title { color: var(--accent); }

  .divider-label {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 28px 0 14px;
    color: var(--muted);
    font-size: 11.5px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
  }
  .divider-label::after {
    content: "";
    flex: 1;
    height: 1px;
    background: var(--border);
  }

  /* Toast */
  .toast {
    position: fixed;
    bottom: 20px;
    right: 20px;
    padding: 12px 16px;
    border-radius: var(--radius);
    background: var(--surface-2);
    border: 1px solid var(--accent-border);
    color: var(--text);
    font-size: 13px;
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.55);
    z-index: 60;
    display: none;
    max-width: min(440px, calc(100vw - 32px));
    line-height: 1.45;
  }

  /* Mobile polish */
  @media (max-width: 640px) {
    .topbar-inner { padding: 10px 14px; gap: 10px; }
    .brand-nav { gap: 10px; width: 100%; justify-content: space-between; }
    .topbar-actions { width: 100%; justify-content: space-between; }
    .topbar-actions button.primary { flex: 1; }
    .runtime-drawer-inner { padding: 10px 14px; }
    main { padding: 14px 14px 44px; }
    .card-head { padding: 12px 14px; }
    .card-body { padding: 14px; }
    .outcome-headline { font-size: 18px; }
    .fee-big { font-size: 21px; }
  }
</style>
</head>
<body>
<a class="skip-link" href="#main-content">Skip to main content</a>

<header class="topbar">
  <div class="topbar-inner">
    <div class="brand-nav">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">ER</span>
        <h1>Exception Replay</h1>
      </div>
      <nav class="nav-tabs" id="tab-bar" role="tablist" aria-label="Console views">
        <button type="button" class="tab active" role="tab" aria-selected="true" data-tab="decisions">Returns</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="revisions">Bulletins &amp; Learning</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="new-return">New Return</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="report">Audit Report</button>
      </nav>
    </div>
    <div class="topbar-actions">
      <button type="button" class="primary" id="btn-replay">Replay under current policy</button>
      <button type="button" class="ghost" id="btn-runtime" aria-expanded="false" aria-controls="runtime-drawer">
        <span class="dot" id="runtime-dot" aria-hidden="true"></span>
        <span id="runtime-btn-label">Runtime</span>
      </button>
    </div>
  </div>
</header>

<aside class="runtime-drawer hidden" id="runtime-drawer" aria-label="Runtime status and diagnostics">
  <div class="runtime-drawer-inner">
    <div class="runtime-pills">
      <span class="pill" id="meko-pill">Connecting to local Meko…</span>
      <span class="pill mono" id="dp-pill">datapack: —</span>
      <span class="pill hidden" id="yb-pill">YugabyteDB YSQL</span>
    </div>
    <div class="actions-row" style="margin-top:0">
      <button type="button" class="ghost sm" id="btn-refresh">Refresh Live Meko</button>
      <button type="button" class="ghost sm" id="btn-report">Generate Audit Report</button>
    </div>
  </div>
</aside>

<main id="main-content" tabindex="-1">
  <!-- TAB 1: RETURNS DASHBOARD & DECISION INSPECTOR -->
  <section id="tab-decisions" role="tabpanel" aria-label="Returns dashboard">
    <div class="dash-toolbar">
      <div class="filters" id="filter-bar" role="group" aria-label="Filter returns">
        <button type="button" class="chip active" aria-pressed="true" data-filter="ALL">All <span class="cnt" id="cnt-ALL">—</span></button>
        <button type="button" class="chip" aria-pressed="false" data-filter="IMPACTED">Changed <span class="cnt" id="cnt-IMPACTED">—</span></button>
        <button type="button" class="chip" aria-pressed="false" data-filter="HOLD_FOR_REVIEW">Needs review <span class="cnt" id="cnt-HOLD_FOR_REVIEW">—</span></button>
        <button type="button" class="chip" aria-pressed="false" data-filter="AWAITING_REPLAY">Awaiting replay <span class="cnt" id="cnt-AWAITING_REPLAY">—</span></button>
        <button type="button" class="chip" aria-pressed="false" data-filter="STALE">Superseded rule <span class="cnt" id="cnt-STALE">—</span></button>
        <button type="button" class="chip" aria-pressed="false" data-filter="APPROVE_EXCEPTION_RETURN">Waiver 0% <span class="cnt" id="cnt-APPROVE_EXCEPTION_RETURN">—</span></button>
        <button type="button" class="chip" aria-pressed="false" data-filter="STANDARD_POLICY_RETURN">Standard 15% <span class="cnt" id="cnt-STANDARD_POLICY_RETURN">—</span></button>
      </div>
      <div class="summary-inline" id="kpi-strip" aria-live="polite"></div>
    </div>

    <div class="split">
      <!-- Compact Returns List -->
      <div class="card">
        <div class="card-head">
          <h2>Returns</h2>
          <span class="muted mono" id="decision-count">—</span>
        </div>
        <div class="list-scroll">
          <table class="returns-table" aria-label="Return decisions">
            <tbody id="decisions-tbody"></tbody>
          </table>
        </div>
      </div>

      <!-- Decision Inspector -->
      <div class="card" id="inspector-card" aria-live="polite">
        <div class="card-head">
          <div class="inspector-head-meta">
            <div class="inspector-id-group">
              <h2 class="mono" id="inspector-title">Select a return</h2>
            </div>
            <span class="pill" id="inspector-verify">No decision selected</span>
          </div>
        </div>
        <div class="card-body" id="inspector-body">
          <p class="muted" style="margin:0">Select a return from the list to inspect its outcome, compare the original decision against current policy, review the backing supplier bulletin clause, and expand cryptographic traces.</p>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 2: BULLETIN & LEARNING WORKFLOW + POLICY REVISIONS -->
  <section id="tab-revisions" class="hidden" role="tabpanel" aria-label="Bulletin and learning workflow">
    <div class="stepper" id="workflow-stepper" aria-label="Bulletin-backed learning steps">
      <div class="step-pill active-step" id="step-pill-1">
        <span class="step-num" aria-hidden="true">1</span>
        <div>
          <div class="step-title">Add supplier bulletin</div>
          <div class="step-desc" id="step-status-1">Index original text in Meko KB + SHA-256 artifact</div>
        </div>
      </div>
      <div class="step-pill" id="step-pill-2">
        <span class="step-num" aria-hidden="true">2</span>
        <div>
          <div class="step-title">Preview supporting clause</div>
          <div class="step-desc" id="step-status-2">Verify verbatim clause from bound KB document</div>
        </div>
      </div>
      <div class="step-pill" id="step-pill-3">
        <span class="step-num" aria-hidden="true">3</span>
        <div>
          <div class="step-title">Approve scoped learning</div>
          <div class="step-desc" id="step-status-3">Promote verified mapping to Meko Collective Memory</div>
        </div>
      </div>
    </div>

    <div class="workflow-stack">
      <!-- STEP 1: SUPPLIER BULLETINS -->
      <div class="card">
        <div class="card-head">
          <div>
            <h2>Step 1 · Add Supplier Bulletin (Meko KB + Immutable Artifact)</h2>
            <div class="muted" style="font-size:12px;margin-top:2px">Activated only after Meko KB indexing completes and real KB document ID is bound to the SHA-256 artifact.</div>
          </div>
          <div class="actions-row" id="bulletin-preset-bar" style="margin-top:0">
            <button type="button" class="ghost sm" data-bpreset="v1">Preset: Bulletin v1</button>
            <button type="button" class="ghost sm" data-bpreset="v2">Preset: Supersede v2</button>
          </div>
        </div>
        <div class="card-body">
          <form id="bulletin-form">
            <div class="form-grid">
              <label class="field">Bulletin ID <input class="mono-in" name="bulletin_id" id="bul-id" value="SUP-XREF-NB-4402" required /></label>
              <label class="field">Version <input class="mono-in" name="version" id="bul-ver" type="number" value="1" min="1" required /></label>
              <label class="field">Supplier ID <input class="mono-in" name="supplier_id" id="bul-sup-id" value="SUP-NORTHBAY" required /></label>
              <label class="field">Part SKU <input class="mono-in" name="sku" id="bul-sku" value="BRG-4402-SEAL" required /></label>
            </div>
            <label class="field" style="margin-top:12px">Bulletin Title
              <input name="title" id="bul-title" value="NorthBay 4402 Nitrile Lip Cross-Reference v1" required />
            </label>
            <label class="field" style="margin-top:12px">Original Supplier Bulletin Text
              <textarea name="body_text" id="bul-body" rows="3" required># Supplier Bulletin SUP-XREF-NB-4402 v1

NorthBay Precision Components (SUP-NORTHBAY) confirms that warehouse shorthand "NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL (sealed radial ball bearing 4402 with nitrile rubber lip). Open-cage BRG-4402-OPEN is excluded.</textarea>
            </label>

            <details class="adv-details">
              <summary>Advanced bulletin metadata (supersedes version, supplier name, effective window)</summary>
              <div class="adv-body">
                <div class="form-grid">
                  <label class="field">Supersedes Version # <input class="mono-in" name="supersedes_version" id="bul-sup-ver" type="number" value="" placeholder="Blank for v1" /></label>
                  <label class="field">Supplier Name <input name="supplier_name" id="bul-sup-name" value="NorthBay Precision Components" /></label>
                  <label class="field">Effective From (ISO UTC) <input class="mono-in" name="effective_from" id="bul-from" value="2026-12-01T00:00:00Z" required /></label>
                  <label class="field">Effective Until (ISO UTC) <input class="mono-in" name="effective_until" id="bul-until" value="2027-03-31T23:59:59Z" required /></label>
                </div>
              </div>
            </details>

            <div id="bulletin-status-banner" class="status-box hidden" aria-live="polite"></div>

            <div class="actions-row">
              <button type="submit" id="btn-submit-bulletin">Index &amp; Activate Bulletin in Meko KB</button>
            </div>
          </form>

          <div style="margin-top:18px">
            <div class="section-label">Indexed Supplier Bulletins in Meko KB</div>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Bulletin &amp; Version</th>
                    <th>State</th>
                    <th>Supplier &amp; SKU</th>
                    <th>KB Document ID</th>
                    <th>Artifact SHA-256</th>
                  </tr>
                </thead>
                <tbody id="bulletins-tbody"></tbody>
              </table>
            </div>
          </div>
        </div>
      </div>

      <!-- STEP 2 & 3: PREVIEW CLAUSE & APPROVE LEARNING -->
      <div class="card">
        <div class="card-head">
          <div>
            <h2>Step 2 &amp; 3 · Preview Supporting Clause &amp; Approve Scoped Learning</h2>
            <div class="muted" style="font-size:12px;margin-top:2px">Learning interprets messy warehouse notes only; exact scope and typed policy always control waivers.</div>
          </div>
        </div>
        <div class="card-body">
          <form id="learning-form">
            <div class="form-grid">
              <label class="field">Mapping ID <input class="mono-in" name="mapping_id" value="MAP-NB-4402-WH01" required /></label>
              <label class="field">Evidence Bulletin ID <input class="mono-in" name="evidence_bulletin_id" id="learn-bul-id" value="SUP-XREF-NB-4402" required /></label>
              <label class="field">Bulletin Version <input class="mono-in" name="evidence_bulletin_version" id="learn-bul-ver" type="number" value="1" min="1" required /></label>
              <label class="field">Approved By <input class="mono-in" name="approved_by" value="ops-director-priya" /></label>
            </div>

            <div class="form-grid" style="margin-top:12px">
              <label class="field">Warehouse Source Phrase <input name="source_phrase" value="NorthBay 4402 nitrile lip bearing" required /></label>
              <label class="field">Canonical Supplier ID <input class="mono-in" name="canonical_supplier_id" value="SUP-NORTHBAY" required /></label>
              <label class="field">Canonical SKU <input class="mono-in" name="canonical_sku" value="BRG-4402-SEAL" required /></label>
            </div>

            <label class="field" style="margin-top:12px">Approval Reason
              <input name="reason" value="Verified against Meko KB supplier bulletin cross-reference after recurring dock hold." required />
            </label>

            <details class="adv-details">
              <summary>Advanced evidence &amp; scope fields (warehouses, qualifiers, aliases, revision, validity)</summary>
              <div class="adv-body">
                <div class="form-grid">
                  <label class="field">Revision # <input class="mono-in" name="revision" type="number" value="1" min="1" required /></label>
                  <label class="field">Warehouse Scope <input class="mono-in" name="warehouse_scope" value="WH-MIDWEST-01, WH-EAST-02" required /></label>
                  <label class="field">Canonical Supplier Name <input name="canonical_supplier_name" value="NorthBay Precision Components" /></label>
                  <label class="field">Approval Status
                    <select name="approval_status">
                      <option value="approved">Approved (promote to Meko Collective Memory)</option>
                      <option value="draft_pending_ops">Draft (unpromoted — holds returns)</option>
                      <option value="revoked">Revoked (retires older mapping)</option>
                    </select>
                  </label>
                  <label class="field">Required Qualifiers <input name="required_qualifiers" value="seal, sealed, nitrile, lip" /></label>
                  <label class="field">Forbidden Qualifiers <input name="forbidden_qualifiers" value="open, unsealed, open-cage, shielded" /></label>
                  <label class="field">Supplier Aliases <input name="supplier_aliases" value="northbay, north bay, nb" /></label>
                  <label class="field">Effective From (ISO UTC) <input class="mono-in" name="effective_from" value="2026-12-01T00:00:00Z" required /></label>
                  <label class="field">Effective Until (ISO UTC) <input class="mono-in" name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
                </div>
              </div>
            </details>

            <div id="evidence-preview-box" class="status-box hidden" aria-live="polite"></div>
            <div id="learning-status-banner" class="status-box hidden" aria-live="polite"></div>

            <div class="actions-row">
              <button type="button" id="btn-preview-evidence">2. Preview Supporting Clause in Meko KB</button>
              <button type="submit" class="primary" id="btn-submit-learning">3. Approve &amp; Publish Learning to Meko</button>
            </div>
          </form>

          <div style="margin-top:18px">
            <div class="section-label">Governed Intake Alias Learnings in Meko Collective Memory</div>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Mapping &amp; Rev</th>
                    <th>Governance State</th>
                    <th>Source Phrase &amp; Scope</th>
                    <th>Canonical Target</th>
                    <th>Evidence &amp; Reviewer</th>
                    <th>Artifact SHA-256</th>
                  </tr>
                </thead>
                <tbody id="learnings-tbody"></tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="divider-label">Supplier Exception Policy Revisions</div>

    <div class="workflow-stack">
      <div class="card">
        <div class="card-head">
          <h2>Immutable Exception Revisions in Meko</h2>
          <span class="muted" style="font-size:12px">Older v1 revisions remain immutable so historical claims stay auditable</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Exception / Rev</th>
                <th>Rule State</th>
                <th>Supplier &amp; Part SKU</th>
                <th>Covered Lot Scope</th>
                <th>Reviewer &amp; Bulletin</th>
                <th>Meko Artifact &amp; Memory</th>
              </tr>
            </thead>
            <tbody id="revisions-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>Record Policy Revision Correction</h2>
          <span class="muted mono" style="font-size:12px">agent: supplier-policy-steward</span>
        </div>
        <div class="card-body">
          <form id="rev-form">
            <div class="form-grid">
              <label class="field">Exception ID <input class="mono-in" name="exception_id" value="EXC-NB-402" required /></label>
              <label class="field">Revision # <input class="mono-in" name="revision" type="number" value="3" min="1" required /></label>
              <label class="field">Supplier ID <input class="mono-in" name="supplier_id" value="SUP-NORTHBAY" required /></label>
              <label class="field">Exact SKU <input class="mono-in" name="sku" value="BRG-4402-SEAL" required /></label>
              <label class="field">Covered Lot Scope <input class="mono-in" name="lot_scope" value="LOT-2026-Q4-A, LOT-2026-Q4-B" /></label>
              <label class="field">Approval Status
                <select name="approval_status">
                  <option value="approved">Approved (promote to shared memory)</option>
                  <option value="draft_pending_ops">Draft — pending ops sign-off (holds returns)</option>
                  <option value="revoked">Revoked (retires older approval, no fallback)</option>
                </select>
              </label>
              <label class="field">Approved By <input class="mono-in" name="approved_by" value="ops-director-priya" /></label>
              <label class="field">Bulletin Ref <input class="mono-in" name="bulletin_ref" value="NB-RMA-2026-114-REV3" required /></label>
            </div>
            <label class="field" style="margin-top:12px">Reason
              <input name="reason" value="Supplemental supplier lab update adjusting covered lot scope." required />
            </label>
            <details class="adv-details">
              <summary>Advanced revision metadata (supersedes rev, supplier name, effective window)</summary>
              <div class="adv-body">
                <div class="form-grid">
                  <label class="field">Supersedes Rev # <input class="mono-in" name="supersedes_revision" type="number" value="2" /></label>
                  <label class="field">Supplier Name <input name="supplier_name" value="NorthBay Precision Components" required /></label>
                  <label class="field">Effective From (ISO UTC) <input class="mono-in" name="effective_from" value="2026-12-11T00:00:00Z" required /></label>
                  <label class="field">Effective Until (ISO UTC) <input class="mono-in" name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
                </div>
              </div>
            </details>
            <div class="actions-row">
              <button type="submit" class="primary" id="btn-submit-rev">Write Revision to Meko</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 3: LIVE RETURN INTAKE & EVALUATE -->
  <section id="tab-new-return" class="hidden" role="tabpanel" aria-label="Submit synthetic return">
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Submit Synthetic Return (2 Independent Meko Agents)</h2>
          <div class="muted" style="font-size:12px;margin-top:2px">Captures intake via <span class="mono">returns-intake-agent</span>, then opens an independent <span class="mono">returns-evaluator-agent</span> session against live Meko memory.</div>
        </div>
      </div>
      <div class="card-body">
        <div class="section-label">Scenario Presets</div>
        <div class="filters" id="preset-bar" style="margin-bottom:16px">
          <button type="button" class="chip" data-preset="messy_hold">Messy Raw Note (Hold)</button>
          <button type="button" class="chip" data-preset="paraphrase">Held-Out Paraphrase</button>
          <button type="button" class="chip" data-preset="covered">Covered Lot A</button>
          <button type="button" class="chip" data-preset="narrowed">Narrowed Lot B</button>
          <button type="button" class="chip" data-preset="nearmatch">Near-Match SKU</button>
          <button type="button" class="chip" data-preset="missing">Missing Lot (Hold)</button>
        </div>

        <form id="return-form">
          <div class="form-grid">
            <label class="field">Decision ID <input class="mono-in" name="decision_id" id="ret-did" value="DEC-RET-LIVE-01" required /></label>
            <label class="field">Lot Code <input class="mono-in" name="lot_code" id="ret-lot" value="LOT-2026-Q4-B" placeholder="Leave blank to test Hold" /></label>
            <label class="field">Warehouse <input class="mono-in" name="warehouse_code" id="ret-wh" value="WH-MIDWEST-01" /></label>
            <label class="field">Quantity <input class="mono-in" name="quantity" type="number" value="10" min="1" required /></label>
          </div>

          <label class="field" style="margin-top:12px">Raw Unstructured Warehouse / Supplier Note
            <input name="raw_intake_text" id="ret-raw" value="" placeholder="Used when Supplier ID & SKU are unknown on the dock slip" />
          </label>

          <div class="form-grid" style="margin-top:12px">
            <label class="field">Supplier ID (blank for raw note) <input class="mono-in" name="supplier_id" id="ret-sup" value="SUP-NORTHBAY" /></label>
            <label class="field">Supplier Name <input name="supplier_name" id="ret-sup-name" value="NorthBay Precision Components" /></label>
            <label class="field">SKU (blank for raw note) <input class="mono-in" name="sku" id="ret-sku" value="BRG-4402-SEAL" /></label>
            <label class="field">Part Description <input name="part_description" id="ret-desc" value="Sealed radial ball bearing 4402 (nitrile lip)" /></label>
          </div>

          <label class="field" style="margin-top:12px">Intake Notes
            <input name="intake_notes" id="ret-notes" value="Live operator console submission testing current active Meko revision." />
          </label>

          <div class="actions-row">
            <button type="submit" class="primary" id="btn-submit-return">Run Intake Agent → Independent Evaluator</button>
          </div>
        </form>
      </div>
    </div>
  </section>

  <!-- TAB 4: AUDIT REPORT -->
  <section id="tab-report" class="hidden" role="tabpanel" aria-label="Audit report">
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Generated Audit Report</h2>
          <div class="muted" style="font-size:12px;margin-top:2px">Synthesized from live Meko cross-agent traces and stored as an immutable SHA-256 artifact.</div>
        </div>
        <div class="actions-row" style="margin-top:0">
          <button type="button" class="primary" id="btn-regen-report">Regenerate &amp; Save to Meko</button>
        </div>
      </div>
      <div class="card-body">
        <div id="report-meta" class="muted mono wrap-any" style="margin-bottom:12px"></div>
        <pre id="report-md" style="max-height:640px;white-space:pre-wrap">Click "Regenerate &amp; Save to Meko" to synthesize and verify the report from live Meko traces.</pre>
      </div>
    </div>
  </section>
</main>

<div class="toast" id="toast" role="status" aria-live="polite"></div>

<script>
let SNAPSHOT = null;
let CURRENT_FILTER = 'ALL';
let SELECTED_DECISION = null;
let LAST_PREVIEW_STATE = null; // null | 'verified' | 'rejected'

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
  t.style.borderColor = isErr ? 'var(--coral-border)' : 'var(--accent-border)';
  t.style.display = 'block';
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => { t.style.display = 'none'; }, 4800);
}

function outcomeMeta(outcome, feePct) {
  if (outcome === 'APPROVE_EXCEPTION_RETURN') {
    const fee = feePct != null ? `${feePct}%` : '0%';
    return { title: `Exception Waiver Approved`, feeText: `${fee} fee`, cls: 'b-green', tone: 'green', icon: '✓' };
  }
  if (outcome === 'STANDARD_POLICY_RETURN') {
    const fee = feePct != null ? `${feePct}%` : '15%';
    return { title: `Standard Return Policy`, feeText: `${fee} fee`, cls: 'b-neutral', tone: 'neutral', icon: '•' };
  }
  if (outcome === 'HOLD_FOR_REVIEW') {
    return { title: `Held for Human Review`, feeText: `Hold`, cls: 'b-amber', tone: 'amber', icon: '!' };
  }
  return { title: outcome || 'Unknown', feeText: '—', cls: 'b-neutral', tone: 'neutral', icon: '•' };
}

function outcomeBadge(o, feePct=null) {
  const m = outcomeMeta(o, feePct);
  const label = o === 'HOLD_FOR_REVIEW' ? m.title : `${m.title} · ${m.feeText}`;
  return `<span class="badge ${m.cls}"><span aria-hidden="true">${m.icon}</span>${esc(label)}</span>`;
}

function deltaBadge(d) {
  if (!d) return `<span class="badge b-amber"><span aria-hidden="true">◔</span>Awaiting replay</span>`;
  if (d === 'IMPACTED_OUTCOME_CHANGED') return `<span class="badge b-coral"><span aria-hidden="true">✕</span>Changed on replay</span>`;
  if (d === 'UNCHANGED_STILL_COVERED') return `<span class="badge b-green"><span aria-hidden="true">✓</span>Still covered</span>`;
  if (d === 'UNCHANGED_HOLD') return `<span class="badge b-amber"><span aria-hidden="true">!</span>Still held</span>`;
  return `<span class="badge b-neutral"><span aria-hidden="true">•</span>Unchanged</span>`;
}

function feeLabelShort(outcome, feePct) {
  if (outcome === 'HOLD_FOR_REVIEW') return 'Hold';
  if (feePct != null) return `${feePct}%`;
  if (outcome === 'APPROVE_EXCEPTION_RETURN') return '0%';
  if (outcome === 'STANDARD_POLICY_RETURN') return '15%';
  return '—';
}

function compactReason(text, maxLen=165) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return 'Evaluated against active Meko policy records.';
  return clean.length > maxLen ? clean.slice(0, maxLen - 1).trimEnd() + '…' : clean;
}

function formatShortTs(iso) {
  if (!iso) return '—';
  const s = String(iso).trim();
  return s.length >= 16 ? s.slice(0, 16).replace('T', ' ') + ' UTC' : s;
}

function switchTab(name) {
  document.querySelectorAll('#tab-bar .tab').forEach(b => {
    const active = b.dataset.tab === name;
    b.classList.toggle('active', active);
    b.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  ['decisions', 'revisions', 'new-return', 'report'].forEach(t => {
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
  });
}

function setFilter(f) {
  CURRENT_FILTER = f;
  document.querySelectorAll('#filter-bar .chip').forEach(c => {
    const active = c.dataset.filter === f;
    c.classList.toggle('active', active);
    c.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  renderDecisions();
}

function toggleRuntimeDrawer() {
  const drawer = document.getElementById('runtime-drawer');
  const btn = document.getElementById('btn-runtime');
  const willOpen = drawer.classList.contains('hidden');
  drawer.classList.toggle('hidden', !willOpen);
  btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
}

function updateStepper() {
  const bulletins = SNAPSHOT?.bulletins || [];
  const learnings = SNAPSHOT?.alias_mappings || [];
  const activeBul = bulletins.find(b => b.is_latest_governing);
  const supersededBul = bulletins.find(b => b.is_superseded);
  const activeLearn = learnings.filter(m => m.is_latest_approved);

  const p1 = document.getElementById('step-pill-1');
  const s1 = document.getElementById('step-status-1');
  if (activeBul) {
    p1.className = 'step-pill done-step';
    s1.textContent = `Active: ${activeBul.bulletin_id} v${activeBul.version}` + (supersededBul ? ` (v${supersededBul.version} superseded)` : '');
  } else {
    p1.className = 'step-pill active-step';
    s1.textContent = 'No bulletin indexed yet — upload v1 below';
  }

  const p2 = document.getElementById('step-pill-2');
  const s2 = document.getElementById('step-status-2');
  if (LAST_PREVIEW_STATE === 'verified') {
    p2.className = 'step-pill done-step';
    s2.textContent = 'Supporting clause verified against bound KB doc & SHA-256';
  } else if (LAST_PREVIEW_STATE === 'rejected') {
    p2.className = 'step-pill active-step';
    s2.textContent = 'Last preview rejected — check bulletin ID/version or clause';
  } else {
    p2.className = activeBul ? 'step-pill active-step' : 'step-pill';
    s2.textContent = 'Query Meko KB to preview verbatim supporting clause';
  }

  const p3 = document.getElementById('step-pill-3');
  const s3 = document.getElementById('step-status-3');
  if (activeLearn.length) {
    p3.className = 'step-pill done-step';
    s3.textContent = `${activeLearn.length} active promoted learning${activeLearn.length === 1 ? '' : 's'} in Collective Memory`;
  } else {
    p3.className = LAST_PREVIEW_STATE === 'verified' ? 'step-pill active-step' : 'step-pill';
    s3.textContent = 'Approve and promote scoped mapping after clause verification';
  }
}

async function loadSnapshot() {
  const pill = document.getElementById('meko-pill');
  const rdot = document.getElementById('runtime-dot');
  const rlbl = document.getElementById('runtime-btn-label');
  try {
    const res = await fetch('/api/snapshot');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to load Meko snapshot');
    SNAPSHOT = data;
    const st = data.meko_status || {};
    const store = st.storage || {};
    pill.className = 'pill live';
    pill.textContent = `● Meko ${data.meko_server?.version || ''} · PID ${st.pid || '?'} · ${(store.used_bytes || 0).toLocaleString()} B persisted`;
    document.getElementById('dp-pill').textContent = `datapack: ${data.datapack_name} (${(data.datapack_id || '').slice(0, 8)})`;
    const ybPill = document.getElementById('yb-pill');
    if (data.yugabyte_index && data.yugabyte_index.enabled) {
      ybPill.className = 'pill live';
      ybPill.textContent = `● YugabyteDB YSQL :${data.yugabyte_index.port} · ${data.yugabyte_index.decisions_indexed} indexed · ${data.yugabyte_index.ops_followup_open} follow-up`;
      rlbl.textContent = 'Meko · YSQL';
    } else {
      ybPill.className = 'pill hidden';
      rlbl.textContent = 'Meko Live';
    }
    rdot.className = 'dot live';

    renderKpis();
    renderDecisions();
    renderRevisions();
    renderBulletins();
    renderLearnings();
    updateStepper();

    if (SELECTED_DECISION && (data.decisions || []).some(d => d.decision_id === SELECTED_DECISION)) {
      await inspectDecision(SELECTED_DECISION);
    } else if (data.decisions?.length) {
      const firstImpacted = data.decisions.find(d => data.latest_replay_by_decision?.[d.decision_id]?.impacted);
      await inspectDecision((firstImpacted || data.decisions[0]).decision_id);
    }
    if (data.audit_reports?.length) {
      loadLatestReport(data.audit_reports[0].artifact_sha256);
    }
  } catch (e) {
    pill.className = 'pill err';
    pill.textContent = `✕ Meko Dependency Failed (Fail-Closed)`;
    rdot.className = 'dot err';
    rlbl.textContent = 'Disconnected';
    showToast(e.message, true);
  }
}

function renderKpis() {
  const decisions = SNAPSHOT.decisions || [];
  const replays = SNAPSHOT.latest_replay_by_decision || {};
  const recs = SNAPSHOT.reconciliation_by_decision || {};

  const awaiting = decisions.filter(d => !replays[d.decision_id]).length;
  const impacted = decisions.filter(d => replays[d.decision_id]?.delta_status === 'IMPACTED_OUTCOME_CHANGED').length;
  const stale = decisions.filter(d => !!d.stale_evidence).length;
  const holds = decisions.filter(d => d.outcome === 'HOLD_FOR_REVIEW').length;
  const approved = decisions.filter(d => d.outcome === 'APPROVE_EXCEPTION_RETURN').length;
  const standard = decisions.filter(d => d.outcome === 'STANDARD_POLICY_RETURN').length;
  const openFollowup = SNAPSHOT.yugabyte_index?.enabled
    ? SNAPSHOT.yugabyte_index.ops_followup_open
    : decisions.filter(d => replays[d.decision_id]?.impacted && recs[d.decision_id]?.reconciliation_state !== 'RECONCILED_BY_OPS').length;

  const setCnt = (id, n) => { const el = document.getElementById(id); if (el) el.textContent = String(n); };
  setCnt('cnt-ALL', decisions.length);
  setCnt('cnt-IMPACTED', impacted);
  setCnt('cnt-HOLD_FOR_REVIEW', holds);
  setCnt('cnt-AWAITING_REPLAY', awaiting);
  setCnt('cnt-STALE', stale);
  setCnt('cnt-APPROVE_EXCEPTION_RETURN', approved);
  setCnt('cnt-STANDARD_POLICY_RETURN', standard);

  const items = [
    `<span class="summary-stat"><strong>${decisions.length}</strong> returns</span>`,
    `<span class="summary-stat ${openFollowup > 0 ? 'coral' : 'green'}"><strong>${openFollowup}</strong> open follow-up</span>`,
    `<span class="summary-stat ${holds > 0 ? 'amber' : ''}"><strong>${holds}</strong> review holds</span>`,
  ];
  if (awaiting > 0) {
    items.push(`<span class="summary-stat amber"><strong>${awaiting}</strong> awaiting replay</span>`);
  }
  document.getElementById('kpi-strip').innerHTML = items.join('');
}

function renderDecisions() {
  const tbody = document.getElementById('decisions-tbody');
  const replays = SNAPSHOT.latest_replay_by_decision || {};
  const recs = SNAPSHOT.reconciliation_by_decision || {};
  const rows = (SNAPSHOT.decisions || []).filter(d => {
    const rep = replays[d.decision_id];
    if (CURRENT_FILTER === 'ALL') return true;
    if (CURRENT_FILTER === 'IMPACTED') return rep?.delta_status === 'IMPACTED_OUTCOME_CHANGED';
    if (CURRENT_FILTER === 'AWAITING_REPLAY') return !rep;
    if (CURRENT_FILTER === 'STALE') return !!d.stale_evidence;
    return d.outcome === CURRENT_FILTER;
  });

  document.getElementById('decision-count').textContent = `${rows.length} shown`;

  if (!rows.length) {
    tbody.innerHTML = `<tr><td style="padding:20px 16px" class="muted">No returns match the active filter.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows.map(d => {
    const req = d.request || {};
    const rep = replays[d.decision_id] || null;
    const rec = recs[d.decision_id] || null;
    const sel = SELECTED_DECISION === d.decision_id;

    // Concise fee / outcome indicator
    const beforeFee = feeLabelShort(d.outcome, d.restocking_fee_pct);
    let feeHtml = '';
    if (rep && rep.impacted) {
      const afterFee = feeLabelShort(rep.after.outcome, rep.after.restocking_fee_pct);
      feeHtml = `<span class="fee-chip changed">${esc(beforeFee)} → ${esc(afterFee)}</span>`;
    } else {
      const cls = d.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'waived' : (d.outcome === 'HOLD_FOR_REVIEW' ? 'hold' : 'standard');
      const txt = d.outcome === 'HOLD_FOR_REVIEW' ? 'Hold' : `${beforeFee} fee`;
      feeHtml = `<span class="fee-chip ${cls}">${esc(txt)}</span>`;
    }

    // Concise follow-up / replay state badge
    let statusHtml = '';
    if (!rep) {
      statusHtml = `<span class="badge b-amber">Awaiting replay</span>`;
    } else if (rec && rec.reconciliation_state === 'RECONCILED_BY_OPS') {
      statusHtml = `<span class="badge b-green">✓ Reconciled</span>`;
    } else if (rep.impacted) {
      statusHtml = `<span class="badge b-coral">Follow-up</span>`;
    } else if (rep.after?.outcome === 'HOLD_FOR_REVIEW') {
      statusHtml = `<span class="badge b-amber">Review</span>`;
    }

    const flags = [];
    if (d.stale_evidence) flags.push(`<span class="flag-text coral">Superseded rule</span>`);
    if (d.learning_resolution?.applied_evidence_bulletin_id) {
      flags.push(`<span class="flag-text green">Bulletin ${esc(d.learning_resolution.applied_evidence_bulletin_id)} v${esc(d.learning_resolution.applied_evidence_bulletin_version)}</span>`);
    } else if (d.applied_exception) {
      flags.push(`<span class="flag-text mono">${esc(d.applied_exception.exception_id)} v${esc(d.applied_exception.revision)}</span>`);
    }

    const supplierLabel = req.supplier_name || req.supplier_id || 'Unresolved supplier';
    const skuLot = `${req.sku || 'UNRESOLVED_SKU'} · ${req.lot_code || 'MISSING LOT'}`;

    return `
      <tr class="return-row ${sel ? 'selected' : ''}" tabindex="0" role="button" aria-selected="${sel ? 'true' : 'false'}" data-decision-id="${esc(d.decision_id)}">
        <td>
          <div class="return-row-inner">
            <div class="row-top">
              <span class="row-id">${esc(d.decision_id)}</span>
              <span class="row-badges">${feeHtml}${statusHtml}</span>
            </div>
            <div class="row-sub">
              <span>${esc(supplierLabel)}</span>
            </div>
            <div class="row-meta">${esc(skuLot)}</div>
            ${flags.length ? `<div class="row-flags">${flags.join(' · ')}</div>` : ''}
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

function renderRevisions() {
  const tbody = document.getElementById('revisions-tbody');
  const rows = SNAPSHOT.revisions || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">No exception revisions recorded yet.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(r => {
    let badge = `<span class="badge b-neutral">${esc(r.approval_status)}</span>`;
    if (r.approval_status === 'revoked') badge = `<span class="badge b-coral">✕ Revoked</span>`;
    else if (r.is_superseded) badge = `<span class="badge b-coral">Superseded · Preserved</span>`;
    else if (r.is_expired) badge = `<span class="badge b-neutral">Expired</span>`;
    else if (r.is_latest_approved) badge = `<span class="badge b-green">✓ Active Approved</span>`;
    else if (r.approval_status === 'draft_pending_ops') badge = `<span class="badge b-amber">! Unapproved Draft</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(r.exception_id)} v${esc(r.revision)}</strong><div class="muted" style="font-size:11px">${r.supersedes_revision ? 'supersedes v' + esc(r.supersedes_revision) : 'initial revision'}</div></td>
        <td>${badge}<div class="muted" style="font-size:11.5px;margin-top:4px">${r.promoted ? 'Promoted in Meko' : 'Not promoted'}</div></td>
        <td><div class="mono">${esc(r.supplier_id)} / ${esc(r.sku)}</div><div class="muted" style="font-size:11.5px">${esc(r.supplier_name)}</div></td>
        <td class="mono">${esc((r.lot_scope || []).join(', ') || '—')}</td>
        <td><div>${esc(r.approved_by || 'Pending sign-off')}</div><div class="muted mono" style="font-size:11px">${esc(r.bulletin_ref)} · until ${esc((r.effective_until || '').slice(0, 10))}</div></td>
        <td class="mono muted" style="font-size:11px"><div>sha: ${esc((r.artifact_sha256 || '').slice(0, 14))}…</div><div>mem: ${esc((r.memory_id || '').slice(0, 14))}…</div></td>
      </tr>
    `;
  }).join('');
}

function renderBulletins() {
  const tbody = document.getElementById('bulletins-tbody');
  if (!tbody) return;
  const rows = SNAPSHOT.bulletins || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">No supplier bulletins indexed in Meko KB yet. Use Step 1 above to index v1.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(b => {
    let badge = `<span class="badge b-neutral">Indexed</span>`;
    if (b.is_superseded) badge = `<span class="badge b-coral">Superseded</span>`;
    else if (b.is_expired) badge = `<span class="badge b-neutral">Expired</span>`;
    else if (b.is_future) badge = `<span class="badge b-amber">Future Effective</span>`;
    else if (b.is_latest_governing) badge = `<span class="badge b-green">✓ Active Governing</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(b.bulletin_id)} v${esc(b.version)}</strong><div class="muted" style="font-family:var(--sans);font-size:11.5px">${esc(b.title)}</div></td>
        <td>${badge}</td>
        <td class="mono">${esc(b.supplier_id)} / ${esc(b.sku)}</td>
        <td class="mono muted" style="font-size:11px">${esc((b.document_id || '').slice(0, 18))}…</td>
        <td class="mono muted" style="font-size:11px">${esc((b.artifact_sha256 || '').slice(0, 16))}…</td>
      </tr>
    `;
  }).join('');
}

function renderLearnings() {
  const tbody = document.getElementById('learnings-tbody');
  if (!tbody) return;
  const rows = SNAPSHOT.alias_mappings || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">No governed intake alias learnings published yet. Preview a clause in Step 2 before approving.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(m => {
    let badge = `<span class="badge b-neutral">${esc(m.approval_status)}</span>`;
    if (m.approval_status === 'revoked') badge = `<span class="badge b-coral">✕ Revoked</span>`;
    else if (m.is_superseded) badge = `<span class="badge b-coral">Superseded</span>`;
    else if (m.is_expired) badge = `<span class="badge b-neutral">Expired</span>`;
    else if (m.is_latest_approved) badge = `<span class="badge b-green">✓ Active Promoted Learning</span>`;
    else if (m.approval_status === 'draft_pending_ops') badge = `<span class="badge b-amber">! Draft (Unpromoted)</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(m.mapping_id)} v${esc(m.revision)}</strong></td>
        <td>${badge}<div class="muted" style="font-size:11.5px;margin-top:4px">${m.promoted ? 'In Meko Collective Memory' : 'Not promoted'}</div></td>
        <td><div>"${esc(m.source_phrase)}"</div><div class="muted mono" style="font-size:11px">Warehouses: ${esc((m.warehouse_scope || []).join(', '))}</div></td>
        <td class="mono">${esc(m.canonical_supplier_id)} / ${esc(m.canonical_sku)}</td>
        <td><div class="mono">${esc(m.supplier_evidence_ref)}</div><div class="muted" style="font-size:11.5px">Approved by ${esc(m.approved_by || 'Pending')}</div></td>
        <td class="mono muted" style="font-size:11px">${esc((m.artifact_sha256 || '').slice(0, 16))}…</td>
      </tr>
    `;
  }).join('');
}

function findRevisionMeta(exceptionId, revisionNum) {
  return (SNAPSHOT?.revisions || []).find(r => r.exception_id === exceptionId && Number(r.revision) === Number(revisionNum)) || null;
}

function syncSelectedRow() {
  const rows = document.querySelectorAll('#decisions-tbody tr[data-decision-id]');
  if (!rows.length) {
    renderDecisions();
    return;
  }
  rows.forEach(tr => {
    const sel = tr.dataset.decisionId === SELECTED_DECISION;
    tr.classList.toggle('selected', sel);
    tr.setAttribute('aria-selected', sel ? 'true' : 'false');
  });
}

async function inspectDecision(did) {
  SELECTED_DECISION = did;
  syncSelectedRow();
  document.getElementById('inspector-title').textContent = did;
  const vpill = document.getElementById('inspector-verify');
  vpill.className = 'pill';
  vpill.textContent = 'Verifying SHA-256 artifacts…';
  try {
    const res = await fetch('/api/decision/' + encodeURIComponent(did));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Audit lookup failed');

    vpill.className = data.all_sha256_verified ? 'pill live' : 'pill err';
    vpill.textContent = data.all_sha256_verified
      ? `✓ ${data.verified_artifacts.length} Meko SHA-256 Artifacts Verified`
      : '✕ Integrity Mismatch';

    const orig = data.historical_decisions[0] || {};
    const snapDec = (SNAPSHOT?.decisions || []).find(d => d.decision_id === did) || {};
    const rep = data.replays.length ? data.replays[data.replays.length - 1] : null;
    const isStale = Boolean(
      orig.stale_evidence ||
      snapDec.stale_evidence ||
      (rep && orig.applied_exception && (
        !rep.after?.applied_exception ||
        rep.after.applied_exception.exception_id !== orig.applied_exception.exception_id ||
        Number(rep.after.applied_exception.revision) !== Number(orig.applied_exception.revision)
      ))
    );
    const recState = (SNAPSHOT?.reconciliation_by_decision || {})[did] || null;
    const req = orig.request || {};
    const lres = orig.learning_resolution || null;

    // Lead outcome uses current policy if replayed, otherwise original decision
    const activeState = rep ? rep.after : orig;
    const activeMeta = outcomeMeta(activeState.outcome, activeState.restocking_fee_pct);
    const headline = activeState.outcome === 'HOLD_FOR_REVIEW'
      ? activeMeta.title
      : `${activeMeta.title} · ${activeMeta.feeText}`;

    const leadReason = compactReason(
      rep
        ? (rep.impacted ? rep.after.summary : rep.after.summary || orig.summary)
        : orig.summary
    );

    let replayPillHtml = rep ? deltaBadge(rep.delta_status) : `<span class="badge b-amber"><span aria-hidden="true">◔</span>Awaiting replay</span>`;
    if (recState && recState.reconciliation_state === 'RECONCILED_BY_OPS') {
      replayPillHtml += ` <span class="badge b-green"><span aria-hidden="true">✓</span>Reconciled by Ops</span>`;
    }

    // 1. HERO OUTCOME + ONE-LINE REASON
    let html = `
      <div class="inspector-hero">
        <div class="outcome-row">
          <h3 class="outcome-headline">${esc(headline)}</h3>
          ${replayPillHtml}
        </div>
        <p class="one-line-reason">${esc(leadReason)}</p>
        <div class="context-bar">
          <span><strong>${esc(req.supplier_name || req.supplier_id || 'Unresolved Supplier')}</strong></span>
          <span class="mono">${esc(req.sku || 'UNRESOLVED_SKU')}</span>
          <span class="mono">Lot: ${esc(req.lot_code || 'MISSING')}</span>
          <span class="mono">Qty ${esc(req.quantity ?? '—')}</span>
          <span class="mono">${esc(req.warehouse_code || '—')}</span>
        </div>
        ${req.raw_intake_text ? `<div class="raw-quote"><span class="muted">Raw dock note:</span> "${esc(req.raw_intake_text)}"</div>` : ''}
      </div>
    `;

    // 2. SIDE-BY-SIDE COMPARISON: ORIGINAL DECISION vs UNDER CURRENT POLICY
    const origFeeStr = feeLabelShort(orig.outcome, orig.restocking_fee_pct);
    const origRuleStr = orig.applied_exception
      ? `${orig.applied_exception.exception_id} v${orig.applied_exception.revision}`
      : 'Base policy (no waiver)';

    let feeBannerHtml = '';
    if (rep && rep.impacted) {
      const afterFeeStr = feeLabelShort(rep.after.outcome, rep.after.restocking_fee_pct);
      const deltaPct = rep.restocking_fee_delta_pct || 0;
      const isIncrease = deltaPct > 0 || (orig.outcome === 'APPROVE_EXCEPTION_RETURN' && rep.after.outcome !== 'APPROVE_EXCEPTION_RETURN');
      const bannerTone = isIncrease ? 'coral' : (rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'green' : 'amber');
      const sign = deltaPct > 0 ? '+' : '';
      const deltaText = orig.outcome !== 'HOLD_FOR_REVIEW' && rep.after.outcome !== 'HOLD_FOR_REVIEW'
        ? `${origFeeStr} → ${afterFeeStr} (${sign}${deltaPct}% fee change)`
        : `${origFeeStr} → ${afterFeeStr} (outcome changed)`;
      feeBannerHtml = `
        <div class="fee-delta-banner ${bannerTone}">
          <span class="fee-delta-metric">${esc(deltaText)}</span>
          <span class="muted" style="font-size:12px">Original claim preserved · follow-up flagged</span>
        </div>
      `;
    }

    let currentCardHtml = '';
    if (rep) {
      const afterFeeStr = feeLabelShort(rep.after.outcome, rep.after.restocking_fee_pct);
      const afterTone = rep.impacted
        ? (rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'green' : 'coral')
        : (rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'green' : (rep.after.outcome === 'HOLD_FOR_REVIEW' ? 'amber' : ''));
      const afterRuleStr = rep.after.applied_exception
        ? `${rep.after.applied_exception.exception_id} v${rep.after.applied_exception.revision}`
        : 'Base policy (no waiver)';
      const diff = rep.lot_scope_diff;
      currentCardHtml = `
        <div class="compare-card ${rep.impacted ? 'changed' : ''}">
          <div class="compare-card-head">
            <span class="compare-card-title">Under current policy</span>
            ${deltaBadge(rep.delta_status)}
          </div>
          <div class="fee-big ${afterTone}">${esc(afterFeeStr)}</div>
          <div class="compare-rule">Rule: <span class="mono">${esc(afterRuleStr)}</span></div>
          <div class="compare-summary">${esc(compactReason(rep.after.summary, 200))}</div>
          ${diff && diff.removed_lots?.length ? `<div class="lot-diff-note">v${esc(diff.from_revision)} → v${esc(diff.to_revision)} removed lots: ${esc(diff.removed_lots.join(', '))}</div>` : ''}
          <div class="muted mono" style="font-size:11px;margin-top:auto">Replayed ${esc(formatShortTs(rep.replayed_at))}</div>
        </div>
      `;
    } else {
      currentCardHtml = `
        <div class="compare-card awaiting">
          <div class="compare-card-head">
            <span class="compare-card-title">Under current policy</span>
            <span class="badge b-amber"><span aria-hidden="true">◔</span>Awaiting replay</span>
          </div>
          <div class="fee-big amber">Awaiting replay</div>
          <div class="compare-summary">This return has not been replayed against the latest approved policy and supplier bulletins yet.</div>
          <div style="margin-top:4px">
            <button type="button" class="sm" data-replay-single-did="${esc(did)}">Replay this decision</button>
          </div>
        </div>
      `;
    }

    const origTone = orig.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'green' : (orig.outcome === 'HOLD_FOR_REVIEW' ? 'amber' : '');
    html += `
      <div class="compare-wrap">
        <div class="section-label">Policy Comparison</div>
        ${feeBannerHtml}
        <div class="compare-grid">
          <div class="compare-card">
            <div class="compare-card-head">
              <span class="compare-card-title">Original decision</span>
              ${isStale ? '<span class="badge b-coral">Rule superseded</span>' : '<span class="badge b-neutral">Preserved claim</span>'}
            </div>
            <div class="fee-big ${origTone}">${esc(origFeeStr)}</div>
            <div class="compare-rule">Rule: <span class="mono">${esc(origRuleStr)}</span></div>
            <div class="compare-summary">${esc(compactReason(orig.summary, 200))}</div>
            <div class="muted mono" style="font-size:11px;margin-top:auto">Evaluated ${esc(formatShortTs(orig.evaluated_at))}</div>
          </div>
          ${currentCardHtml}
        </div>
      </div>
    `;

    // 3. SOURCE BULLETIN CLAUSE, SOURCE VERSION & REVIEWER (Directly below comparison)
    if (lres && lres.mode && lres.mode !== 'already_canonical') {
      const hasBulletin = !!lres.applied_evidence_bulletin_id;
      const isSuperseded = lres.reason_code === 'backing_bulletin_superseded';
      const cardTone = lres.resolved ? 'verified' : (isSuperseded ? 'superseded' : 'review');
      const statusBadge = lres.resolved
        ? `<span class="badge b-green"><span aria-hidden="true">✓</span>Verified Backing Bulletin</span>`
        : (isSuperseded
          ? `<span class="badge b-coral"><span aria-hidden="true">✕</span>Backing Bulletin Superseded</span>`
          : `<span class="badge b-amber"><span aria-hidden="true">!</span>Held — Review Required</span>`);
      const clauseText = lres.applied_evidence_clause_excerpt || lres.summary || 'No verified supplier bulletin clause matched this warehouse note.';
      const sourceVersion = hasBulletin
        ? `${lres.applied_evidence_bulletin_id} v${lres.applied_evidence_bulletin_version}`
        : (lres.applied_supplier_evidence_ref || 'None verified');
      const reviewer = lres.applied_approved_by || 'Pending human approval';
      const mappingStr = lres.applied_mapping_id
        ? `${lres.applied_mapping_id} v${lres.applied_mapping_revision}`
        : 'No mapping applied';

      html += `
        <div class="evidence-card ${cardTone}">
          <div class="evidence-head">
            <span class="section-label" style="margin:0">${hasBulletin ? 'Verified Backing Bulletin' : 'Intake Learning Evidence'}</span>
            ${statusBadge}
          </div>
          <blockquote class="evidence-clause">"${esc(clauseText)}"</blockquote>
          <div class="meta-kv">
            <div class="kv-item">
              <span class="kv-k">Source version</span>
              <span class="kv-v mono">${esc(sourceVersion)}</span>
            </div>
            <div class="kv-item">
              <span class="kv-k">Reviewer</span>
              <span class="kv-v mono">${esc(reviewer)}</span>
            </div>
            <div class="kv-item">
              <span class="kv-k">Scoped learning</span>
              <span class="kv-v mono">${esc(mappingStr)}</span>
            </div>
          </div>
        </div>
      `;
    } else if (orig.applied_exception || rep?.after?.applied_exception) {
      const ex = orig.applied_exception || rep.after.applied_exception;
      const revMeta = findRevisionMeta(ex.exception_id, ex.revision);
      const curEx = rep?.after?.applied_exception || null;
      const curMeta = curEx ? findRevisionMeta(curEx.exception_id, curEx.revision) : null;
      const reasonQuote = revMeta?.reason || ex.reason || orig.summary;
      const sourceVer = `${ex.exception_id} v${ex.revision}${ex.bulletin_ref ? ' · ' + ex.bulletin_ref : ''}`;
      const reviewer = revMeta?.approved_by || ex.approved_by || 'Recorded approver';
      html += `
        <div class="evidence-card ${isStale ? 'superseded' : 'verified'}">
          <div class="evidence-head">
            <span class="section-label" style="margin:0">Supplier Exception Source</span>
            ${isStale ? '<span class="badge b-coral">Historical v' + esc(ex.revision) + ' superseded</span>' : '<span class="badge b-green">✓ Approved Policy Source</span>'}
          </div>
          <blockquote class="evidence-clause">"${esc(reasonQuote)}"</blockquote>
          <div class="meta-kv">
            <div class="kv-item">
              <span class="kv-k">Source version</span>
              <span class="kv-v mono">${esc(sourceVer)}</span>
            </div>
            <div class="kv-item">
              <span class="kv-k">Reviewer</span>
              <span class="kv-v mono">${esc(reviewer)}</span>
            </div>
            <div class="kv-item">
              <span class="kv-k">Covered lot scope</span>
              <span class="kv-v mono">${esc((revMeta?.lot_scope || ex.lot_scope || []).join(', ') || '—')}</span>
            </div>
            ${curMeta && curEx.revision !== ex.revision ? `
              <div class="kv-item">
                <span class="kv-k">Current active version</span>
                <span class="kv-v mono">${esc(curEx.exception_id)} v${esc(curEx.revision)} (${esc(curMeta.approved_by || 'ops')})</span>
              </div>
            ` : ''}
          </div>
        </div>
      `;
    }

    // 4. FOLLOW-UP RECONCILIATION (YugabyteDB YSQL + Meko Evidence)
    if (recState && recState.reconciliation_state === 'RECONCILED_BY_OPS') {
      html += `
        <div class="reconcile-card done" id="reconcile-status-box">
          <div class="evidence-head" style="margin-bottom:8px">
            <span class="section-label" style="margin:0">Operator Reconciliation</span>
            <span class="badge b-green"><span aria-hidden="true">✓</span>Reconciled by Ops</span>
          </div>
          <div class="text-2" style="font-size:13px">By <span class="mono">${esc(recState.reconciled_by || 'ops')}</span> — ${esc(recState.reconciliation_note || '')}</div>
        </div>
      `;
    } else if (recState && recState.reconciliation_state === 'OPS_FOLLOWUP_REQUIRED') {
      html += `
        <div class="reconcile-card open" id="reconcile-action-box">
          <div class="evidence-head" style="margin-bottom:10px">
            <span class="section-label" style="margin:0">Open Follow-Up Reconciliation</span>
            <span class="badge b-amber"><span aria-hidden="true">!</span>Action needed</span>
          </div>
          <div class="form-grid">
            <label class="field">Operator <input class="mono-in" id="rec-operator" value="ops-director-priya" /></label>
            <label class="field">Reconciliation Note <input id="rec-note" value="Verified fee delta against preserved v1 and live v2 evidence." /></label>
          </div>
          <div class="actions-row" style="margin-top:10px">
            <button type="button" class="primary sm" id="btn-mark-reconciled" data-reconcile-did="${esc(did)}" data-reconcile-batch="${esc(recState.replay_batch_id)}">Mark Reconciled</button>
          </div>
        </div>
      `;
    }

    // 5. EXPANDABLE TECHNICAL DETAILS (Collapsed by default!)
    const cands = (rep ? rep.after.candidates_evaluated : orig.candidates_evaluated) || [];
    const candRows = cands.length
      ? cands.map(c => `
          <tr>
            <td class="mono"><strong>${esc(c.exception_id)} v${esc(c.revision)}</strong><div class="muted" style="font-size:11px">${esc(c.supplier_id)} · ${esc(c.sku)}</div></td>
            <td class="mono">${c.meko_search_score != null ? esc(c.meko_search_score) : '—'}</td>
            <td>${c.matched ? '<span class="badge b-green">Matched</span>' : `<span class="badge b-neutral">${esc(REJECTION_LABELS[c.rejection_code] || c.rejection_code)}</span>`}</td>
            <td style="font-size:12px" class="text-2">${esc(c.rejection_detail)}</td>
          </tr>
        `).join('')
      : '<tr><td colspan="4" class="muted">No candidate exception rules evaluated.</td></tr>';

    const tracesHtml = (data.multi_agent_traces || []).map(t => {
      const msgs = (t.messages || []).map(m => `
        <div style="margin-top:6px;font-size:12px">
          <div class="text-2"><strong>Output:</strong> ${esc(m.output)}</div>
          <div class="muted"><strong>Reasoning:</strong> ${esc(m.reasoning)}</div>
          <div class="mono muted" style="font-size:11px">message_id=${esc(m.message_id)}</div>
        </div>
      `).join('');
      return `
        <div class="trace-item">
          <div class="trace-meta"><strong>${esc(t.stage)}</strong> · agent=${esc(t.owner_agent_id)} · conv=${esc((t.conversation_id || '').slice(0, 14))}…</div>
          ${msgs || '<div class="muted" style="font-size:12px">(metadata-only conversation)</div>'}
        </div>
      `;
    }).join('');

    const techMetaLines = [];
    if (orig.decision_artifact_sha256) {
      techMetaLines.push(`<div class="kv-item"><span class="kv-k">Original Decision SHA-256</span><span class="kv-v mono">${esc(orig.decision_artifact_sha256)}</span></div>`);
    }
    if (lres?.applied_evidence_document_id) {
      techMetaLines.push(`<div class="kv-item"><span class="kv-k">Meko KB Document ID</span><span class="kv-v mono">${esc(lres.applied_evidence_document_id)}</span></div>`);
    }
    if (lres?.applied_evidence_artifact_sha256) {
      techMetaLines.push(`<div class="kv-item"><span class="kv-k">Bulletin Artifact SHA-256</span><span class="kv-v mono">${esc(lres.applied_evidence_artifact_sha256)}</span></div>`);
    }
    if (lres?.applied_evidence_kb_score != null) {
      techMetaLines.push(`<div class="kv-item"><span class="kv-k">Diagnostic KB Score</span><span class="kv-v mono">${esc(lres.applied_evidence_kb_score)}</span></div>`);
    }
    if (lres?.applied_meko_score != null) {
      techMetaLines.push(`<div class="kv-item"><span class="kv-k">Diagnostic Learning Score</span><span class="kv-v mono">${esc(lres.applied_meko_score)}</span></div>`);
    }
    if (recState?.meko_reconciliation_sha256) {
      techMetaLines.push(`<div class="kv-item"><span class="kv-k">Reconciliation Artifact SHA-256</span><span class="kv-v mono">${esc(recState.meko_reconciliation_sha256)}</span></div>`);
    }

    const artifactsHtml = (data.verified_artifacts || []).map(a => `
      <details class="tech-details" style="margin-top:8px;margin-bottom:0;background:var(--surface)">
        <summary class="mono" style="font-size:12px">✓ ${esc(a.role)} (${esc(a.filename || '')}) · ${esc((a.content_hash || '').slice(0, 18))}…</summary>
        <div class="tech-body">
          <div class="mono muted wrap-any" style="font-size:11px;margin-bottom:6px">sha256: ${esc(a.content_hash || '')}</div>
          <pre>${esc(JSON.stringify(a.payload, null, 2))}</pre>
        </div>
      </details>
    `).join('');

    html += `
      <div class="tech-section">
        <div class="section-label">Technical Details &amp; Cryptographic Proof</div>
        <details class="tech-details">
          <summary>Candidate rules evaluated (${cands.length})</summary>
          <div class="tech-body">
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Rule Revision</th><th>Diagnostic Score</th><th>Policy Decision</th><th>Why</th></tr></thead>
                <tbody>${candRows}</tbody>
              </table>
            </div>
          </div>
        </details>

        <details class="tech-details">
          <summary>Cross-agent Meko traces (${(data.multi_agent_traces || []).length} conversations)</summary>
          <div class="tech-body">${tracesHtml || '<div class="muted">No conversations found.</div>'}</div>
        </details>

        <details class="tech-details">
          <summary>Hashes, retrieval scores &amp; SHA-256 artifacts (${(data.verified_artifacts || []).length} verified)</summary>
          <div class="tech-body">
            ${techMetaLines.length ? `<div class="meta-kv" style="margin-bottom:12px">${techMetaLines.join('')}</div>` : ''}
            ${artifactsHtml}
          </div>
        </details>
      </div>
    `;

    document.getElementById('inspector-body').innerHTML = html;
  } catch (e) {
    vpill.className = 'pill err';
    vpill.textContent = 'Error';
    document.getElementById('inspector-body').innerHTML = `<div class="status-box rejected"><div class="status-box-title">✕ Audit lookup failed</div><div>${esc(e.message)}</div></div>`;
  }
}

async function triggerReplay(decisionIds=null) {
  const btn = document.getElementById('btn-replay');
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = decisionIds ? 'Replaying decision…' : 'Replaying under current policy…';
  try {
    const payload = { reason: 'Operator console live replay against current Meko revisions' };
    if (decisionIds) payload.decision_ids = decisionIds;
    const res = await fetch('/api/replay', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Replay failed');
    showToast(`Replay complete: ${data.total_replayed} checked, ${data.impacted_count} changed (${data.impacted_decision_ids.join(', ') || 'none'}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = prevText;
  }
}

async function triggerReport() {
  const btn = document.getElementById('btn-regen-report');
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Generating report…';
  try {
    const res = await fetch('/api/report', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({}) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Report generation failed');
    document.getElementById('report-meta').textContent = `Report ${data.report_id} · Meko artifact sha256=${data.artifact_sha256} · ${data.summary}`;
    document.getElementById('report-md').textContent = data.markdown;
    switchTab('report');
    showToast(`Audit report ${data.report_id} saved to Meko (${data.artifact_sha256.slice(0, 12)}…).`);
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = prevText;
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
  const btn = document.getElementById('btn-submit-bulletin');
  const banner = document.getElementById('bulletin-status-banner');
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Indexing in Meko KB…';
  banner.className = 'status-box loading';
  banner.innerHTML = `<div class="status-box-title">◔ Indexing ${esc(body.bulletin_id)} v${esc(body.version)} in Meko Knowledge Base…</div><div class="text-2">Waiting for KB indexing completion and binding real document ID to SHA-256 artifact.</div>`;
  try {
    const res = await fetch('/api/bulletins', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to index supplier bulletin');
    const isSup = !!body.supersedes_version;
    banner.className = isSup ? 'status-box hold' : 'status-box verified';
    banner.innerHTML = `
      <div class="status-box-title">${isSup ? '! Activated & Superseded Prior Version' : '✓ Indexed & Activated in Meko KB'}: ${esc(body.bulletin_id)} v${esc(body.version)}</div>
      <div class="mono muted wrap-any" style="font-size:11.5px">KB document_id=${esc(data.document_id || '')} · artifact_sha256=${esc((data.artifact_sha256 || '').slice(0, 20))}…</div>
    `;
    showToast(`Indexed & activated ${body.bulletin_id} v${body.version} in Meko KB.`);
    await loadSnapshot();
  } catch (e) {
    banner.className = 'status-box rejected';
    banner.innerHTML = `<div class="status-box-title">✕ Bulletin Indexing Rejected</div><div>${esc(e.message)}</div>`;
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Index & Activate Bulletin in Meko KB';
  }
}

async function previewEvidence() {
  const form = document.getElementById('learning-form');
  const box = document.getElementById('evidence-preview-box');
  const btn = document.getElementById('btn-preview-evidence');
  const fd = new FormData(form);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Querying Meko KB…';
  box.className = 'status-box loading';
  box.innerHTML = `<div class="status-box-title">◔ Verifying supporting clause in Meko Knowledge Base…</div><div class="text-2">Retrieving chunk from bound KB document and checking verbatim SHA-256 artifact match.</div>`;
  try {
    const res = await fetch('/api/learnings/preview-evidence', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Bulletin verification failed');
    LAST_PREVIEW_STATE = 'verified';
    updateStepper();
    box.className = 'status-box verified';
    box.innerHTML = `
      <div class="status-box-title">✓ Verified Supporting Clause in Meko KB (${esc(data.bulletin_id)} v${esc(data.version)})</div>
      <blockquote class="evidence-clause" style="margin:8px 0 10px">"${esc(data.clause_excerpt)}"</blockquote>
      <div class="mono muted wrap-any" style="font-size:11.5px">KB document_id=${esc(data.document_id)} · artifact_sha256=${esc((data.artifact_sha256 || '').slice(0, 20))}… · diagnostic KB score=${esc(data.diagnostic_kb_score)}</div>
    `;
  } catch (e) {
    LAST_PREVIEW_STATE = 'rejected';
    updateStepper();
    box.className = 'status-box rejected';
    box.innerHTML = `<div class="status-box-title">✕ Evidence Verification Rejected</div><div class="text-2">${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = '2. Preview Supporting Clause in Meko KB';
  }
}

async function submitLearning(ev) {
  ev.preventDefault();
  const btn = document.getElementById('btn-submit-learning');
  const banner = document.getElementById('learning-status-banner');
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Verifying & Promoting…';
  banner.className = 'status-box loading';
  banner.innerHTML = `<div class="status-box-title">◔ Verifying bulletin evidence &amp; publishing learning…</div>`;
  try {
    const res = await fetch('/api/learnings', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to publish learning');
    banner.className = data.promoted ? 'status-box verified' : 'status-box hold';
    banner.innerHTML = `
      <div class="status-box-title">${data.promoted ? '✓ Approved & Promoted to Meko Collective Memory' : '! Recorded (Unpromoted — Holds Returns)'}: ${esc(body.mapping_id)} v${esc(body.revision)}</div>
      <div class="mono muted wrap-any" style="font-size:11.5px">artifact_sha256=${esc((data.artifact_sha256 || '').slice(0, 20))}… · promoted=${esc(data.promoted)}</div>
    `;
    showToast(`Published learning ${body.mapping_id} v${body.revision} to Meko (promoted=${data.promoted}).`);
    await loadSnapshot();
  } catch (e) {
    banner.className = 'status-box rejected';
    banner.innerHTML = `<div class="status-box-title">✕ Learning Approval Rejected</div><div class="text-2">${esc(e.message)}</div>`;
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = '3. Approve & Publish Learning to Meko';
  }
}

async function submitRevision(ev) {
  ev.preventDefault();
  const btn = document.getElementById('btn-submit-rev');
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Writing to Meko…';
  try {
    const res = await fetch('/api/revisions', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to record revision');
    showToast(`Recorded ${body.exception_id} v${body.revision} in Meko (sha256=${data.artifact_sha256.slice(0, 12)}…, promoted=${data.promoted}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Write Revision to Meko';
  }
}

function fillPreset(kind) {
  const rand = Math.floor(10 + Math.random() * 89);
  const presets = {
    covered: ['DEC-RET-LIVE-A' + rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-A', '', 'Covered lot A under active EXC-NB-402'],
    narrowed: ['DEC-RET-LIVE-B' + rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', 'LOT-2026-Q4-B', '', 'Lot B excluded by EXC-NB-402 v2 narrowing'],
    nearmatch: ['DEC-RET-LIVE-NM' + rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-OPEN', 'Open-cage radial ball bearing 4402', 'LOT-2026-Q4-A', '', 'Near-match SKU BRG-4402-OPEN vs SEAL'],
    messy_hold: ['DEC-RET-RAW-HOLD' + rand, '', '', '', '', 'LOT-2026-Q4-A', 'NorthBay 4402 nitrile lip bearing weeping on bench test', 'Raw warehouse slip without canonical IDs'],
    paraphrase: ['DEC-RET-RAW-PARA' + rand, '', '', '', '', 'LOT-2026-Q4-A', 'NB sealed radial ball bearing 4402 rubber-lip cure issue', 'Held-out paraphrase testing promoted Meko learning'],
    missing: ['DEC-RET-LIVE-HOLD' + rand, 'SUP-NORTHBAY', 'NorthBay Precision Components', 'BRG-4402-SEAL', 'Sealed radial ball bearing 4402', '', '', 'Lot barcode torn/missing on carton'],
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
  document.querySelectorAll('#preset-bar .chip').forEach(c => c.classList.toggle('active', c.dataset.preset === kind));
}

async function submitReturn(ev) {
  ev.preventDefault();
  const btn = document.getElementById('btn-submit-return');
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Running Intake + Evaluator Agents…';
  try {
    const res = await fetch('/api/returns', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Return evaluation failed');
    const dec = data.decision;
    showToast(`${dec.decision_id}: ${dec.outcome} (${dec.reason_code})`);
    SELECTED_DECISION = dec.decision_id;
    switchTab('decisions');
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Run Intake Agent → Independent Evaluator';
  }
}

async function submitReconcile(did, batchId) {
  const btn = document.getElementById('btn-mark-reconciled');
  const op = (document.getElementById('rec-operator')?.value || 'ops-director-priya').trim();
  const note = (document.getElementById('rec-note')?.value || 'Reconciled by ops.').trim();
  if (btn) { btn.disabled = true; btn.textContent = 'Recording…'; }
  try {
    const res = await fetch('/api/reconcile', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({decision_id: did, replay_batch_id: batchId, operator: op, note}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Reconciliation failed');
    showToast(`Reconciled ${did} (${data.idempotent_retry ? 'idempotent retry' : 'recorded in YSQL + Meko'}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = 'Mark Reconciled'; }
  }
}

// Delegated event bindings (zero inline JS interpolating stored IDs)
document.getElementById('inspector-body').addEventListener('click', (ev) => {
  const recBtn = ev.target.closest('button[data-reconcile-did]');
  if (recBtn && recBtn.dataset.reconcileDid) {
    submitReconcile(recBtn.dataset.reconcileDid, recBtn.dataset.reconcileBatch || '');
    return;
  }
  const singleReplayBtn = ev.target.closest('button[data-replay-single-did]');
  if (singleReplayBtn && singleReplayBtn.dataset.replaySingleDid) {
    triggerReplay([singleReplayBtn.dataset.replaySingleDid]);
  }
});

document.getElementById('decisions-tbody').addEventListener('click', (ev) => {
  const row = ev.target.closest('tr[data-decision-id]');
  if (row && row.dataset.decisionId) {
    inspectDecision(row.dataset.decisionId);
  }
});

document.getElementById('decisions-tbody').addEventListener('keydown', (ev) => {
  const row = ev.target.closest('tr[data-decision-id]');
  if (!row) return;
  if (ev.key === 'Enter' || ev.key === ' ') {
    ev.preventDefault();
    inspectDecision(row.dataset.decisionId);
  } else if (ev.key === 'ArrowDown') {
    ev.preventDefault();
    const next = row.nextElementSibling;
    if (next && next.dataset.decisionId) {
      next.focus();
      inspectDecision(next.dataset.decisionId);
    }
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault();
    const prev = row.previousElementSibling;
    if (prev && prev.dataset.decisionId) {
      prev.focus();
      inspectDecision(prev.dataset.decisionId);
    }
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

document.getElementById('btn-runtime').addEventListener('click', toggleRuntimeDrawer);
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
