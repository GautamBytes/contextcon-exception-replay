# Standard Replacement-Parts Returns Policy (Base Policy BP-2026-04)

## 1. Scope
Applies to ordinary commercial replacement parts (bearings, brass and steel valves, drive belts, ceramic thermal fuses, elastomer gaskets, solenoid coils, and shaft couplings). No customer PII, ERP postings, or financial transfers are performed by this triage system.

## 2. Standard Return Terms (Default Fallback)
When no active, human-approved supplier exception covers the exact supplier ID, exact SKU, and exact manufacturing lot code:
- **Outcome**: `STANDARD_POLICY_RETURN`
- **Restocking Fee**: 15% standard restocking fee applies.
- **Return Window**: 30 calendar days from delivery date.
- **Supplier Chargeback**: Not eligible for defect-bulletin chargeback.

## 3. Approved Supplier Exception Override
A supplier exception overrides standard terms (`APPROVE_EXCEPTION_RETURN`, 0% restocking fee, defect-bulletin supplier RMA credit) **only** when ALL conditions hold:
1. The revision has `approval_status = "approved"` by a named human operations steward.
2. It is the latest active approved revision for that `exception_id` (superseded revisions remain immutable for audit reconstruction and replay comparison, never applied to fresh runs).
3. Exact match on `supplier_id` (similar supplier names are never treated as matches).
4. Exact match on `sku` (near-match part variants such as sealed vs. open bearings or brass vs. steel valves are explicitly rejected).
5. Exact membership of `lot_code` in the revision's `lot_scope`.
6. The evaluation timestamp is on or before `effective_until`.
7. The immutable SHA-256 artifact retrieved from Meko verifies cleanly.

## 4. Fail-Closed Hold Rules
Any return request must be placed in `HOLD_FOR_REVIEW` when:
- Required identifiers (`supplier_id`, `sku`, or `lot_code`) are missing, blank, or ambiguous (such as mixed-lot cartons).
- Only an unapproved draft exception matches the requested part and lot.
- Conflicting active approved exceptions match the same part and lot.
- Meko context retrieval fails or artifact integrity verification fails.
