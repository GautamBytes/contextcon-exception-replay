"""Editorial deep ink-blue & warm ivory Operator Console UI template for Exception Replay.

Zero build step, zero external font/CDN requests, pure local assets.
Security invariants preserved:
- Zero inline JS event handlers (`onclick=`, etc.); all interaction uses `data-*` attributes
  with delegated DOM listeners.
- Every rendered dynamic string passes through `esc()`.
- Browser writes use same-origin JSON (`Content-Type: application/json`) against existing APIs.
"""

from __future__ import annotations

UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Exception Replay | Returns Audit Console</title>
<style>
  :root {
    color-scheme: dark;

    /* Deep ink-blue palette */
    --bg: #080d18;
    --surface: #0d1526;
    --surface-soft: #121c31;
    --surface-hover: #16223a;
    --rule: rgba(214, 226, 255, 0.09);
    --rule-strong: rgba(214, 226, 255, 0.16);

    /* Ink typography */
    --ink: #f0f4fc;
    --ink-2: #b9c5dc;
    --ink-muted: #8b9bb6;

    /* Desaturated periwinkle for actions & active focus */
    --action: #5369a8;
    --action-hover: #465b98;
    --action-text: #9db0e5;
    --action-wash: rgba(157, 176, 229, 0.12);
    --action-rule: rgba(157, 176, 229, 0.34);

    /* Muted amber for changed decisions */
    --amber: #e2a94f;
    --amber-wash: rgba(226, 169, 79, 0.11);
    --amber-rule: rgba(226, 169, 79, 0.34);

    /* Restrained semantic states on dark ink */
    --sage: #6cc99b;
    --sage-wash: rgba(108, 201, 155, 0.10);
    --rust: #df7b7b;
    --rust-wash: rgba(223, 123, 123, 0.11);

    /* Warm ivory paper surface for supplier evidence */
    --ivory: #f6f1e6;
    --ivory-superseded: #efe8da;
    --ivory-unavail: #ebe8e1;
    --ivory-rule: #ded3bd;
    --ivory-ink: #1a2130;
    --ivory-ink-2: #3b4456;
    --ivory-muted: #555f73;
    --ivory-hl: #f5df9d;
    --ivory-verified: #1d5e3f;
    --ivory-verified-bg: #dfefe6;
    --ivory-sup: #8b4513;
    --ivory-sup-bg: #f3e0cf;
    --ivory-unavail-ink: #6a3636;
    --ivory-unavail-bg: #eddada;

    /* Typography */
    --sans: "Instrument Sans", "Avenir Next", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    --mono: "SF Mono", ui-monospace, "JetBrains Mono", "IBM Plex Mono", Menlo, Monaco, Consolas, monospace;
    --radius: 8px;
    --radius-sm: 6px;
  }

  *, *::before, *::after { box-sizing: border-box; }

  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--sans);
    font-size: 14.5px;
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
    overflow-x: hidden;
    scrollbar-color: rgba(157, 176, 229, 0.22) transparent;
    scrollbar-width: thin;
  }

  ::-webkit-scrollbar { width: 7px; height: 7px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb {
    background: rgba(157, 176, 229, 0.18);
    border-radius: 999px;
  }
  ::-webkit-scrollbar-thumb:hover { background: rgba(157, 176, 229, 0.30); }

  :focus-visible {
    outline: 2px solid var(--action-text);
    outline-offset: 2px;
  }

  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation: none !important;
      transition: none !important;
      scroll-behavior: auto !important;
    }
  }

  .skip-link {
    position: absolute;
    left: -9999px;
    top: 10px;
    background: var(--action);
    color: #fff;
    padding: 8px 14px;
    border-radius: var(--radius-sm);
    font-weight: 600;
    text-decoration: none;
    z-index: 100;
  }
  .skip-link:focus { left: 16px; }

  .mono { font-family: var(--mono); font-size: 12.5px; }
  .muted { color: var(--ink-muted); }
  .ink-2 { color: var(--ink-2); }
  .hidden { display: none !important; }
  .wrap-any { overflow-wrap: anywhere; word-break: break-word; }

  /* Topbar — clean editorial header */
  .topbar {
    position: sticky;
    top: 0;
    z-index: 30;
    background: rgba(8, 13, 24, 0.94);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--rule);
  }
  .topbar-inner {
    max-width: 1440px;
    margin: 0 auto;
    padding: 0 28px;
    min-height: 56px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 20px;
    flex-wrap: wrap;
  }
  .brand-nav {
    display: flex;
    align-items: center;
    gap: 28px;
    min-width: 0;
    flex-wrap: wrap;
  }
  .brand {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    white-space: nowrap;
  }
  .brand-dot {
    width: 8px;
    height: 8px;
    border-radius: 2px;
    background: var(--action-text);
    display: inline-block;
  }
  .brand h1 {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    letter-spacing: -0.015em;
    color: var(--ink);
  }

  .nav-tabs {
    display: flex;
    align-items: center;
    gap: 2px;
    overflow-x: auto;
    max-width: 100%;
    scrollbar-width: none;
  }
  .nav-tabs::-webkit-scrollbar { display: none; }
  .tab {
    appearance: none;
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    color: var(--ink-muted);
    font-family: var(--sans);
    font-size: 13.5px;
    font-weight: 500;
    padding: 17px 12px 15px;
    cursor: pointer;
    white-space: nowrap;
    transition: color 0.14s ease, border-color 0.14s ease;
  }
  .tab:hover { color: var(--ink); }
  .tab.active {
    color: var(--ink);
    border-bottom-color: var(--action-text);
    font-weight: 600;
  }

  .topbar-actions {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-shrink: 0;
  }

  /* Buttons — desaturated periwinkle primary, quiet hairline secondary */
  button {
    font-family: var(--sans);
    font-size: 13px;
    font-weight: 500;
    line-height: 1.25;
    cursor: pointer;
    padding: 8px 14px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--rule-strong);
    background: var(--surface);
    color: var(--ink);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
  }
  button:hover:not(:disabled) {
    background: var(--surface-hover);
    border-color: rgba(214, 226, 255, 0.26);
  }
  button.primary {
    background: var(--action);
    border-color: transparent;
    color: #ffffff;
    font-weight: 600;
  }
  button.primary:hover:not(:disabled) {
    background: var(--action-hover);
  }
  button.ghost {
    background: transparent;
    border-color: transparent;
    color: var(--ink-2);
  }
  button.ghost:hover:not(:disabled) {
    background: var(--surface-soft);
    color: var(--ink);
  }
  button.link-btn {
    background: transparent;
    border: none;
    padding: 4px 2px;
    color: var(--action-text);
    font-weight: 500;
    border-radius: 4px;
  }
  button.link-btn:hover:not(:disabled) {
    background: transparent;
    color: var(--ink);
    text-decoration: underline;
  }
  button.sm { padding: 6px 11px; font-size: 12.5px; }
  button:disabled { opacity: 0.55; cursor: wait; }

  .dot {
    width: 6px;
    height: 6px;
    border-radius: 999px;
    background: var(--ink-muted);
    display: inline-block;
    flex-shrink: 0;
  }
  .dot.live { background: var(--sage); }
  .dot.err { background: var(--rust); }

  /* Collapsible Runtime Drawer */
  .runtime-drawer {
    background: var(--surface);
    border-bottom: 1px solid var(--rule);
  }
  .runtime-drawer-inner {
    max-width: 1440px;
    margin: 0 auto;
    padding: 10px 28px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: var(--ink-2);
  }
  .runtime-items {
    display: flex;
    align-items: center;
    gap: 18px;
    flex-wrap: wrap;
  }
  .runtime-item {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .runtime-item.live { color: var(--sage); }
  .runtime-item.err { color: var(--rust); }

  /* Main Stage */
  main {
    max-width: 1440px;
    margin: 0 auto;
    padding: 0 28px 56px;
  }

  /* =====================================================
     RETURNS SCREEN — OPEN EDITORIAL SPLIT WORKSPACE
     ===================================================== */
  .returns-shell {
    display: grid;
    grid-template-columns: 332px minmax(0, 1fr);
    min-height: calc(100vh - 57px);
    align-items: start;
  }
  @media (max-width: 1024px) {
    .returns-shell { grid-template-columns: 1fr; }
  }

  /* Left Case Rail (compact, border-light) */
  .case-rail {
    border-right: 1px solid var(--rule);
    padding: 20px 18px 24px 0;
    position: sticky;
    top: 57px;
    max-height: calc(100vh - 57px);
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  @media (max-width: 1024px) {
    .case-rail {
      position: static;
      max-height: none;
      border-right: none;
      border-bottom: 1px solid var(--rule);
      padding: 18px 0 16px;
    }
  }
  .rail-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
  }
  .rail-title {
    margin: 0;
    font-size: 12px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--ink-muted);
  }
  .rail-filters {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-wrap: wrap;
  }
  .chip {
    appearance: none;
    background: transparent;
    border: 1px solid transparent;
    color: var(--ink-muted);
    padding: 4px 8px;
    font-size: 12px;
    font-weight: 500;
    border-radius: 5px;
    cursor: pointer;
  }
  .chip:hover:not(:disabled) {
    background: var(--surface-soft);
    border-color: transparent;
    color: var(--ink);
  }
  .chip.active {
    background: var(--action-wash);
    border-color: var(--action-rule);
    color: var(--ink);
    font-weight: 600;
  }
  .chip .cnt {
    font-family: var(--mono);
    font-size: 11px;
    color: var(--ink-muted);
    margin-left: 3px;
  }
  .chip.active .cnt { color: var(--action-text); }

  .rail-list-wrap {
    overflow-y: auto;
    margin-right: -6px;
    padding-right: 6px;
  }
  @media (max-width: 1024px) {
    .rail-list-wrap { max-height: 280px; }
  }

  .returns-table {
    width: 100%;
    border-collapse: collapse;
  }
  .returns-table td {
    padding: 0;
    border-bottom: 1px solid var(--rule);
  }
  .returns-table tr:last-child td { border-bottom: none; }
  .return-row {
    cursor: pointer;
    transition: background 0.12s ease;
  }
  .return-row:hover { background: rgba(255, 255, 255, 0.025); }
  .return-row.selected { background: var(--surface-soft); }
  .return-row-inner {
    padding: 11px 10px 11px 12px;
    border-left: 2px solid transparent;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  .return-row.selected .return-row-inner {
    border-left-color: var(--action-text);
  }
  .row-top {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
  }
  .row-id {
    font-family: var(--mono);
    font-size: 12.5px;
    font-weight: 600;
    color: var(--ink);
  }
  .row-outcome {
    font-family: var(--mono);
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
  }
  .row-outcome.changed { color: var(--amber); }
  .row-outcome.waived { color: var(--sage); }
  .row-outcome.hold { color: var(--rust); }
  .row-outcome.awaiting { color: var(--action-text); }
  .row-outcome.standard { color: var(--ink-muted); }

  .row-meta {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    font-size: 12.5px;
    color: var(--ink-2);
  }
  .row-meta > span:first-child {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }
  .row-sku {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--ink-muted);
    overflow-wrap: anywhere;
  }
  .row-note {
    font-size: 11.5px;
    color: var(--ink-muted);
    white-space: nowrap;
    flex-shrink: 0;
  }
  .row-note.amber { color: var(--amber); }
  .row-note.sage { color: var(--sage); }

  /* Right Decision Stage — spacious editorial reading layout */
  .decision-stage {
    padding: 28px 0 32px 44px;
    min-width: 0;
  }
  @media (max-width: 1024px) {
    .decision-stage { padding: 24px 0 24px; }
  }

  .fade-in {
    animation: gentleFade 0.16s ease-out;
  }
  @keyframes gentleFade {
    from { opacity: 0.45; transform: translateY(2px); }
    to { opacity: 1; transform: translateY(0); }
  }

  /* Eyebrow metadata above headline */
  .case-eyebrow {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 10px;
    font-size: 12.5px;
    color: var(--ink-muted);
  }
  .case-eyebrow-left {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .case-eyebrow-left .id-strong {
    font-family: var(--mono);
    font-weight: 600;
    color: var(--ink);
  }
  .sep { color: rgba(214, 226, 255, 0.25); }
  .verify-indicator {
    font-family: var(--mono);
    font-size: 12px;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--ink-muted);
  }
  .verify-indicator.ok { color: var(--sage); }
  .verify-indicator.err { color: var(--rust); }

  /* Lead Outcome Headline */
  .lead-headline {
    margin: 0 0 22px;
    font-size: 28px;
    font-weight: 600;
    line-height: 1.2;
    letter-spacing: -0.025em;
    color: var(--ink);
  }
  .lead-headline .em-amber { color: var(--amber); }
  .lead-headline .em-sage { color: var(--sage); }
  .lead-headline .em-rust { color: var(--rust); }

  /* Single Large Before-and-After Comparison Band */
  .comparison-band {
    padding: 22px 0 22px;
    border-top: 1px solid var(--rule);
    border-bottom: 1px solid var(--rule);
    margin-bottom: 26px;
  }
  .comparison-band.is-changed {
    border-top-color: var(--amber-rule);
  }
  .comparison-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(130px, 190px) minmax(0, 1fr);
    gap: 20px;
    align-items: center;
  }
  @media (max-width: 720px) {
    .comparison-row {
      grid-template-columns: 1fr;
      gap: 16px;
    }
  }
  .comp-col {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
  }
  .comp-kicker {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--ink-muted);
  }
  .comp-figure {
    font-size: 42px;
    font-weight: 600;
    line-height: 1.05;
    letter-spacing: -0.03em;
    font-variant-numeric: tabular-nums;
    color: var(--ink);
    margin: 4px 0 2px;
  }
  .comp-figure.amber { color: var(--amber); }
  .comp-figure.sage { color: var(--sage); }
  .comp-figure.rust { color: var(--rust); }
  .comp-figure.muted { color: var(--ink-muted); font-size: 28px; padding: 6px 0; }
  .comp-outcome-sub {
    font-size: 14px;
    font-weight: 500;
    color: var(--ink-2);
  }
  .comp-prov {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--ink-muted);
    margin-top: 2px;
  }

  /* Center Direction Indicator */
  .comp-direction {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
    text-align: center;
  }
  @media (max-width: 720px) {
    .comp-direction {
      flex-direction: row;
      justify-content: flex-start;
      padding: 6px 0;
      border-top: 1px dashed var(--rule);
      border-bottom: 1px dashed var(--rule);
    }
  }
  .dir-track {
    display: flex;
    align-items: center;
    width: 100%;
    gap: 8px;
  }
  @media (max-width: 720px) {
    .dir-track { width: auto; }
  }
  .dir-line {
    flex: 1;
    height: 1px;
    background: var(--rule-strong);
  }
  .dir-track.amber .dir-line { background: var(--amber-rule); }
  .dir-track.sage .dir-line { background: rgba(108, 201, 155, 0.4); }
  .dir-arrow {
    font-family: var(--mono);
    font-size: 18px;
    line-height: 1;
    color: var(--ink-muted);
  }
  .dir-track.amber .dir-arrow { color: var(--amber); }
  .dir-track.sage .dir-arrow { color: var(--sage); }
  .dir-label {
    font-family: var(--mono);
    font-size: 12px;
    font-weight: 600;
    color: var(--ink-muted);
    white-space: nowrap;
  }
  .dir-label.amber { color: var(--amber); }
  .dir-label.sage { color: var(--sage); }
  .dir-label.action { color: var(--action-text); }

  /* Reason Directly Underneath Comparison */
  .comparison-reason {
    margin-top: 20px;
    padding-top: 16px;
    border-top: 1px solid var(--rule);
  }
  .reason-text {
    margin: 0;
    font-size: 15px;
    line-height: 1.55;
    color: var(--ink);
    max-width: 74ch;
  }
  .reason-subline {
    margin-top: 8px;
    display: flex;
    align-items: center;
    gap: 14px;
    flex-wrap: wrap;
    font-family: var(--mono);
    font-size: 12px;
    color: var(--ink-muted);
  }
  .reason-subline .amber-note { color: var(--amber); }
  .raw-slip {
    margin-top: 10px;
    font-size: 13px;
    color: var(--ink-2);
  }
  .raw-slip span { color: var(--ink-muted); }

  /* =====================================================
     WARM IVORY SUPPLIER DOCUMENT SURFACE
     ===================================================== */
  .evidence-doc {
    background: var(--ivory);
    color: var(--ivory-ink);
    border-radius: var(--radius);
    border: 1px solid var(--ivory-rule);
    border-left: 4px solid var(--ivory-verified);
    padding: 22px 26px 18px;
    margin-bottom: 20px;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.28);
  }
  .evidence-doc.superseded {
    background: var(--ivory-superseded);
    border-left-color: var(--ivory-sup);
  }
  .evidence-doc.unavailable {
    background: var(--ivory-unavail);
    border-style: solid;
    border-left: 4px solid var(--ivory-unavail-ink);
  }
  .doc-header {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--ivory-rule);
    margin-bottom: 16px;
  }
  .doc-source-group {
    display: flex;
    align-items: baseline;
    gap: 10px;
    flex-wrap: wrap;
  }
  .doc-kind {
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.09em;
    color: var(--ivory-muted);
  }
  .doc-ref {
    font-family: var(--mono);
    font-size: 13px;
    font-weight: 600;
    color: var(--ivory-ink);
  }
  .doc-stamp {
    font-family: var(--mono);
    font-size: 11.5px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    padding: 3px 9px;
    border-radius: 4px;
    white-space: nowrap;
  }
  .doc-stamp.verified {
    color: var(--ivory-verified);
    background: var(--ivory-verified-bg);
  }
  .doc-stamp.superseded {
    color: var(--ivory-sup);
    background: var(--ivory-sup-bg);
  }
  .doc-stamp.unavailable {
    color: var(--ivory-unavail-ink);
    background: var(--ivory-unavail-bg);
  }

  .doc-passage {
    margin: 0;
    font-size: 16px;
    line-height: 1.65;
    color: var(--ivory-ink);
    max-width: 82ch;
  }
  .doc-hl {
    background: var(--ivory-hl);
    color: #131926;
    padding: 1px 4px;
    border-radius: 3px;
    font-weight: 500;
  }
  .doc-validation-note {
    margin-top: 14px;
    padding-top: 11px;
    border-top: 1px dashed var(--ivory-rule);
    font-size: 13px;
    line-height: 1.5;
    color: var(--ivory-sup);
    font-weight: 500;
  }
  .evidence-doc.unavailable .doc-validation-note {
    color: var(--ivory-unavail-ink);
  }

  .doc-footer {
    margin-top: 16px;
    padding-top: 12px;
    border-top: 1px solid var(--ivory-rule);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: var(--ivory-muted);
  }
  .doc-footer-meta {
    display: flex;
    align-items: center;
    gap: 16px;
    flex-wrap: wrap;
  }
  .doc-footer-meta strong {
    color: var(--ivory-ink);
    font-weight: 600;
  }
  .doc-tech-btn {
    background: transparent;
    border: 1px solid var(--ivory-rule);
    color: var(--ivory-ink);
    font-size: 12px;
    font-weight: 600;
    padding: 5px 10px;
    border-radius: 5px;
  }
  .doc-tech-btn:hover:not(:disabled) {
    background: rgba(26, 33, 48, 0.06);
    border-color: rgba(26, 33, 48, 0.28);
    color: var(--ivory-ink);
  }

  /* Operator Reconciliation Strip (clean, non-boxy) */
  .reconcile-strip {
    padding: 16px 0;
    border-top: 1px solid var(--rule);
    border-bottom: 1px solid var(--rule);
    margin-bottom: 18px;
  }
  .reconcile-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 10px;
  }
  .reconcile-title {
    font-size: 12px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    color: var(--ink-muted);
  }
  .reconcile-status-ok { color: var(--sage); font-weight: 600; font-size: 12.5px; }
  .reconcile-status-open { color: var(--amber); font-weight: 600; font-size: 12.5px; }

  /* Technical Details Drawer (One Action Away) */
  .tech-drawer {
    margin-top: 8px;
    padding-top: 14px;
    border-top: 1px solid var(--rule);
  }
  details.tech-details {
    border-bottom: 1px solid var(--rule);
  }
  details.tech-details > summary {
    list-style: none;
    cursor: pointer;
    padding: 12px 2px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-size: 13.5px;
    font-weight: 500;
    color: var(--ink-2);
    user-select: none;
  }
  details.tech-details > summary::-webkit-details-marker { display: none; }
  details.tech-details > summary:hover { color: var(--ink); }
  details.tech-details > summary::after {
    content: "+";
    font-family: var(--mono);
    font-size: 15px;
    color: var(--ink-muted);
  }
  details.tech-details[open] > summary::after { content: "−"; color: var(--action-text); }
  .tech-body { padding: 4px 0 16px; }

  .trace-item {
    border-left: 2px solid var(--action-rule);
    padding: 6px 0 6px 14px;
    margin-bottom: 12px;
  }
  .trace-item:last-child { margin-bottom: 0; }
  .trace-meta {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--ink-muted);
    margin-bottom: 4px;
    overflow-wrap: anywhere;
  }
  .trace-meta strong { color: var(--ink); }

  .meta-kv {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 12px 20px;
    margin-bottom: 14px;
  }
  .kv-item { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .kv-k {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-muted);
  }
  .kv-v {
    font-size: 12.5px;
    color: var(--ink);
    overflow-wrap: anywhere;
  }

  pre {
    background: #060a13;
    border: 1px solid var(--rule);
    border-radius: var(--radius-sm);
    padding: 14px;
    overflow-x: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.55;
    color: var(--ink-2);
    max-height: 360px;
    margin: 8px 0 0;
  }

  /* Clean Data Tables */
  .table-wrap {
    width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }
  .data-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  .data-table th, .data-table td {
    padding: 10px 12px 10px 0;
    text-align: left;
    border-bottom: 1px solid var(--rule);
    vertical-align: top;
  }
  .data-table th {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-muted);
    white-space: nowrap;
  }
  .data-table tr:last-child td { border-bottom: none; }

  .state-text {
    font-family: var(--mono);
    font-size: 11.5px;
    font-weight: 600;
    white-space: nowrap;
  }
  .state-text.sage { color: var(--sage); }
  .state-text.amber { color: var(--amber); }
  .state-text.rust { color: var(--rust); }
  .state-text.muted { color: var(--ink-muted); }

  /* =====================================================
     EDITORIAL SECONDARY VIEWS (Bulletins, New Return, Report)
     ===================================================== */
  .page-wrap {
    max-width: 1080px;
    padding-top: 28px;
  }
  .page-header {
    display: flex;
    align-items: flex-end;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
    padding-bottom: 20px;
    border-bottom: 1px solid var(--rule);
    margin-bottom: 24px;
  }
  .page-title {
    margin: 0 0 4px;
    font-size: 24px;
    font-weight: 600;
    letter-spacing: -0.02em;
    color: var(--ink);
  }
  .page-sub {
    margin: 0;
    font-size: 14px;
    color: var(--ink-muted);
  }

  /* 3-Step Editorial Progress Rail */
  .step-rail {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 20px;
    padding-bottom: 22px;
    border-bottom: 1px solid var(--rule);
    margin-bottom: 28px;
  }
  @media (max-width: 780px) {
    .step-rail { grid-template-columns: 1fr; gap: 14px; }
  }
  .step-item {
    padding-top: 10px;
    border-top: 2px solid var(--rule);
  }
  .step-item.current { border-top-color: var(--action-text); }
  .step-item.done { border-top-color: var(--sage); }
  .step-eyebrow {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-family: var(--mono);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-muted);
    margin-bottom: 4px;
  }
  .step-item.current .step-eyebrow { color: var(--action-text); }
  .step-item.done .step-eyebrow { color: var(--sage); }
  .step-name {
    font-size: 15px;
    font-weight: 600;
    color: var(--ink);
    margin-bottom: 2px;
  }
  .step-detail {
    font-size: 12.5px;
    color: var(--ink-muted);
  }

  .next-action-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    padding: 12px 16px;
    background: var(--surface);
    border-left: 3px solid var(--action-text);
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    margin-bottom: 28px;
    font-size: 13.5px;
  }
  .next-action-bar strong { color: var(--action-text); font-weight: 600; margin-right: 6px; }

  .editorial-section {
    padding-bottom: 32px;
    margin-bottom: 32px;
    border-bottom: 1px solid var(--rule);
  }
  .editorial-section:last-child { border-bottom: none; margin-bottom: 0; }
  .sec-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 18px;
  }
  .sec-head h2 {
    margin: 0;
    font-size: 17px;
    font-weight: 600;
    letter-spacing: -0.015em;
    color: var(--ink);
  }
  .sec-kicker {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--action-text);
    margin-right: 8px;
  }
  .subsection-label {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--ink-muted);
    margin: 22px 0 10px;
  }

  /* Forms */
  .form-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
  }
  @media (max-width: 560px) {
    .form-grid { grid-template-columns: 1fr; }
  }
  label.field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--ink-2);
    min-width: 0;
  }
  input, select, textarea {
    width: 100%;
    min-width: 0;
    background: var(--surface);
    border: 1px solid var(--rule-strong);
    color: var(--ink);
    border-radius: var(--radius-sm);
    padding: 9px 11px;
    font-family: var(--sans);
    font-size: 13.5px;
    line-height: 1.45;
    transition: border-color 0.14s ease, background 0.14s ease;
  }
  input.mono-in, textarea.mono-in { font-family: var(--mono); font-size: 12.5px; }
  input:hover, select:hover, textarea:hover { border-color: rgba(214, 226, 255, 0.28); }
  input:focus, select:focus, textarea:focus {
    outline: none;
    border-color: var(--action-text);
    box-shadow: 0 0 0 2px rgba(157, 176, 229, 0.2);
  }
  textarea { resize: vertical; }

  details.adv-details {
    margin-top: 14px;
    border-top: 1px solid var(--rule);
    border-bottom: 1px solid var(--rule);
  }
  details.adv-details > summary {
    cursor: pointer;
    padding: 10px 2px;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--ink-muted);
    list-style: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  details.adv-details > summary::-webkit-details-marker { display: none; }
  details.adv-details > summary:hover { color: var(--ink); }
  details.adv-details > summary::after {
    content: "Show";
    font-size: 12px;
    color: var(--action-text);
    font-weight: 500;
  }
  details.adv-details[open] > summary::after { content: "Hide"; }
  .adv-body { padding: 4px 0 16px; }

  .actions-row {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-top: 16px;
  }

  /* Inline status messages */
  .status-line {
    margin-top: 14px;
    padding: 11px 14px;
    border-left: 3px solid var(--action-text);
    background: var(--surface);
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    font-size: 13px;
  }
  .status-line.verified { border-left-color: var(--sage); }
  .status-line.rejected { border-left-color: var(--rust); }
  .status-line.hold { border-left-color: var(--amber); }
  .status-line-title { font-weight: 600; margin-bottom: 3px; }
  .status-line.verified .status-line-title { color: var(--sage); }
  .status-line.rejected .status-line-title { color: var(--rust); }
  .status-line.hold .status-line-title { color: var(--amber); }

  /* Toast */
  .toast {
    position: fixed;
    bottom: 20px;
    right: 20px;
    padding: 12px 16px;
    border-radius: var(--radius);
    background: var(--surface-soft);
    border: 1px solid var(--action-rule);
    color: var(--ink);
    font-size: 13px;
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.55);
    z-index: 60;
    display: none;
    max-width: min(440px, calc(100vw - 32px));
    line-height: 1.45;
  }

  /* Narrow mobile layout (390px) */
  @media (max-width: 640px) {
    .topbar-inner { padding: 10px 16px; gap: 10px; }
    .brand-nav { gap: 10px; width: 100%; justify-content: space-between; }
    .tab { padding: 8px 9px; font-size: 13px; }
    .topbar-actions { width: 100%; justify-content: space-between; }
    .topbar-actions button.primary { flex: 1; }
    .runtime-drawer-inner { padding: 10px 16px; }
    main { padding: 0 16px 44px; }
    .decision-stage { padding: 14px 0 24px; }
    .lead-headline { font-size: 21px; margin-bottom: 12px; }
    .comparison-band { padding: 14px 0; margin-bottom: 16px; }
    .comparison-row { gap: 10px; }
    .comp-figure { font-size: 32px; margin: 2px 0; }
    .comparison-reason { margin-top: 12px; padding-top: 12px; }
    .reason-text { font-size: 14px; }
    .evidence-doc { padding: 15px 16px 13px; }
    .doc-passage { font-size: 14.5px; }
    .page-title { font-size: 21px; }
  }
</style>
</head>
<body>
<a class="skip-link" href="#main-content">Skip to main content</a>

<header class="topbar">
  <div class="topbar-inner">
    <div class="brand-nav">
      <div class="brand">
        <span class="brand-dot" aria-hidden="true"></span>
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
    <div class="runtime-items">
      <span class="runtime-item" id="meko-pill">Connecting to local Meko...</span>
      <span class="runtime-item mono" id="dp-pill">datapack: none</span>
      <span class="runtime-item hidden" id="yb-pill">YugabyteDB YSQL</span>
    </div>
    <div class="actions-row" style="margin-top:0">
      <button type="button" class="ghost sm" id="btn-refresh">Refresh Meko</button>
      <button type="button" class="ghost sm" id="btn-report">Open audit report</button>
    </div>
  </div>
</aside>

<main id="main-content" tabindex="-1">
  <!-- TAB 1: RETURNS (CENTERPIECE) -->
  <section id="tab-decisions" role="tabpanel" aria-label="Returns">
    <div class="returns-shell">
      <aside class="case-rail" aria-label="Return cases">
        <div class="rail-head">
          <h2 class="rail-title">Returns</h2>
          <span class="muted mono" id="decision-count">0 shown</span>
        </div>
        <div class="rail-filters" id="filter-bar" role="group" aria-label="Filter return cases">
          <button type="button" class="chip active" aria-pressed="true" data-filter="ALL">All <span class="cnt" id="cnt-ALL">0</span></button>
          <button type="button" class="chip" aria-pressed="false" data-filter="IMPACTED">Changed <span class="cnt" id="cnt-IMPACTED">0</span></button>
          <button type="button" class="chip" aria-pressed="false" data-filter="HOLD_FOR_REVIEW">Review <span class="cnt" id="cnt-HOLD_FOR_REVIEW">0</span></button>
          <button type="button" class="chip" aria-pressed="false" data-filter="AWAITING_REPLAY">Waiting <span class="cnt" id="cnt-AWAITING_REPLAY">0</span></button>
          <button type="button" class="chip" aria-pressed="false" data-filter="STALE">Superseded <span class="cnt" id="cnt-STALE">0</span></button>
          <button type="button" class="chip" aria-pressed="false" data-filter="APPROVE_EXCEPTION_RETURN">0% <span class="cnt" id="cnt-APPROVE_EXCEPTION_RETURN">0</span></button>
          <button type="button" class="chip" aria-pressed="false" data-filter="STANDARD_POLICY_RETURN">15% <span class="cnt" id="cnt-STANDARD_POLICY_RETURN">0</span></button>
        </div>
        <div class="rail-list-wrap">
          <table class="returns-table" aria-label="Return decisions">
            <tbody id="decisions-tbody"></tbody>
          </table>
        </div>
      </aside>

      <article class="decision-stage" id="inspector-card" aria-live="polite">
        <div class="case-eyebrow">
          <div class="case-eyebrow-left">
            <span class="id-strong" id="inspector-title">Pick a return</span>
            <span id="inspector-context-inline"></span>
          </div>
          <span class="verify-indicator" id="inspector-verify"></span>
        </div>
        <div id="inspector-body">
          <p class="muted">Pick a case on the left to see what changed, why it changed, and the exact supplier bulletin behind it.</p>
        </div>
      </article>
    </div>
  </section>

  <!-- TAB 2: BULLETINS & LEARNING -->
  <section id="tab-revisions" class="hidden" role="tabpanel" aria-label="Bulletins and learning">
    <div class="page-wrap">
      <div class="page-header">
        <div>
          <h2 class="page-title">Bulletins &amp; Shared Learning</h2>
          <p class="page-sub">Upload a supplier bulletin to Meko KB, check that the clause supports your mapping, then approve it for future returns.</p>
        </div>
      </div>

      <div class="step-rail" id="workflow-stepper" aria-label="Bulletin workflow progress">
        <div class="step-item current" id="step-pill-1">
          <div class="step-eyebrow"><span>Step 01</span><span id="step-state-1">Active</span></div>
          <div class="step-name">Add supplier bulletin</div>
          <div class="step-detail" id="step-status-1">Save the original text in Meko KB with a SHA-256 hash.</div>
        </div>
        <div class="step-item" id="step-pill-2">
          <div class="step-eyebrow"><span>Step 02</span><span id="step-state-2">Waiting</span></div>
          <div class="step-name">Check this mapping</div>
          <div class="step-detail" id="step-status-2">Confirm the exact clause in Meko KB before you approve.</div>
        </div>
        <div class="step-item" id="step-pill-3">
          <div class="step-eyebrow"><span>Step 03</span><span id="step-state-3">Waiting</span></div>
          <div class="step-name">Approve mapping</div>
          <div class="step-detail" id="step-status-3">Share the verified mapping across sessions in Meko.</div>
        </div>
      </div>

      <div class="next-action-bar" id="next-action-bar" aria-live="polite">
        <div><strong>Next step</strong> <span id="next-action-text">Start with Step 01. Save Supplier Bulletin v1 to Meko KB first.</span></div>
      </div>

      <!-- STEP 01 -->
      <section class="editorial-section">
        <div class="sec-head">
          <h2><span class="sec-kicker">01</span>Add Supplier Bulletin</h2>
          <div class="actions-row" id="bulletin-preset-bar" style="margin-top:0">
            <button type="button" class="ghost sm" data-bpreset="v1">Load v1 example</button>
            <button type="button" class="ghost sm" data-bpreset="v2">Load v2 update</button>
            <button type="button" class="ghost sm" data-bpreset="prohibited">Load prohibited example</button>
          </div>
        </div>
        <form id="bulletin-form">
          <div class="form-grid">
            <label class="field">Bulletin ID <input class="mono-in" name="bulletin_id" id="bul-id" value="SUP-XREF-NB-4402" required /></label>
            <label class="field">Version <input class="mono-in" name="version" id="bul-ver" type="number" value="1" min="1" required /></label>
            <label class="field">Supplier ID <input class="mono-in" name="supplier_id" id="bul-sup-id" value="SUP-NORTHBAY" required /></label>
            <label class="field">Part SKU <input class="mono-in" name="sku" id="bul-sku" value="BRG-4402-SEAL" required /></label>
          </div>
          <label class="field" style="margin-top:14px">Bulletin title
            <input name="title" id="bul-title" value="NorthBay 4402 Nitrile Lip Cross-Reference v1" required />
          </label>
          <label class="field" style="margin-top:14px">Original supplier bulletin text
            <textarea name="body_text" id="bul-body" rows="3" required># Supplier Bulletin SUP-XREF-NB-4402 v1

NorthBay Precision Components (SUP-NORTHBAY) confirms that warehouse shorthand "NorthBay 4402 nitrile lip bearing" maps strictly to canonical SKU BRG-4402-SEAL (sealed radial ball bearing 4402 with nitrile rubber lip). Open-cage BRG-4402-OPEN is excluded.</textarea>
          </label>
          <details class="adv-details">
            <summary>More bulletin fields (previous version, supplier name, active dates)</summary>
            <div class="adv-body">
              <div class="form-grid">
                <label class="field">Replaces version # <input class="mono-in" name="supersedes_version" id="bul-sup-ver" type="number" value="" placeholder="Leave blank for v1" /></label>
                <label class="field">Supplier name <input name="supplier_name" id="bul-sup-name" value="NorthBay Precision Components" /></label>
                <label class="field">Active from (UTC) <input class="mono-in" name="effective_from" id="bul-from" value="2026-12-01T00:00:00Z" required /></label>
                <label class="field">Active until (UTC) <input class="mono-in" name="effective_until" id="bul-until" value="2027-03-31T23:59:59Z" required /></label>
              </div>
            </div>
          </details>
          <div id="bulletin-status-banner" class="status-line hidden" aria-live="polite"></div>
          <div class="actions-row">
            <button type="submit" id="btn-submit-bulletin" class="primary">Save bulletin to Meko KB</button>
          </div>
        </form>

        <div class="subsection-label">Saved Supplier Bulletins</div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Bulletin &amp; Version</th>
                <th>Status</th>
                <th>Supplier &amp; SKU</th>
                <th>KB Document ID</th>
                <th>Artifact SHA-256</th>
              </tr>
            </thead>
            <tbody id="bulletins-tbody"></tbody>
          </table>
        </div>
      </section>

      <!-- STEP 02 & 03 -->
      <section class="editorial-section">
        <div class="sec-head">
          <h2><span class="sec-kicker">02 · 03</span>Check This Mapping &amp; Approve</h2>
          <span class="muted" style="font-size:12.5px">Mappings only translate dock notes. Policy rules still decide every fee waiver.</span>
        </div>
        <form id="learning-form">
          <div class="form-grid">
            <label class="field">Mapping ID <input class="mono-in" name="mapping_id" value="MAP-NB-4402-WH01" required /></label>
            <label class="field">Bulletin ID <input class="mono-in" name="evidence_bulletin_id" id="learn-bul-id" value="SUP-XREF-NB-4402" required /></label>
            <label class="field">Bulletin version <input class="mono-in" name="evidence_bulletin_version" id="learn-bul-ver" type="number" value="1" min="1" required /></label>
            <label class="field">Approved by <input class="mono-in" name="approved_by" value="ops-director-priya" /></label>
          </div>
          <div class="form-grid" style="margin-top:14px">
            <label class="field">Warehouse wording <input name="source_phrase" value="NorthBay 4402 nitrile lip bearing" required /></label>
            <label class="field">Supplier ID <input class="mono-in" name="canonical_supplier_id" value="SUP-NORTHBAY" required /></label>
            <label class="field">Exact SKU <input class="mono-in" name="canonical_sku" value="BRG-4402-SEAL" required /></label>
          </div>
          <label class="field" style="margin-top:14px">Why you are approving this
            <input name="reason" value="Checked against the supplier bulletin after a dock hold." required />
          </label>
          <details class="adv-details">
            <summary>More scope fields (warehouses, required words, blocked words, aliases, dates)</summary>
            <div class="adv-body">
              <div class="form-grid">
                <label class="field">Revision # <input class="mono-in" name="revision" type="number" value="1" min="1" required /></label>
                <label class="field">Warehouses <input class="mono-in" name="warehouse_scope" value="WH-MIDWEST-01, WH-EAST-02" required /></label>
                <label class="field">Supplier name <input name="canonical_supplier_name" value="NorthBay Precision Components" /></label>
                <label class="field">Status
                  <select name="approval_status">
                    <option value="approved">Approved (share in Meko memory)</option>
                    <option value="draft_pending_ops">Draft (not shared yet, holds returns)</option>
                    <option value="revoked">Revoked (retires older mapping)</option>
                  </select>
                </label>
                <label class="field">Required words <input name="required_qualifiers" value="seal, sealed, nitrile, lip" /></label>
                <label class="field">Blocked words <input name="forbidden_qualifiers" value="open, unsealed, open-cage, shielded" /></label>
                <label class="field">Supplier aliases <input name="supplier_aliases" value="northbay, north bay, nb" /></label>
                <label class="field">Active from (UTC) <input class="mono-in" name="effective_from" value="2026-12-01T00:00:00Z" required /></label>
                <label class="field">Active until (UTC) <input class="mono-in" name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
              </div>
            </div>
          </details>

          <div id="evidence-preview-box" class="hidden" style="margin-top:16px" aria-live="polite"></div>
          <div id="learning-status-banner" class="status-line hidden" aria-live="polite"></div>

          <div class="actions-row">
            <button type="button" id="btn-preview-evidence">Check this mapping</button>
            <button type="submit" class="primary" id="btn-submit-learning">Approve and share mapping</button>
          </div>
        </form>

        <div class="subsection-label">Shared Intake Mappings</div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Mapping &amp; Rev</th>
                <th>Status</th>
                <th>Warehouse Wording &amp; Scope</th>
                <th>Canonical Target</th>
                <th>Bulletin &amp; Reviewer</th>
                <th>Artifact SHA-256</th>
              </tr>
            </thead>
            <tbody id="learnings-tbody"></tbody>
          </table>
        </div>
      </section>

      <!-- POLICY REVISIONS -->
      <section class="editorial-section">
        <div class="sec-head">
          <h2>Supplier Exception Rules</h2>
          <span class="muted" style="font-size:12.5px">Older v1 rules stay locked in Meko so past decisions remain verifiable.</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Rule / Rev</th>
                <th>Status</th>
                <th>Supplier &amp; SKU</th>
                <th>Covered Lots</th>
                <th>Reviewer &amp; Ref</th>
                <th>Meko Hash</th>
              </tr>
            </thead>
            <tbody id="revisions-tbody"></tbody>
          </table>
        </div>

        <details class="adv-details" style="margin-top:22px">
          <summary>Add a human-approved rule update</summary>
          <div class="adv-body">
            <form id="rev-form">
              <div class="form-grid">
                <label class="field">Exception ID <input class="mono-in" name="exception_id" value="EXC-NB-402" required /></label>
                <label class="field">Revision # <input class="mono-in" name="revision" type="number" value="3" min="1" required /></label>
                <label class="field">Replaces rev # <input class="mono-in" name="supersedes_revision" type="number" value="2" /></label>
                <label class="field">Supplier ID <input class="mono-in" name="supplier_id" value="SUP-NORTHBAY" required /></label>
                <label class="field">Supplier name <input name="supplier_name" value="NorthBay Precision Components" required /></label>
                <label class="field">Exact SKU <input class="mono-in" name="sku" value="BRG-4402-SEAL" required /></label>
                <label class="field">Covered lots <input class="mono-in" name="lot_scope" value="LOT-2026-Q4-A, LOT-2026-Q4-B" /></label>
                <label class="field">Status
                  <select name="approval_status">
                    <option value="approved">Approved (share in Meko memory)</option>
                    <option value="draft_pending_ops">Draft (waiting for ops sign-off, holds returns)</option>
                    <option value="revoked">Revoked (retires older rule, no fallback)</option>
                  </select>
                </label>
                <label class="field">Approved by <input class="mono-in" name="approved_by" value="ops-director-priya" /></label>
                <label class="field">Bulletin ref <input class="mono-in" name="bulletin_ref" value="NB-RMA-2026-114-REV3" required /></label>
                <label class="field">Active from (UTC) <input class="mono-in" name="effective_from" value="2026-12-11T00:00:00Z" required /></label>
                <label class="field">Active until (UTC) <input class="mono-in" name="effective_until" value="2027-03-31T23:59:59Z" required /></label>
              </div>
              <label class="field" style="margin-top:12px">Reason
                <input name="reason" value="Supplier lab update adjusting covered lot scope." required />
              </label>
              <div class="actions-row">
                <button type="submit" class="primary" id="btn-submit-rev">Save rule update to Meko</button>
              </div>
            </form>
          </div>
        </details>
      </section>
    </div>
  </section>

  <!-- TAB 3: NEW RETURN -->
  <section id="tab-new-return" class="hidden" role="tabpanel" aria-label="New return">
    <div class="page-wrap">
      <div class="page-header">
        <div>
          <h2 class="page-title">Log a Synthetic Return</h2>
          <p class="page-sub">One Meko agent logs the return (<span class="mono">returns-intake-agent</span>). A separate agent (<span class="mono">returns-evaluator-agent</span>) checks live Meko memory and runs the policy rules.</p>
        </div>
      </div>

      <div class="subsection-label" style="margin-top:0">Try a Scenario</div>
      <div class="rail-filters" id="preset-bar" style="margin-bottom:20px;gap:6px">
        <button type="button" class="chip" data-preset="messy_hold">Messy dock note (hold)</button>
        <button type="button" class="chip" data-preset="paraphrase">Different wording (paraphrase)</button>
        <button type="button" class="chip" data-preset="covered">Covered lot A</button>
        <button type="button" class="chip" data-preset="narrowed">Excluded lot B</button>
        <button type="button" class="chip" data-preset="nearmatch">Near-match SKU</button>
        <button type="button" class="chip" data-preset="missing">Missing lot (hold)</button>
      </div>

      <form id="return-form">
        <div class="form-grid">
          <label class="field">Decision ID <input class="mono-in" name="decision_id" id="ret-did" value="DEC-RET-LIVE-01" required /></label>
          <label class="field">Lot code <input class="mono-in" name="lot_code" id="ret-lot" value="LOT-2026-Q4-B" placeholder="Leave blank to test hold" /></label>
          <label class="field">Warehouse <input class="mono-in" name="warehouse_code" id="ret-wh" value="WH-MIDWEST-01" /></label>
          <label class="field">Quantity <input class="mono-in" name="quantity" type="number" value="10" min="1" required /></label>
        </div>

        <label class="field" style="margin-top:14px">Raw dock slip note
          <input name="raw_intake_text" id="ret-raw" value="" placeholder="Fill this in when Supplier ID and SKU are missing on the slip" />
        </label>

        <div class="form-grid" style="margin-top:14px">
          <label class="field">Supplier ID (blank for raw note) <input class="mono-in" name="supplier_id" id="ret-sup" value="SUP-NORTHBAY" /></label>
          <label class="field">Supplier name <input name="supplier_name" id="ret-sup-name" value="NorthBay Precision Components" /></label>
          <label class="field">SKU (blank for raw note) <input class="mono-in" name="sku" id="ret-sku" value="BRG-4402-SEAL" /></label>
          <label class="field">Part description <input name="part_description" id="ret-desc" value="Sealed radial ball bearing 4402 (nitrile lip)" /></label>
        </div>

        <label class="field" style="margin-top:14px">Intake notes
          <input name="intake_notes" id="ret-notes" value="Console test submission against current live Meko rules." />
        </label>

        <div class="actions-row">
          <button type="submit" class="primary" id="btn-submit-return">Run intake and check policy</button>
        </div>
      </form>
    </div>
  </section>

  <!-- TAB 4: AUDIT REPORT -->
  <section id="tab-report" class="hidden" role="tabpanel" aria-label="Audit report">
    <div class="page-wrap">
      <div class="page-header">
        <div>
          <h2 class="page-title">Audit Report</h2>
          <p class="page-sub">Built from live Meko cross-agent traces and saved as a tamper-evident SHA-256 artifact.</p>
        </div>
        <button type="button" class="primary" id="btn-regen-report">Refresh and save report</button>
      </div>
      <div id="report-meta" class="muted mono wrap-any" style="margin-bottom:14px"></div>
      <pre id="report-md" style="max-height:660px;white-space:pre-wrap">Click "Refresh and save report" to build the report from live Meko traces.</pre>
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
  t.style.borderColor = isErr ? 'rgba(223,123,123,0.45)' : 'var(--action-rule)';
  t.style.display = 'block';
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => { t.style.display = 'none'; }, 4500);
}

function formatShortTs(iso) {
  if (!iso) return 'Not recorded';
  const s = String(iso).trim();
  return s.length >= 16 ? s.slice(0, 16).replace('T', ' ') + ' UTC' : s;
}

function feeFigure(outcome, feePct) {
  if (outcome === 'HOLD_FOR_REVIEW') return 'Hold';
  if (feePct != null) return `${feePct}%`;
  if (outcome === 'APPROVE_EXCEPTION_RETURN') return '0%';
  if (outcome === 'STANDARD_POLICY_RETURN') return '15%';
  return '-';
}

function outcomeShortLabel(outcome, changed=false) {
  if (outcome === 'APPROVE_EXCEPTION_RETURN') return changed ? '0% fee waiver now applies' : '0% fee waiver';
  if (outcome === 'STANDARD_POLICY_RETURN') return changed ? '15% fee now applies' : 'Standard 15% policy';
  if (outcome === 'HOLD_FOR_REVIEW') return 'Needs human review';
  return outcome || 'Unknown';
}

function highlightPassage(rawText, phrases) {
  const text = String(rawText || '');
  const cleanPhrases = (phrases || [])
    .map(p => String(p || '').trim())
    .filter(p => p.length >= 4);
  if (!cleanPhrases.length) return esc(text);

  const lower = text.toLowerCase();
  const spans = [];
  for (const ph of cleanPhrases) {
    if (spans.length >= 2) break;
    const idx = lower.indexOf(ph.toLowerCase());
    if (idx === -1) continue;
    const end = idx + ph.length;
    const overlaps = spans.some(([s, e]) => idx < e && end > s);
    if (!overlaps) spans.push([idx, end]);
  }
  if (!spans.length) return esc(text);
  spans.sort((a, b) => a[0] - b[0]);

  let out = '';
  let cursor = 0;
  for (const [s, e] of spans) {
    out += esc(text.slice(cursor, s));
    out += `<mark class="doc-hl">${esc(text.slice(s, e))}</mark>`;
    cursor = e;
  }
  out += esc(text.slice(cursor));
  return out;
}

function buildLeadHeadline(orig, rep) {
  if (rep && rep.impacted) {
    const bOut = orig.outcome;
    const aOut = rep.after.outcome;
    if (bOut !== 'HOLD_FOR_REVIEW' && aOut !== 'HOLD_FOR_REVIEW') {
      const bf = orig.restocking_fee_pct ?? (bOut === 'APPROVE_EXCEPTION_RETURN' ? 0 : 15);
      const af = rep.after.restocking_fee_pct ?? (aOut === 'APPROVE_EXCEPTION_RETURN' ? 0 : 15);
      return `Restocking fee changed from <span class="em-amber">${esc(bf)}% to ${esc(af)}%</span>`;
    }
    if (aOut === 'HOLD_FOR_REVIEW') {
      return `Decision changed. <span class="em-amber">Needs human review.</span>`;
    }
    if (bOut === 'HOLD_FOR_REVIEW' && aOut === 'APPROVE_EXCEPTION_RETURN') {
      return `Cleared from review. <span class="em-sage">${esc(rep.after.restocking_fee_pct ?? 0)}% waiver applies.</span>`;
    }
    return `Outcome changed. <span class="em-amber">${esc(outcomeShortLabel(aOut, true))}.</span>`;
  }
  if (!rep) {
    if (orig.outcome === 'APPROVE_EXCEPTION_RETURN') {
      return `<span class="em-sage">${esc(orig.restocking_fee_pct ?? 0)}% fee waiver saved.</span> Waiting for replay.`;
    }
    if (orig.outcome === 'HOLD_FOR_REVIEW') {
      return `<span class="em-rust">Needs human review.</span> Waiting for replay.`;
    }
    return `${esc(orig.restocking_fee_pct ?? 15)}% fee saved. Waiting for replay.`;
  }
  const cur = rep.after;
  if (cur.outcome === 'APPROVE_EXCEPTION_RETURN') {
    return `<span class="em-sage">${esc(cur.restocking_fee_pct ?? 0)}% fee waiver</span> still applies`;
  }
  if (cur.outcome === 'HOLD_FOR_REVIEW') {
    return `<span class="em-rust">Needs human review.</span> Waiver blocked.`;
  }
  return `${esc(cur.restocking_fee_pct ?? 15)}% fee now applies`;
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
  const p2 = document.getElementById('step-pill-2');
  const p3 = document.getElementById('step-pill-3');
  const st1 = document.getElementById('step-state-1');
  const st2 = document.getElementById('step-state-2');
  const st3 = document.getElementById('step-state-3');
  const d1 = document.getElementById('step-status-1');
  const d2 = document.getElementById('step-status-2');
  const d3 = document.getElementById('step-status-3');
  const nextTxt = document.getElementById('next-action-text');

  if (activeBul) {
    p1.className = 'step-item done';
    st1.textContent = 'Done';
    d1.textContent = `${activeBul.bulletin_id} v${activeBul.version} is live` + (supersededBul ? ` (v${supersededBul.version} replaced)` : '');
  } else {
    p1.className = 'step-item current';
    st1.textContent = 'Current';
    d1.textContent = 'No supplier bulletin saved yet.';
  }

  if (LAST_PREVIEW_STATE === 'verified') {
    p2.className = 'step-item done';
    st2.textContent = 'Verified';
    d2.textContent = 'Clause matched the Meko KB document and SHA-256 hash.';
  } else if (activeBul) {
    p2.className = 'step-item current';
    st2.textContent = LAST_PREVIEW_STATE === 'rejected' ? 'Blocked' : 'Current';
    d2.textContent = LAST_PREVIEW_STATE === 'rejected'
      ? 'Last check failed. Update the bulletin ID, version, or wording.'
      : 'Check the supporting clause in Meko KB before you approve.';
  } else {
    p2.className = 'step-item';
    st2.textContent = 'Waiting';
    d2.textContent = 'Save a supplier bulletin in Step 01 first.';
  }

  if (activeLearn.length) {
    p3.className = 'step-item done';
    st3.textContent = 'Shared';
    d3.textContent = `${activeLearn.length} approved mapping${activeLearn.length === 1 ? '' : 's'} shared in Meko.`;
  } else if (LAST_PREVIEW_STATE === 'verified') {
    p3.className = 'step-item current';
    st3.textContent = 'Current';
    d3.textContent = 'Ready to approve and share across sessions.';
  } else {
    p3.className = 'step-item';
    st3.textContent = 'Waiting';
    d3.textContent = 'Approve after Step 02 confirms the clause.';
  }

  if (!activeBul) {
    nextTxt.textContent = 'Start with Step 01. Save Supplier Bulletin v1 to Meko KB first.';
  } else if (LAST_PREVIEW_STATE !== 'verified' && !activeLearn.length) {
    nextTxt.textContent = `Next, click "Check this mapping" in Step 02 to verify ${activeBul.bulletin_id} v${activeBul.version}.`;
  } else if (!activeLearn.length) {
    nextTxt.textContent = 'Clause verified. Click "Approve and share mapping" in Step 03 so future sessions can use it.';
  } else {
    nextTxt.textContent = `Mapping ${activeLearn[0].mapping_id} v${activeLearn[0].revision} is live. Try a differently worded return in New Return, or upload v2 to test supersession.`;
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
    pill.className = 'runtime-item live';
    pill.textContent = `● Meko ${data.meko_server?.version || ''} · PID ${st.pid || '?'} · ${(store.used_bytes || 0).toLocaleString()} B`;
    document.getElementById('dp-pill').textContent = `datapack: ${data.datapack_name} (${(data.datapack_id || '').slice(0, 8)})`;
    const ybPill = document.getElementById('yb-pill');
    if (data.yugabyte_index && data.yugabyte_index.enabled) {
      ybPill.className = 'runtime-item live';
      ybPill.textContent = `● YugabyteDB YSQL :${data.yugabyte_index.port} · ${data.yugabyte_index.decisions_indexed} indexed · ${data.yugabyte_index.ops_followup_open} follow-up`;
      rlbl.textContent = 'Meko · YSQL';
    } else {
      ybPill.className = 'runtime-item hidden';
      rlbl.textContent = 'Meko Live';
    }
    rdot.className = 'dot live';

    renderCounts();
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
    pill.className = 'runtime-item err';
    pill.textContent = `✕ Meko Dependency Failed (Fail-Closed)`;
    rdot.className = 'dot err';
    rlbl.textContent = 'Disconnected';
    showToast(e.message, true);
  }
}

function renderCounts() {
  const decisions = SNAPSHOT.decisions || [];
  const replays = SNAPSHOT.latest_replay_by_decision || {};
  const setCnt = (id, n) => { const el = document.getElementById(id); if (el) el.textContent = String(n); };
  setCnt('cnt-ALL', decisions.length);
  setCnt('cnt-IMPACTED', decisions.filter(d => replays[d.decision_id]?.delta_status === 'IMPACTED_OUTCOME_CHANGED').length);
  setCnt('cnt-HOLD_FOR_REVIEW', decisions.filter(d => d.outcome === 'HOLD_FOR_REVIEW').length);
  setCnt('cnt-AWAITING_REPLAY', decisions.filter(d => !replays[d.decision_id]).length);
  setCnt('cnt-STALE', decisions.filter(d => !!d.stale_evidence).length);
  setCnt('cnt-APPROVE_EXCEPTION_RETURN', decisions.filter(d => d.outcome === 'APPROVE_EXCEPTION_RETURN').length);
  setCnt('cnt-STANDARD_POLICY_RETURN', decisions.filter(d => d.outcome === 'STANDARD_POLICY_RETURN').length);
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
    tbody.innerHTML = `<tr><td style="padding:18px 8px" class="muted">No cases match this filter.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows.map(d => {
    const req = d.request || {};
    const rep = replays[d.decision_id] || null;
    const rec = recs[d.decision_id] || null;
    const sel = SELECTED_DECISION === d.decision_id;

    const bf = feeFigure(d.outcome, d.restocking_fee_pct);
    let outcomeStr = bf;
    let outcomeCls = 'standard';
    if (!rep) {
      outcomeStr = d.outcome === 'HOLD_FOR_REVIEW' ? 'Hold' : bf;
      outcomeCls = d.outcome === 'HOLD_FOR_REVIEW' ? 'hold' : (d.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'waived' : 'standard');
    } else if (rep.impacted) {
      const af = feeFigure(rep.after.outcome, rep.after.restocking_fee_pct);
      outcomeStr = `${bf} → ${af}`;
      outcomeCls = 'changed';
    } else if (rep.after.outcome === 'APPROVE_EXCEPTION_RETURN') {
      outcomeStr = bf;
      outcomeCls = 'waived';
    } else if (rep.after.outcome === 'HOLD_FOR_REVIEW') {
      outcomeStr = 'Hold';
      outcomeCls = 'hold';
    }

    let noteHtml = '';
    if (!rep) {
      noteHtml = `<span class="row-note">Waiting for replay</span>`;
    } else if (rec && rec.reconciliation_state === 'RECONCILED_BY_OPS') {
      noteHtml = `<span class="row-note sage">Reconciled</span>`;
    } else if (rep.impacted) {
      noteHtml = `<span class="row-note amber">Needs follow-up</span>`;
    } else if (d.learning_resolution?.applied_evidence_bulletin_id) {
      noteHtml = `<span class="row-note sage">Verified bulletin</span>`;
    } else if (d.stale_evidence) {
      noteHtml = `<span class="row-note">v1 superseded</span>`;
    }

    const supplierLabel = req.supplier_name || req.supplier_id || 'Unresolved supplier';
    const skuLot = `${req.sku || 'UNRESOLVED'} · ${req.lot_code || 'NO LOT'}`;

    return `
      <tr class="return-row ${sel ? 'selected' : ''}" tabindex="0" role="button" aria-selected="${sel ? 'true' : 'false'}" data-decision-id="${esc(d.decision_id)}">
        <td>
          <div class="return-row-inner">
            <div class="row-top">
              <span class="row-id">${esc(d.decision_id)}</span>
              <span class="row-outcome ${outcomeCls}">${esc(outcomeStr)}</span>
            </div>
            <div class="row-meta">
              <span>${esc(supplierLabel)}</span>
              ${noteHtml}
            </div>
            <div class="row-sku">${esc(skuLot)}</div>
          </div>
        </td>
      </tr>
    `;
  }).join('');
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

function findRevisionMeta(exceptionId, revisionNum) {
  return (SNAPSHOT?.revisions || []).find(r => r.exception_id === exceptionId && Number(r.revision) === Number(revisionNum)) || null;
}

function findLatestRevisionFor(exceptionId) {
  const matches = (SNAPSHOT?.revisions || []).filter(r => r.exception_id === exceptionId);
  return matches.find(r => r.is_latest_approved) || matches[matches.length - 1] || null;
}

function buildEvidenceDocumentHtml(orig, rep, isStale, req, lres, data) {
  const repLres = rep?.after?.learning_resolution || null;
  const activeLres = (repLres && repLres.mode && repLres.mode !== 'already_canonical') ? repLres : lres;
  const hasLearning = Boolean(activeLres && activeLres.mode && activeLres.mode !== 'already_canonical');
  const techBtn = `<button type="button" class="doc-tech-btn" id="btn-toggle-tech" aria-expanded="false" aria-controls="tech-drawer">Technical details ▾</button>`;
  const viewBulBtn = `<button type="button" class="doc-tech-btn" data-open-tab="revisions">View supplier bulletin</button>`;

  // 1. Bulletin-backed learning evidence (verified, superseded during replay/eval, or unresolved)
  if (hasLearning) {
    const origBulId = lres?.applied_evidence_bulletin_id || repLres?.applied_evidence_bulletin_id;
    const origBulVer = lres?.applied_evidence_bulletin_version || repLres?.applied_evidence_bulletin_version;
    const origClause = lres?.applied_evidence_clause_excerpt || repLres?.applied_evidence_clause_excerpt;
    const liveBul = origBulId
      ? (SNAPSHOT?.bulletins || []).find(b => b.bulletin_id === origBulId && Number(b.version) === Number(origBulVer))
      : null;
    const repReason = rep?.after?.reason_code || '';
    const replayFailedClause = Boolean(
      rep && (
        repReason.includes('bulletin') ||
        repReason.includes('learning') ||
        repReason.includes('alias') ||
        (lres?.resolved && rep.after?.outcome === 'HOLD_FOR_REVIEW')
      )
    );
    const isSuperseded = Boolean(
      activeLres.reason_code === 'backing_bulletin_superseded' ||
      repReason === 'backing_bulletin_superseded' ||
      liveBul?.is_superseded
    );
    const isVerified = Boolean(activeLres.resolved && origBulId && !isSuperseded && !replayFailedClause);

    if (origBulId && origClause) {
      const docCls = isVerified ? '' : (isSuperseded ? 'superseded' : 'unavailable');
      const stampCls = isVerified ? 'verified' : (isSuperseded ? 'superseded' : 'unavailable');
      const stampLabel = isVerified ? 'Verified' : (isSuperseded ? 'Superseded' : 'Missing evidence');
      const highlighted = highlightPassage(origClause, [
        req.sku || lres?.resolved_sku || activeLres.resolved_sku,
        'NorthBay 4402 nitrile lip bearing',
        activeLres.raw_phrase,
      ]);
      let validationNote = '';
      if (replayFailedClause || isSuperseded) {
        const failReason = (replayFailedClause ? rep?.after?.summary : null)
          || activeLres.summary
          || 'A newer bulletin version replaced this one.';
        validationNote = `<div class="doc-validation-note">Replay could not verify this clause under current policy: ${esc(failReason)}</div>`;
      }
      return `
        <section class="evidence-doc ${docCls}" aria-label="Supplier bulletin evidence">
          <div class="doc-header">
            <div class="doc-source-group">
              <span class="doc-kind">Supplier Bulletin Clause</span>
              <span class="doc-ref">${esc(origBulId)} v${esc(origBulVer)}</span>
            </div>
            <span class="doc-stamp ${stampCls}">${esc(stampLabel)}</span>
          </div>
          <p class="doc-passage">"${highlighted}"</p>
          ${validationNote}
          <div class="doc-footer">
            <div class="doc-footer-meta">
              <span>Approved by <strong>${esc(lres?.applied_approved_by || activeLres.applied_approved_by || 'ops')}</strong></span>
              <span>Mapping <strong class="mono">${esc(lres?.applied_mapping_id || activeLres.applied_mapping_id || 'None')} v${esc(lres?.applied_mapping_revision || activeLres.applied_mapping_revision || '')}</strong></span>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">${viewBulBtn}${techBtn}</div>
          </div>
        </section>
      `;
    }

    // Unresolved messy intake: missing or unvalidated evidence
    return `
      <section class="evidence-doc unavailable" aria-label="Missing supplier evidence">
        <div class="doc-header">
          <div class="doc-source-group">
            <span class="doc-kind">Supplier Evidence</span>
            <span class="doc-ref">No verified bulletin clause yet</span>
          </div>
          <span class="doc-stamp unavailable">Missing evidence</span>
        </div>
        <p class="doc-passage">${esc(activeLres.summary || 'No active supplier bulletin supports mapping this dock note yet.')}</p>
        <div class="doc-validation-note">Next step: open Bulletins &amp; Learning to save a supplier bulletin and check this mapping before clearing the hold.</div>
        <div class="doc-footer">
          <div class="doc-footer-meta">
            <span>Dock note <strong>"${esc(activeLres.raw_phrase || req.raw_intake_text || '')}"</strong></span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">${viewBulBtn}${techBtn}</div>
        </div>
      </section>
    `;
  }

  // 2. Supplier exception revision applied (historical or current)
  const ex = orig.applied_exception || rep?.after?.applied_exception || null;
  if (ex) {
    const revMeta = findRevisionMeta(ex.exception_id, ex.revision);
    const latestMeta = findLatestRevisionFor(ex.exception_id);
    const passageRaw = revMeta?.reason || ex.reason || orig.summary || 'Approved supplier exception bulletin on record.';
    const highlighted = highlightPassage(passageRaw, [
      'lots A, B, and C',
      'LOT-2026-Q4-A',
      'LOT-2026-Q4-B',
      'LOT-2026-Q4-C',
      req.sku,
      'seal elastomer cure defect',
    ]);
    const docCls = isStale ? 'superseded' : '';
    const stampCls = isStale ? 'superseded' : 'verified';
    const stampLabel = isStale ? 'Superseded' : 'Verified';
    let validationNote = '';
    if (isStale) {
      const nextVer = latestMeta && Number(latestMeta.revision) !== Number(ex.revision)
        ? `${latestMeta.exception_id} v${latestMeta.revision} (lots: ${(latestMeta.lot_scope || []).join(', ') || 'none'})`
        : 'a newer revision';
      validationNote = `<div class="doc-validation-note">Original ${esc(ex.exception_id)} v${esc(ex.revision)} stays locked for audit, but ${esc(nextVer)} replaced it.</div>`;
    }
    const sourceRef = `${ex.exception_id} v${ex.revision}` + (revMeta?.bulletin_ref || ex.bulletin_ref ? ` · ${revMeta?.bulletin_ref || ex.bulletin_ref}` : '');
    return `
      <section class="evidence-doc ${docCls}" aria-label="Supplier exception record">
        <div class="doc-header">
          <div class="doc-source-group">
            <span class="doc-kind">Supplier Exception Bulletin</span>
            <span class="doc-ref">${esc(sourceRef)}</span>
          </div>
          <span class="doc-stamp ${stampCls}">${esc(stampLabel)}</span>
        </div>
        <p class="doc-passage">"${highlighted}"</p>
        ${validationNote}
        <div class="doc-footer">
          <div class="doc-footer-meta">
            <span>Approved by <strong>${esc(revMeta?.approved_by || ex.approved_by || 'Recorded approver')}</strong></span>
            <span>Covered lots <strong class="mono">${esc((revMeta?.lot_scope || ex.lot_scope || []).join(', ') || 'None')}</strong></span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">${viewBulBtn}${techBtn}</div>
        </div>
      </section>
    `;
  }

  // 3. No governing exception or bulletin (near-match, unrelated supplier, missing/ambiguous lot, draft, expired)
  const activeState = rep ? rep.after : orig;
  const cands = activeState.candidates_evaluated || [];
  const topCand = cands[0] || null;
  const whyText = activeState.summary || orig.summary || 'No approved supplier exception covers this return.';
  const candNote = topCand
    ? `Closest rule ${topCand.exception_id} v${topCand.revision} did not apply (${REJECTION_LABELS[topCand.rejection_code] || topCand.rejection_code}): ${topCand.rejection_detail}`
    : `Checked against active policy rules (${activeState.reason_code || orig.reason_code || 'no_matching_exception'}).`;
  return `
    <section class="evidence-doc unavailable" aria-label="Missing supplier evidence">
      <div class="doc-header">
        <div class="doc-source-group">
          <span class="doc-kind">Supplier Evidence</span>
          <span class="doc-ref">No matching approved bulletin</span>
        </div>
        <span class="doc-stamp unavailable">Missing evidence</span>
      </div>
      <p class="doc-passage">${esc(whyText)}</p>
      <div class="doc-validation-note">${esc(candNote)}</div>
      <div class="doc-footer">
        <div class="doc-footer-meta">
          <span>Result <strong>${esc(outcomeShortLabel(activeState.outcome))}</strong></span>
          <span>Meko artifacts <strong class="mono">${esc((data.verified_artifacts || []).length)} verified</strong></span>
        </div>
        ${techBtn}
      </div>
    </section>
  `;
}

async function inspectDecision(did) {
  SELECTED_DECISION = did;
  syncSelectedRow();
  document.getElementById('inspector-title').textContent = did;
  const vpill = document.getElementById('inspector-verify');
  vpill.className = 'verify-indicator';
  vpill.textContent = 'Verifying SHA-256…';
  try {
    const res = await fetch('/api/decision/' + encodeURIComponent(did));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Audit lookup failed');

    vpill.className = data.all_sha256_verified ? 'verify-indicator ok' : 'verify-indicator err';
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

    // Inline eyebrow context
    const ctxParts = [
      esc(req.supplier_name || req.supplier_id || 'Unresolved supplier'),
      `<span class="mono">${esc(req.sku || 'UNRESOLVED_SKU')}</span>`,
      `<span class="mono">${esc(req.lot_code || 'MISSING LOT')}</span>`,
      `<span class="mono">Qty ${esc(req.quantity ?? '0')}</span>`,
    ];
    document.getElementById('inspector-context-inline').innerHTML = ctxParts.join(' <span class="sep">·</span> ');

    // Lead outcome headline
    const headlineHtml = buildLeadHeadline(orig, rep);

    // Original decision column
    const origFig = feeFigure(orig.outcome, orig.restocking_fee_pct);
    const origFigCls = orig.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'sage' : (orig.outcome === 'HOLD_FOR_REVIEW' ? 'rust' : '');
    const origRule = orig.applied_exception
      ? `${orig.applied_exception.exception_id} v${orig.applied_exception.revision}`
      : 'Base policy';

    // Current policy column & center direction
    let curFig = 'Waiting';
    let curFigCls = 'muted';
    let curSub = 'Waiting for replay';
    let curProv = 'Not checked against current rules yet';
    let dirCls = '';
    let dirLabelCls = 'action';
    let dirText = 'Waiting for replay';
    let dirExtra = `<button type="button" class="link-btn sm" data-replay-single-did="${esc(did)}">Replay this case</button>`;

    if (rep) {
      dirExtra = '';
      curFig = feeFigure(rep.after.outcome, rep.after.restocking_fee_pct);
      curSub = outcomeShortLabel(rep.after.outcome, Boolean(rep.impacted));
      const curRule = rep.after.applied_exception
        ? `${rep.after.applied_exception.exception_id} v${rep.after.applied_exception.revision}`
        : 'Base policy';
      curProv = `${curRule} · ${formatShortTs(rep.replayed_at)}`;

      if (rep.impacted) {
        const delta = rep.restocking_fee_delta_pct || 0;
        const sign = delta > 0 ? '+' : '';
        curFigCls = rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'sage' : 'amber';
        dirCls = rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'sage' : 'amber';
        dirLabelCls = dirCls;
        dirText = (orig.outcome !== 'HOLD_FOR_REVIEW' && rep.after.outcome !== 'HOLD_FOR_REVIEW')
          ? `${sign}${delta}% fee`
          : 'Outcome changed';
      } else {
        curFigCls = rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'sage' : (rep.after.outcome === 'HOLD_FOR_REVIEW' ? 'rust' : '');
        dirCls = rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'sage' : '';
        dirLabelCls = dirCls;
        dirText = rep.after.outcome === 'APPROVE_EXCEPTION_RETURN' ? 'Still covered' : (rep.after.outcome === 'HOLD_FOR_REVIEW' ? 'Still on hold' : 'No change');
      }
    }

    const reasonText = (rep ? rep.after.summary : orig.summary) || 'Checked against current Meko policy records.';
    const diff = rep?.lot_scope_diff || null;
    const subNotes = [];
    if (diff && diff.removed_lots?.length) {
      subNotes.push(`<span class="amber-note">Removed in v${esc(diff.to_revision)}: ${esc(diff.removed_lots.join(', '))}</span>`);
    }
    if (isStale) {
      subNotes.push(`<span>Original v${esc(orig.applied_exception?.revision || '1')} record kept intact</span>`);
    }
    if (recState && recState.reconciliation_state === 'RECONCILED_BY_OPS') {
      subNotes.push(`<span style="color:var(--sage)">Checked by ${esc(recState.reconciled_by || 'ops')}</span>`);
    }

    // Build evidence document
    const evidenceHtml = buildEvidenceDocumentHtml(orig, rep, isStale, req, lres, data);

    // Build reconciliation strip if applicable
    let reconcileHtml = '';
    if (recState && recState.reconciliation_state === 'RECONCILED_BY_OPS') {
      reconcileHtml = `
        <div class="reconcile-strip" id="reconcile-status-box">
          <div class="reconcile-head" style="margin-bottom:4px">
            <span class="reconcile-title">Ops Follow-Up</span>
            <span class="reconcile-status-ok">✓ Reconciled</span>
          </div>
          <div class="ink-2" style="font-size:13px"><span class="mono">${esc(recState.reconciled_by || 'ops')}</span>: ${esc(recState.reconciliation_note || '')}</div>
        </div>
      `;
    } else if (recState && recState.reconciliation_state === 'OPS_FOLLOWUP_REQUIRED') {
      reconcileHtml = `
        <div class="reconcile-strip" id="reconcile-action-box">
          <div class="reconcile-head">
            <span class="reconcile-title">Ops Follow-Up</span>
            <span class="reconcile-status-open">Needs follow-up</span>
          </div>
          <div class="form-grid">
            <label class="field">Reviewed by <input class="mono-in" id="rec-operator" value="ops-director-priya" /></label>
            <label class="field">Follow-up note <input id="rec-note" value="Checked the fee change against original v1 and live v2 evidence." /></label>
          </div>
          <div class="actions-row" style="margin-top:12px">
            <button type="button" class="primary sm" id="btn-mark-reconciled" data-reconcile-did="${esc(did)}" data-reconcile-batch="${esc(recState.replay_batch_id)}">Mark reconciled</button>
          </div>
        </div>
      `;
    }

    // Technical details drawer (one action away, collapsed by default)
    const cands = (rep ? rep.after.candidates_evaluated : orig.candidates_evaluated) || [];
    const candRows = cands.length
      ? cands.map(c => `
          <tr>
            <td class="mono"><strong>${esc(c.exception_id)} v${esc(c.revision)}</strong><div class="muted" style="font-size:11px">${esc(c.supplier_id)} · ${esc(c.sku)}</div></td>
            <td class="mono">${c.meko_search_score != null ? esc(c.meko_search_score) : '-'}</td>
            <td><span class="state-text ${c.matched ? 'sage' : 'muted'}">${c.matched ? 'Matched' : esc(REJECTION_LABELS[c.rejection_code] || c.rejection_code)}</span></td>
            <td class="ink-2" style="font-size:12.5px">${esc(c.rejection_detail)}</td>
          </tr>
        `).join('')
      : '<tr><td colspan="4" class="muted">No candidate rules checked.</td></tr>';

    const tracesHtml = (data.multi_agent_traces || []).map(t => {
      const msgs = (t.messages || []).map(m => `
        <div style="margin-top:5px;font-size:12.5px">
          <div class="ink-2"><strong>Output:</strong> ${esc(m.output)}</div>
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

    const techKv = [];
    if (orig.decision_artifact_sha256) {
      techKv.push(`<div class="kv-item"><span class="kv-k">Original Decision SHA-256</span><span class="kv-v mono">${esc(orig.decision_artifact_sha256)}</span></div>`);
    }
    if (lres?.applied_evidence_document_id) {
      techKv.push(`<div class="kv-item"><span class="kv-k">Meko KB Document ID</span><span class="kv-v mono">${esc(lres.applied_evidence_document_id)}</span></div>`);
    }
    if (lres?.applied_evidence_artifact_sha256) {
      techKv.push(`<div class="kv-item"><span class="kv-k">Bulletin Artifact SHA-256</span><span class="kv-v mono">${esc(lres.applied_evidence_artifact_sha256)}</span></div>`);
    }
    if (lres?.applied_evidence_kb_score != null) {
      techKv.push(`<div class="kv-item"><span class="kv-k">Diagnostic KB Score</span><span class="kv-v mono">${esc(lres.applied_evidence_kb_score)}</span></div>`);
    }
    if (lres?.applied_meko_score != null) {
      techKv.push(`<div class="kv-item"><span class="kv-k">Diagnostic Learning Score</span><span class="kv-v mono">${esc(lres.applied_meko_score)}</span></div>`);
    }
    if (recState?.meko_reconciliation_sha256) {
      techKv.push(`<div class="kv-item"><span class="kv-k">Reconciliation SHA-256</span><span class="kv-v mono">${esc(recState.meko_reconciliation_sha256)}</span></div>`);
    }

    const artifactsHtml = (data.verified_artifacts || []).map(a => `
      <details class="tech-details">
        <summary class="mono" style="font-size:12px">✓ ${esc(a.role)} (${esc(a.filename || '')}) · ${esc((a.content_hash || '').slice(0, 18))}…</summary>
        <div class="tech-body">
          <div class="mono muted wrap-any" style="font-size:11px;margin-bottom:6px">sha256: ${esc(a.content_hash || '')}</div>
          <pre>${esc(JSON.stringify(a.payload, null, 2))}</pre>
        </div>
      </details>
    `).join('');

    const html = `
      <div class="fade-in">
        <h2 class="lead-headline">${headlineHtml}</h2>

        <section class="comparison-band ${rep?.impacted ? 'is-changed' : ''}" aria-label="Before and after policy comparison">
          <div class="comparison-row">
            <div class="comp-col">
              <span class="comp-kicker">Original decision</span>
              <div class="comp-figure ${origFigCls}">${esc(origFig)}</div>
              <div class="comp-outcome-sub">${esc(outcomeShortLabel(orig.outcome))}</div>
              <div class="comp-prov">${esc(origRule)} · ${esc(formatShortTs(orig.evaluated_at))}</div>
            </div>

            <div class="comp-direction">
              <div class="dir-track ${dirCls}">
                <span class="dir-line" aria-hidden="true"></span>
                <span class="dir-arrow" aria-hidden="true">→</span>
                <span class="dir-line" aria-hidden="true"></span>
              </div>
              <span class="dir-label ${dirLabelCls}">${esc(dirText)}</span>
              ${dirExtra}
            </div>

            <div class="comp-col">
              <span class="comp-kicker">Under current policy</span>
              <div class="comp-figure ${curFigCls}">${esc(curFig)}</div>
              <div class="comp-outcome-sub">${esc(curSub)}</div>
              <div class="comp-prov">${esc(curProv)}</div>
            </div>
          </div>

          <div class="comparison-reason">
            <p class="reason-text">${esc(reasonText)}</p>
            ${subNotes.length ? `<div class="reason-subline">${subNotes.join(' <span class="sep">·</span> ')}</div>` : ''}
            ${req.raw_intake_text ? `<div class="raw-slip"><span>Raw dock note:</span> "${esc(req.raw_intake_text)}"</div>` : ''}
          </div>
        </section>

        ${evidenceHtml}
        ${reconcileHtml}

        <section class="tech-drawer hidden" id="tech-drawer" aria-label="Technical audit details">
          <details class="tech-details" open>
            <summary>Candidate rules evaluated (${cands.length})</summary>
            <div class="tech-body">
              <div class="table-wrap">
                <table class="data-table">
                  <thead><tr><th>Rule Revision</th><th>Diagnostic Score</th><th>Policy Decision</th><th>Detail</th></tr></thead>
                  <tbody>${candRows}</tbody>
                </table>
              </div>
            </div>
          </details>

          <details class="tech-details">
            <summary>Cross-agent Meko traces (${(data.multi_agent_traces || []).length} conversations)</summary>
            <div class="tech-body">${tracesHtml || '<div class="muted">No conversations recorded.</div>'}</div>
          </details>

          <details class="tech-details">
            <summary>SHA-256 artifacts, KB IDs &amp; retrieval scores (${(data.verified_artifacts || []).length} verified)</summary>
            <div class="tech-body">
              ${techKv.length ? `<div class="meta-kv">${techKv.join('')}</div>` : ''}
              ${artifactsHtml}
            </div>
          </details>
        </section>
      </div>
    `;

    document.getElementById('inspector-body').innerHTML = html;
  } catch (e) {
    vpill.className = 'verify-indicator err';
    vpill.textContent = '✕ Lookup failed';
    document.getElementById('inspector-body').innerHTML = `<div class="status-line rejected"><div class="status-line-title">Audit lookup failed</div><div>${esc(e.message)}</div></div>`;
  }
}

function renderRevisions() {
  const tbody = document.getElementById('revisions-tbody');
  const rows = SNAPSHOT.revisions || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">No exception revisions recorded yet.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(r => {
    let st = `<span class="state-text muted">${esc(r.approval_status)}</span>`;
    if (r.approval_status === 'revoked') st = `<span class="state-text rust">Revoked</span>`;
    else if (r.is_superseded) st = `<span class="state-text amber">Superseded</span>`;
    else if (r.is_expired) st = `<span class="state-text muted">Expired</span>`;
    else if (r.is_latest_approved) st = `<span class="state-text sage">Active</span>`;
    else if (r.approval_status === 'draft_pending_ops') st = `<span class="state-text amber">Draft (holds)</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(r.exception_id)} v${esc(r.revision)}</strong><div class="muted" style="font-size:11px">${r.supersedes_revision ? 'supersedes v' + esc(r.supersedes_revision) : 'initial'}</div></td>
        <td>${st}<div class="muted" style="font-size:11.5px">${r.promoted ? 'Promoted' : 'Not promoted'}</div></td>
        <td><div class="mono">${esc(r.supplier_id)} / ${esc(r.sku)}</div><div class="muted" style="font-size:11.5px">${esc(r.supplier_name)}</div></td>
        <td class="mono">${esc((r.lot_scope || []).join(', ') || 'None')}</td>
        <td><div>${esc(r.approved_by || 'Pending')}</div><div class="muted mono" style="font-size:11px">${esc(r.bulletin_ref)}</div></td>
        <td class="mono muted" style="font-size:11px">${esc((r.artifact_sha256 || '').slice(0, 14))}…</td>
      </tr>
    `;
  }).join('');
}

function renderBulletins() {
  const tbody = document.getElementById('bulletins-tbody');
  if (!tbody) return;
  const rows = SNAPSHOT.bulletins || [];
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">No supplier bulletins saved yet. Add one in Step 01 above.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(b => {
    let st = `<span class="state-text muted">Indexed</span>`;
    if (b.is_superseded) st = `<span class="state-text amber">Superseded</span>`;
    else if (b.is_expired) st = `<span class="state-text muted">Expired</span>`;
    else if (b.is_future) st = `<span class="state-text amber">Future effective</span>`;
    else if (b.is_latest_governing) st = `<span class="state-text sage">Active Governing</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(b.bulletin_id)} v${esc(b.version)}</strong><div class="muted" style="font-family:var(--sans);font-size:12px">${esc(b.title)}</div></td>
        <td>${st}</td>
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
    tbody.innerHTML = '<tr><td colspan="6" class="muted">No shared intake mappings yet. Check a clause in Step 02 before approving.</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(m => {
    let st = `<span class="state-text muted">${esc(m.approval_status)}</span>`;
    if (m.approval_status === 'revoked') st = `<span class="state-text rust">Revoked</span>`;
    else if (m.is_superseded) st = `<span class="state-text amber">Superseded</span>`;
    else if (m.is_expired) st = `<span class="state-text muted">Expired</span>`;
    else if (m.is_latest_approved) st = `<span class="state-text sage">Active Promoted</span>`;
    else if (m.approval_status === 'draft_pending_ops') st = `<span class="state-text amber">Draft (unpromoted)</span>`;
    return `
      <tr>
        <td class="mono"><strong>${esc(m.mapping_id)} v${esc(m.revision)}</strong></td>
        <td>${st}<div class="muted" style="font-size:11.5px">${m.promoted ? 'Collective Memory' : 'Not promoted'}</div></td>
        <td><div>"${esc(m.source_phrase)}"</div><div class="muted mono" style="font-size:11px">${esc((m.warehouse_scope || []).join(', '))}</div></td>
        <td class="mono">${esc(m.canonical_supplier_id)} / ${esc(m.canonical_sku)}</td>
        <td><div class="mono">${esc(m.supplier_evidence_ref)}</div><div class="muted" style="font-size:11.5px">${esc(m.approved_by || 'Pending')}</div></td>
        <td class="mono muted" style="font-size:11px">${esc((m.artifact_sha256 || '').slice(0, 14))}…</td>
      </tr>
    `;
  }).join('');
}

async function triggerReplay(decisionIds=null) {
  const btn = document.getElementById('btn-replay');
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = decisionIds ? 'Replaying case…' : 'Replaying policy…';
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
    showToast(`Audit report ${data.report_id} saved to Meko.`);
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
  } else if (kind === 'prohibited') {
    document.getElementById('bul-id').value = 'SUP-XREF-PROHIB-01';
    document.getElementById('bul-ver').value = '1';
    document.getElementById('bul-sup-ver').value = '';
    document.getElementById('bul-sup-id').value = 'SUP-NORTHBAY';
    document.getElementById('bul-sup-name').value = 'NorthBay Precision Components';
    document.getElementById('bul-sku').value = 'BRG-4402-SEAL';
    document.getElementById('bul-title').value = 'NorthBay Prohibition Notice for 4402 Shorthand';
    document.getElementById('bul-from').value = '2026-12-01T00:00:00Z';
    document.getElementById('bul-body').value = '# Supplier Bulletin SUP-XREF-PROHIB-01 v1\n\nNorthBay Precision Components (SUP-NORTHBAY) prohibits mapping warehouse shorthand "NorthBay 4402 nitrile lip bearing" to canonical SKU BRG-4402-SEAL.';
  }
}

async function submitBulletin(ev) {
  ev.preventDefault();
  const btn = document.getElementById('btn-submit-bulletin');
  const banner = document.getElementById('bulletin-status-banner');
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Saving to Meko KB...';
  banner.className = 'status-line';
  banner.innerHTML = `<div class="status-line-title">Saving ${esc(body.bulletin_id)} v${esc(body.version)} to Meko KB...</div><div class="muted">Waiting for indexing and SHA-256 verification.</div>`;
  try {
    const res = await fetch('/api/bulletins', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not save the supplier bulletin.');
    const isSup = !!body.supersedes_version;
    banner.className = isSup ? 'status-line hold' : 'status-line verified';
    banner.innerHTML = `
      <div class="status-line-title">${isSup ? 'Saved and replaced the older version' : 'Saved and indexed in Meko KB'}: ${esc(body.bulletin_id)} v${esc(body.version)}</div>
      <div class="mono muted wrap-any" style="font-size:11.5px">KB doc=${esc((data.document_id || '').slice(0, 14))}... · sha256=${esc((data.artifact_sha256 || '').slice(0, 16))}...</div>
    `;
    showToast(`Saved ${body.bulletin_id} v${body.version} to Meko KB.`);
    await loadSnapshot();
  } catch (e) {
    banner.className = 'status-line rejected';
    banner.innerHTML = `<div class="status-line-title">Could not save bulletin</div><div>${esc(e.message)}</div>`;
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Save bulletin to Meko KB';
  }
}

async function previewEvidence() {
  const form = document.getElementById('learning-form');
  const box = document.getElementById('evidence-preview-box');
  const learnBanner = document.getElementById('learning-status-banner');
  const btn = document.getElementById('btn-preview-evidence');
  if (learnBanner) learnBanner.className = 'status-line hidden';
  const fd = new FormData(form);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Checking Meko KB...';
  box.className = 'status-line';
  box.innerHTML = `<div class="status-line-title">Checking this mapping against Meko KB...</div><div class="muted">Confirming the exact clause in the SHA-256 verified bulletin.</div>`;
  try {
    const res = await fetch('/api/learnings/preview-evidence', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not verify this mapping.');
    LAST_PREVIEW_STATE = 'verified';
    updateStepper();
    const highlighted = highlightPassage(data.clause_excerpt, [body.source_phrase, body.canonical_sku]);
    box.className = '';
    box.innerHTML = `
      <div class="evidence-doc" style="margin-bottom:0">
        <div class="doc-header">
          <div class="doc-source-group">
            <span class="doc-kind">Supporting Clause Verified</span>
            <span class="doc-ref">${esc(data.bulletin_id)} v${esc(data.version)}</span>
          </div>
          <span class="doc-stamp verified">Verified</span>
        </div>
        <p class="doc-passage">"${highlighted}"</p>
        <div class="doc-footer">
          <div class="doc-footer-meta mono" style="font-size:11.5px">
            <span>KB doc <strong>${esc((data.document_id || '').slice(0, 14))}...</strong></span>
            <span>SHA-256 <strong>${esc((data.artifact_sha256 || '').slice(0, 16))}...</strong></span>
            <span>Search score <strong>${esc(data.diagnostic_kb_score)}</strong></span>
          </div>
        </div>
      </div>
    `;
  } catch (e) {
    LAST_PREVIEW_STATE = 'rejected';
    updateStepper();
    const isProhib = String(e.message || '').includes('prohibited_or_unclear_bulletin_clause');
    box.className = '';
    box.innerHTML = `
      <div class="evidence-doc unavailable" style="margin-bottom:0">
        <div class="doc-header">
          <div class="doc-source-group">
            <span class="doc-kind">${isProhib ? 'Mapping Blocked by Bulletin Wording' : 'Mapping Check Failed'}</span>
            <span class="doc-ref">${esc(body.evidence_bulletin_id || 'Missing reference')}</span>
          </div>
          <span class="doc-stamp unavailable">${isProhib ? 'Blocked' : 'Missing evidence'}</span>
        </div>
        <p class="doc-passage">${esc(e.message)}</p>
      </div>
    `;
  } finally {
    btn.disabled = false;
    btn.textContent = 'Check this mapping';
  }
}

async function submitLearning(ev) {
  ev.preventDefault();
  const btn = document.getElementById('btn-submit-learning');
  const banner = document.getElementById('learning-status-banner');
  const fd = new FormData(ev.target);
  const body = Object.fromEntries(fd.entries());
  btn.disabled = true;
  btn.textContent = 'Checking and saving...';
  banner.className = 'status-line';
  banner.innerHTML = `<div class="status-line-title">Checking bulletin evidence and saving mapping...</div>`;
  try {
    const res = await fetch('/api/learnings', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not approve this mapping.');
    banner.className = data.promoted ? 'status-line verified' : 'status-line hold';
    banner.innerHTML = `
      <div class="status-line-title">${data.promoted ? 'Approved and shared in Meko memory' : 'Saved as draft (not shared yet, returns stay on hold)'}: ${esc(body.mapping_id)} v${esc(body.revision)}</div>
      <div class="mono muted wrap-any" style="font-size:11.5px">sha256=${esc((data.artifact_sha256 || '').slice(0, 16))}... · promoted=${esc(data.promoted)}</div>
    `;
    showToast(`Saved mapping ${body.mapping_id} v${body.revision}.`);
    await loadSnapshot();
  } catch (e) {
    banner.className = 'status-line rejected';
    banner.innerHTML = `<div class="status-line-title">Could not approve mapping</div><div>${esc(e.message)}</div>`;
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Approve and share mapping';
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
    showToast(`Recorded ${body.exception_id} v${body.revision} in Meko.`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Save rule update to Meko';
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
  btn.textContent = 'Running Intake & Evaluator…';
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
    btn.textContent = 'Run intake and check policy';
  }
}

async function submitReconcile(did, batchId) {
  const btn = document.getElementById('btn-mark-reconciled');
  const op = (document.getElementById('rec-operator')?.value || 'ops-director-priya').trim();
  const note = (document.getElementById('rec-note')?.value || 'Checked by ops.').trim();
  if (btn) { btn.disabled = true; btn.textContent = 'Saving...'; }
  try {
    const res = await fetch('/api/reconcile', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({decision_id: did, replay_batch_id: batchId, operator: op, note}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not save follow-up check.');
    showToast(`Marked ${did} reconciled (${data.idempotent_retry ? 'already saved' : 'saved in YSQL and Meko'}).`);
    await loadSnapshot();
  } catch (e) {
    showToast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = 'Mark reconciled'; }
  }
}

// Delegated event listeners (zero inline JS interpolating stored IDs)
document.getElementById('inspector-body').addEventListener('click', (ev) => {
  const tabJump = ev.target.closest('button[data-open-tab]');
  if (tabJump && tabJump.dataset.openTab) {
    switchTab(tabJump.dataset.openTab);
    window.scrollTo(0, 0);
    return;
  }
  const techBtn = ev.target.closest('#btn-toggle-tech');
  if (techBtn) {
    const drawer = document.getElementById('tech-drawer');
    if (drawer) {
      const open = drawer.classList.contains('hidden');
      drawer.classList.toggle('hidden', !open);
      techBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      techBtn.textContent = open ? 'Hide technical details ▴' : 'Technical details ▾';
    }
    return;
  }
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
