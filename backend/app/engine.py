"""Deterministic reconciliation engine. No LLM, no floats, bounded search.
Ambiguity is surfaced, never resolved by guessing."""
from __future__ import annotations
import itertools
from collections import defaultdict
from decimal import Decimal, localcontext

from sqlalchemy import select
from .financial import FINANCIAL_CONTEXT, format_money, load_currency_scales, quantize_money
from .models import (ExceptionCase, MatchAllocation, MatchCandidate, MatchDecision, MatchGroup,
                     MatchGroupMember, NormalizedTransaction, ReconciliationRun)

ENGINE_VERSION = "2.0.0"

COMPATIBLE = {
    ("payment", "settlement"), ("payment", "payout"), ("payment", "payment"),
    ("order", "settlement"), ("order", "payment"), ("settlement", "payout"),
    ("bank_credit", "settlement"), ("bank_credit", "payout"), ("transfer", "transfer"),
    # invoice/facture payments <-> bank statement lines. Direction is still
    # enforced by the signed amounts (a credit payment never matches a debit).
    ("payment", "bank_credit"), ("payment", "bank_debit"),
    ("fee", "fee"), ("chargeback", "chargeback"), ("refund", "refund"),
    ("reversal", "reversal"),
}


def _types_compatible(a: str, b: str) -> bool:
    if a == b:
        return True
    return (a, b) in COMPATIBLE or (b, a) in COMPATIBLE


def _days(a, b) -> float:
    return abs((a - b).total_seconds()) / 86400.0


def _norm_ref(r: str, mode: str) -> str:
    r = (r or "").strip()
    if mode == "trim_case":
        return r.upper()
    return r


def _group_search(target: Decimal, candidates: list, max_size: int, limit: int):
    """Bounded exact subset-sum. Returns (unique_solution_or_None, truncated_bool)."""
    checked = 0
    found = []
    truncated = False
    for size in range(2, max_size + 1):
        for combo in itertools.combinations(candidates, size):
            checked += 1
            if checked > limit:
                truncated = True
                return None, truncated
            if sum((c.signed_amount for c in combo), Decimal(0)) == target:
                found.append(combo)
                if len(found) > 1:
                    return found, truncated  # ambiguous -> caller surfaces it
    return found, truncated


def run_reconciliation(db, run: ReconciliationRun, left: list, right: list, rule_cfg: dict) -> dict:
    # All engine arithmetic runs under the financial precision contract
    # (prec=50) — never the ambient prec-28 context that would silently
    # round 30-digit amounts or raise InvalidOperation on quantize.
    with localcontext(FINANCIAL_CONTEXT):
        return _run_reconciliation_inner(db, run, left, right, rule_cfg)


def _run_reconciliation_inner(db, run: ReconciliationRun, left: list, right: list, rule_cfg: dict) -> dict:
    org_id = run.org_id
    tol_days = int(rule_cfg.get("date_tolerance_days", 3))
    ref_mode = rule_cfg.get("reference_normalization", "trim")
    auto_exact = bool(rule_cfg.get("auto_confirm_exact", True))
    max_group = int(rule_cfg.get("max_group_size", 4))
    search_limit = int(rule_cfg.get("candidate_search_limit", 20000))
    group_candidate_cap = int(rule_cfg.get("group_candidate_cap", 50))
    truncated = False

    left = sorted(left, key=lambda t: (t.external_reference, str(t.id)))
    right = sorted(right, key=lambda t: (t.external_reference, str(t.id)))
    # Allocation during phase execution (prevents reuse in later phases) — this is
    # NOT the accounting classification. Accounting categories are tracked below:
    # confirmed (CONFIRMED groups), pending (SUGGESTED, reserved for review),
    # ambiguous (AMBIGUOUS candidates, reserved but never counted as matched).
    matched_left: set[str] = set()
    matched_right: set[str] = set()
    confirmed_left: set[str] = set()
    confirmed_right: set[str] = set()
    pending_left: set[str] = set()
    pending_right: set[str] = set()
    ambiguous_left: set[str] = set()
    ambiguous_right: set[str] = set()

    def add_group(classification, status, currency, ltxns, rtxns, evidence, fee_total=Decimal(0)):
        g = MatchGroup(org_id=org_id, run_id=run.id, classification=classification,
                       status=status, currency=currency,
                       left_total=sum((t.signed_amount for t in ltxns), Decimal(0)),
                       right_total=sum((t.signed_amount for t in rtxns), Decimal(0)),
                       fee_total=fee_total, evidence=evidence, rule_id=run.rule_id)
        db.add(g); db.flush()
        cat_l = confirmed_left if status == "CONFIRMED" else pending_left if status == "SUGGESTED" else ambiguous_left
        cat_r = confirmed_right if status == "CONFIRMED" else pending_right if status == "SUGGESTED" else ambiguous_right
        for t in ltxns:
            db.add(MatchGroupMember(org_id=org_id, run_id=run.id, group_id=g.id, transaction_id=t.id, side="left"))
            matched_left.add(t.id); cat_l.add(t.id)
            if status == "CONFIRMED":
                db.add(MatchAllocation(org_id=org_id, run_id=run.id, group_id=g.id,
                                       transaction_id=t.id, side="left",
                                       amount=t.signed_amount, currency=t.currency))
        for t in rtxns:
            db.add(MatchGroupMember(org_id=org_id, run_id=run.id, group_id=g.id, transaction_id=t.id, side="right"))
            matched_right.add(t.id); cat_r.add(t.id)
            if status == "CONFIRMED":
                db.add(MatchAllocation(org_id=org_id, run_id=run.id, group_id=g.id,
                                       transaction_id=t.id, side="right",
                                       amount=t.signed_amount, currency=t.currency))
        if status == "CONFIRMED" and classification == "EXACT_1_1":
            db.add(MatchDecision(org_id=org_id, group_id=g.id, actor_id=run.created_by,
                                 action="auto_confirm", reason="all mandatory exact conditions satisfied",
                                 previous_status="SUGGESTED", new_status="CONFIRMED"))
        return g

    def add_exception(ex_type, severity, currency, amount, evidence, group=None):
        db.add(ExceptionCase(org_id=org_id, run_id=run.id, group_id=group.id if group else None,
                             ex_type=ex_type, severity=severity, currency=currency,
                             amount=amount, evidence=evidence))

    def add_candidate(l, r, classification, evidence):
        db.add(MatchCandidate(org_id=org_id, run_id=run.id, left_txn_id=l.id, right_txn_id=r.id,
                              classification=classification, evidence=evidence,
                              score_basis=classification))

    # ---- Phase 1: exact reference + amount + currency + compatible type ----
    right_by_ref = defaultdict(list)
    for r in right:
        right_by_ref[(r.currency, _norm_ref(r.external_reference, ref_mode))].append(r)

    # Currency-mismatch evidence: same ref, different currency
    ref_any_currency = defaultdict(list)
    for r in right:
        ref_any_currency[_norm_ref(r.external_reference, ref_mode)].append(r)

    used_in_ambiguous: set[str] = set()
    # O(1) rival index: identical (currency, ref, amount) counts on the left.
    left_exact_counts: dict = {}
    for _t in left:
        _k = (_t.currency, _norm_ref(_t.external_reference, ref_mode), _t.signed_amount)
        left_exact_counts[_k] = left_exact_counts.get(_k, 0) + 1
    for l in left:
        key = (l.currency, _norm_ref(l.external_reference, ref_mode))
        cands = [r for r in right_by_ref.get(key, [])
                 if r.id not in matched_right and r.signed_amount == l.signed_amount
                 and _types_compatible(l.transaction_type, r.transaction_type)
                 and _days(l.transaction_at, r.transaction_at) <= tol_days]
        if len(cands) == 1:
            r = cands[0]
            # uniqueness on left side too: indexed count of identical claims
            rivals = left_exact_counts.get((l.currency, _norm_ref(l.external_reference, ref_mode), l.signed_amount), 0) > 1
            if rivals:
                used_in_ambiguous.add(l.id); used_in_ambiguous.add(r.id)
                g = add_group("AMBIGUOUS", "AMBIGUOUS", l.currency, [l], [r],
                              {"reason": "multiple left records claim same exact counterpart",
                               "left_ref": l.external_reference, "amount": str(l.signed_amount)}, Decimal(l.fee_amount or 0))
                add_exception("AMBIGUOUS_MATCH", "high", l.currency, l.signed_amount,
                              {"group_id": g.id, "reason": "exact reference+amount is not unique"}, g)
                continue
            add_group("EXACT_1_1", "CONFIRMED" if auto_exact else "SUGGESTED", l.currency, [l], [r],
                      {"matched_on": ["external_reference", "signed_amount", "currency", "transaction_type_compatible"],
                       "date_tolerance_days": tol_days, "left_ref": l.external_reference,
                       "right_ref": r.external_reference, "amount": str(l.signed_amount),
                       "fee_amount": str(r.fee_amount or l.fee_amount or 0)})
        elif len(cands) > 1:
            for r in cands:
                add_candidate(l, r, "AMBIGUOUS", {"reason": "multiple exact candidates", "amount": str(l.signed_amount)})
            g = add_group("AMBIGUOUS", "AMBIGUOUS", l.currency, [l], cands,
                          {"reason": f"{len(cands)} exact candidates for reference {l.external_reference}"})
            add_exception("AMBIGUOUS_MATCH", "high", l.currency, l.signed_amount,
                          {"group_id": g.id, "candidate_right_ids": [c.id for c in cands]}, g)

    # ---- Phase 2: fee-adjusted gross vs net (by reference, then unique amount) ----
    for l in left:
        if l.id in matched_left:
            continue
        fee_l = l.fee_amount or Decimal(0)
        for refs_mode in ("ref", "unique_amount"):
            done = False
            if refs_mode == "ref":
                pool = [r for r in right_by_ref.get((l.currency, _norm_ref(l.external_reference, ref_mode)), [])
                        if r.id not in matched_right]
            else:
                pool = [r for r in right if r.id not in matched_right and r.currency == l.currency]
            cands = []
            for r in pool:
                fee_r = r.fee_amount or Decimal(0)
                fee_total = fee_l + fee_r
                if fee_total == 0:
                    continue
                # Signed fee equation (canonical direction): gross and net must have
                # the SAME economic direction, and |gross| == |net| + explicit fees.
                # Opposite-direction records can never fee-match (abs() alone lied).
                if (l.signed_amount >= 0) == (r.signed_amount >= 0) \
                        and abs(l.signed_amount) == abs(r.signed_amount) + fee_total \
                        and _types_compatible(l.transaction_type, r.transaction_type) \
                        and _days(l.transaction_at, r.transaction_at) <= tol_days:
                    cands.append((r, fee_total))
            if len(cands) == 1 and refs_mode == "unique_amount":
                # require uniqueness: no other unmatched left also fee-matches this right
                r = cands[0][0]
                rivals = 0
                for x in left:
                    if x.id in matched_left or x.id == l.id:
                        continue
                    xf = (x.fee_amount or Decimal(0)) + (r.fee_amount or Decimal(0))
                    if xf > 0 and (x.signed_amount >= 0) == (r.signed_amount >= 0) \
                            and abs(x.signed_amount) == abs(r.signed_amount) + xf:
                        rivals += 1
                if rivals:
                    cands = []
            if len(cands) == 1:
                r, fee_total = cands[0]
                _fm = lambda v: format_money(v, l.currency)
                add_group("FEE_ADJUSTED", "SUGGESTED", l.currency, [l], [r],
                          {"matched_on": ["signed gross == signed net + explicit fees (same direction)", refs_mode],
                           "equation": f"{_fm(l.signed_amount)} == {_fm(r.signed_amount)} + {_fm(fee_total)} (same-direction signed)",
                           "gross": _fm(l.signed_amount), "net": _fm(r.signed_amount),
                           "directions": {"left": l.direction, "right": r.direction},
                           "fee_total": _fm(fee_total),
                           "left_fee": _fm(fee_l), "right_fee": _fm(r.fee_amount or 0),
                           "fee_explains_difference": True}, fee_total)
                done = True
                break
            if len(cands) > 1:
                for r, _ in cands:
                    add_candidate(l, r, "AMBIGUOUS", {"reason": "multiple fee-adjusted candidates"})
                break
        # fee discrepancy exception if same ref exists but neither exact nor fee explains
        if l.id not in matched_left:
            same_ref = [r for r in right_by_ref.get((l.currency, _norm_ref(l.external_reference, ref_mode)), [])
                        if r.id not in matched_right]
            if same_ref and same_ref[0].signed_amount != l.signed_amount:
                r0 = same_ref[0]
                add_exception("FEE_DISCREPANCY" if (l.fee_amount or r0.fee_amount) else "AMOUNT_DISCREPANCY",
                              "medium", l.currency, l.signed_amount - r0.signed_amount,
                              {"left_id": l.id, "right_id": r0.id, "left_amount": str(l.signed_amount),
                               "right_amount": str(r0.signed_amount), "left_fee": str(l.fee_amount or 0),
                               "right_fee": str(r0.fee_amount or 0),
                               "difference": str(l.signed_amount - r0.signed_amount)})

    # ---- Phase 3: refund / reversal linkage (by related_reference or reference) ----
    for r in right:
        if r.id in matched_right:
            continue
        if r.transaction_type in ("refund", "reversal", "chargeback"):
            target_ref = r.related_reference or r.refund_reference or r.reversal_reference or r.external_reference
            # Inverse economic effect required: original and refund/reversal must
            # have OPPOSITE canonical signs and equal magnitude. Same-sign
            # records never link (they are not refunds/reversals economically).
            cands = [l for l in left if l.id not in matched_left and l.currency == r.currency
                     and _norm_ref(target_ref, ref_mode) in (_norm_ref(l.external_reference, ref_mode), _norm_ref(l.related_reference or "", ref_mode))
                     and l.signed_amount * r.signed_amount < 0
                     and abs(l.signed_amount) == abs(r.signed_amount)]
            if len(cands) == 1:
                l = cands[0]
                cls = "REFUND_LINKED" if r.transaction_type == "refund" else (
                    "REVERSAL_LINKED" if r.transaction_type == "reversal" else "CHARGEBACK_LINKED")
                add_group(cls, "SUGGESTED", l.currency, [l], [r],
                          {"linked_via": str(target_ref),
                           "left_amount": format_money(l.signed_amount, l.currency),
                           "right_amount": format_money(r.signed_amount, r.currency),
                           "note": "refund/reversal linked by validated reference + opposite canonical direction; not treated as duplicate"})

    # ---- Phase 4: bounded grouped settlement ----
    # 1:N : one left settled by multiple rights (sum exact)
    for l in list(left):
        if l.id in matched_left:
            continue
        pool = [r for r in right if r.id not in matched_right and r.currency == l.currency
                and ((l.signed_amount >= 0) == (r.signed_amount >= 0))
                and _days(l.transaction_at, r.transaction_at) <= max(tol_days, 30)
                and _types_compatible(l.transaction_type, r.transaction_type)]
        # prefer related-reference pool when available
        related_pool = [r for r in pool if (r.related_reference and _norm_ref(r.related_reference, ref_mode) == _norm_ref(l.external_reference, ref_mode))]
        if related_pool:
            pool = related_pool
        if len(pool) > group_candidate_cap:
            pool = pool[:group_candidate_cap]
            truncated = True
        if len(pool) < 2:
            continue
        sols, trunc = _group_search(l.signed_amount, pool, max_group, search_limit)
        truncated = truncated or trunc
        if trunc:
            continue
        if sols and len(sols) == 1:
            combo = list(sols[0])
            # ensure none already claimed
            if any(c.id in matched_right for c in combo):
                continue
            add_group("PARTIAL_SETTLEMENT_1_N", "SUGGESTED", l.currency, [l], combo,
                      {"matched_on": ["exact_sum"], "target": str(l.signed_amount),
                       "parts": [str(c.signed_amount) for c in combo],
                       "note": "grouped/partial settlement requires human confirmation by default"})
        elif sols and len(sols) > 1:
            add_exception("AMBIGUOUS_MATCH", "high", l.currency, l.signed_amount,
                          {"left_id": l.id, "reason": f"{len(sols)} distinct subsets sum to target; ambiguous"})

    # N:1 : multiple lefts represented by one right
    for r in list(right):
        if r.id in matched_right:
            continue
        pool = [l for l in left if l.id not in matched_left and l.currency == r.currency
                and ((l.signed_amount >= 0) == (r.signed_amount >= 0))
                and _days(l.transaction_at, r.transaction_at) <= max(tol_days, 30)
                and _types_compatible(l.transaction_type, r.transaction_type)]
        if len(pool) > group_candidate_cap:
            pool = pool[:group_candidate_cap]; truncated = True
        if len(pool) < 2:
            continue
        sols, trunc = _group_search(r.signed_amount, pool, max_group, search_limit)
        truncated = truncated or trunc
        if trunc:
            continue
        if sols and len(sols) == 1:
            combo = list(sols[0])
            if any(c.id in matched_left for c in combo):
                continue
            add_group("AGGREGATED_SETTLEMENT_N_1", "SUGGESTED", r.currency, combo, [r],
                      {"matched_on": ["exact_sum"], "target": str(r.signed_amount),
                       "parts": [str(c.signed_amount) for c in combo],
                       "note": "grouped settlement requires human confirmation by default"})
        elif sols and len(sols) > 1:
            add_exception("AMBIGUOUS_MATCH", "high", r.currency, r.signed_amount,
                          {"right_id": r.id, "reason": f"{len(sols)} distinct subsets sum to target; ambiguous"})

    # ---- Phase 5: unique amount-only suggestion (never auto-confirm) ----
    if rule_cfg.get("suggest_unique_amount", True):
        # index unmatched lefts by (currency, amount) for O(1) rival checks
        unmatched_amt_counts: dict = {}
        for _t in left:
            if _t.id not in matched_left:
                _k = (_t.currency, _t.signed_amount)
                unmatched_amt_counts[_k] = unmatched_amt_counts.get(_k, 0) + 1
        right_by_cur_amt: dict = {}
        for _t in right:
            if _t.id not in matched_right:
                right_by_cur_amt.setdefault((_t.currency, _t.signed_amount), []).append(_t)
        for l in left:
            if l.id in matched_left:
                continue
            cands = [r for r in right_by_cur_amt.get((l.currency, l.signed_amount), [])
                     if r.id not in matched_right
                     and _types_compatible(l.transaction_type, r.transaction_type)
                     and _days(l.transaction_at, r.transaction_at) <= tol_days]
            if len(cands) == 1:
                r = cands[0]
                rivals = unmatched_amt_counts.get((l.currency, r.signed_amount), 0) > 1
                if not rivals:
                    add_candidate(l, r, "SUGGESTED_UNIQUE_AMOUNT",
                                  {"reason": "unique amount+currency+date candidate; reference differs",
                                   "left_ref": l.external_reference, "right_ref": r.external_reference})
                    # also materialize as SUGGESTED group so UI can confirm
                    add_group("SUGGESTED_UNIQUE_AMOUNT", "SUGGESTED", l.currency, [l], [r],
                              {"matched_on": ["amount", "currency", "date_window"],
                               "left_ref": l.external_reference, "right_ref": r.external_reference})

    # ---- Leftovers: exceptions (nothing hidden) ----
    for l in left:
        if l.id not in matched_left:
            # date discrepancy hint: same ref+amount exists but outside tolerance
            hint = None
            for r in right:
                if r.currency == l.currency and _norm_ref(r.external_reference, ref_mode) == _norm_ref(l.external_reference, ref_mode) \
                        and r.signed_amount == l.signed_amount and r.id not in matched_right:
                    hint = {"right_id": r.id, "days_apart": _days(l.transaction_at, r.transaction_at),
                            "reason": "same reference and amount but outside date tolerance"}
                    break
            ex_type = "DUPLICATE_CANDIDATE" if l.duplicate_candidate else "UNMATCHED_LEFT"
            add_exception(ex_type, "medium", l.currency, l.signed_amount,
                          {"transaction_id": l.id, "external_reference": l.external_reference,
                           "amount": str(l.signed_amount), **(hint or {})})
    for r in right:
        if r.id not in matched_right:
            ex_type = "DUPLICATE_CANDIDATE" if r.duplicate_candidate else "UNMATCHED_RIGHT"
            add_exception(ex_type, "medium", r.currency, r.signed_amount,
                          {"transaction_id": r.id, "external_reference": r.external_reference,
                           "amount": str(r.signed_amount)})
    # currency mismatch: same ref exists only in another currency
    for l in left:
        if l.id in matched_left:
            continue
        others = ref_any_currency.get(_norm_ref(l.external_reference, ref_mode), [])
        diff_cur = [r for r in others if r.currency != l.currency]
        if diff_cur:
            add_exception("CURRENCY_MISMATCH", "high", l.currency, l.signed_amount,
                          {"left_id": l.id, "right_ids": [r.id for r in diff_cur],
                           "right_currencies": [r.currency for r in diff_cur],
                           "reason": "same reference in different currency; never matched by amount"})

    run.candidate_search_truncated = truncated
    totals = _control_totals(left, right, confirmed_left, confirmed_right,
                             pending_left, pending_right, ambiguous_left, ambiguous_right,
                             load_currency_scales(db))
    totals["candidate_search_truncated"] = truncated
    run.control_totals = totals
    return totals


def _partition(txns, confirmed, pending, ambiguous):
    """Exactly-one-category assignment with precedence confirmed > pending >
    ambiguous > unmatched. Ambiguous alternatives are distinct transactions
    counted once each — never summed as consumed matches."""
    parts = {"confirmed": [], "pending": [], "ambiguous": [], "unmatched": []}
    for t in txns:
        if t.id in confirmed:
            parts["confirmed"].append(t)
        elif t.id in pending:
            parts["pending"].append(t)
        elif t.id in ambiguous:
            parts["ambiguous"].append(t)
        else:
            parts["unmatched"].append(t)
    return parts


def _amounts_by_currency(txns, scales):
    out: dict[str, Decimal] = {}
    for t in txns:
        out[t.currency] = out.get(t.currency, Decimal(0)) + t.signed_amount
    return {k: format(quantize_money(v, k, scales=scales), "f") for k, v in sorted(out.items())}


def _fees_by_currency(txns, scales):
    out: dict[str, Decimal] = {}
    for t in txns:
        out[t.currency] = out.get(t.currency, Decimal(0)) + (t.fee_amount or Decimal(0))
    return {k: format(quantize_money(v, k, scales=scales), "f") for k, v in sorted(out.items())}


def _control_totals(left, right, confirmed_left, confirmed_right, pending_left, pending_right,
                    ambiguous_left, ambiguous_right, scales) -> dict:
    with localcontext(FINANCIAL_CONTEXT):
        return _control_totals_inner(left, right, confirmed_left, confirmed_right, pending_left, pending_right,
                                     ambiguous_left, ambiguous_right, scales)


def _control_totals_inner(left, right, confirmed_left, confirmed_right, pending_left, pending_right,
                          ambiguous_left, ambiguous_right, scales) -> dict:
    lp = _partition(left, confirmed_left, pending_left, ambiguous_left)
    rp = _partition(right, confirmed_right, pending_right, ambiguous_right)
    lb = {t.currency: Decimal(0) for t in left}
    for t in left:
        lb[t.currency] += t.signed_amount
    rb = {t.currency: Decimal(0) for t in right}
    for t in right:
        rb[t.currency] += t.signed_amount
    all_cur = sorted(set(lb) | set(rb))
    residuals = {c: format(quantize_money(lb.get(c, Decimal(0)) - rb.get(c, Decimal(0)), c, scales=scales), "f")
                 for c in all_cur}
    out = {
        "left_count": len(left), "right_count": len(right),
        # Back-compat keys — now CONFIRMED only (previously included suggested/ambiguous).
        "matched_left_count": len(lp["confirmed"]), "matched_right_count": len(rp["confirmed"]),
        "confirmed_left_count": len(lp["confirmed"]), "confirmed_right_count": len(rp["confirmed"]),
        "pending_left_count": len(lp["pending"]), "pending_right_count": len(rp["pending"]),
        "ambiguous_left_count": len(lp["ambiguous"]), "ambiguous_right_count": len(rp["ambiguous"]),
        "unmatched_left_count": len(lp["unmatched"]), "unmatched_right_count": len(rp["unmatched"]),
        "excluded_left_count": 0, "excluded_right_count": 0, "excluded_reasons": {},
        "left_totals_by_currency": _amounts_by_currency(left, scales),
        "right_totals_by_currency": _amounts_by_currency(right, scales),
        "left_fees_by_currency": _fees_by_currency(left, scales),
        "right_fees_by_currency": _fees_by_currency(right, scales),
        "residual_by_currency": residuals,
        "note": "residual = left_total - right_total per currency (exact Decimal); nothing auto-balanced",
    }
    for side, parts in (("left", lp), ("right", rp)):
        for cat in ("confirmed", "pending", "ambiguous", "unmatched"):
            out[f"{cat}_{side}_amounts_by_currency"] = _amounts_by_currency(parts[cat], scales)
            out[f"{cat}_{side}_fees_by_currency"] = _fees_by_currency(parts[cat], scales)
    return out


def recompute_run_totals(db, run: ReconciliationRun) -> dict:
    """Recompute control totals from PERSISTED allocations + group statuses.

    Confirmed = transactions with a MatchAllocation row (explicit, validated
    selection). A CONFIRMED group without allocation rows is legacy-unverified:
    its members count as pending review (or AMBIGUOUS for ambiguous-origin
    groups) — never as confirmed — until the controlled migration
    (app.legacy_migration) proves them. Unselected members of a manually-
    confirmed AMBIGUOUS group remain AMBIGUOUS (unresolved alternatives)."""
    from .models import MatchGroupMember as _Member
    # Make pending allocations / status changes visible to the queries below
    # (session autoflush is not guaranteed after Core-level writes).
    db.flush()
    left = [t for t in (db.get(NormalizedTransaction, tid) for tid in (run.left_txn_ids or [])) if t]
    right = [t for t in (db.get(NormalizedTransaction, tid) for tid in (run.right_txn_ids or [])) if t]
    groups = db.execute(select(MatchGroup).where(MatchGroup.run_id == run.id)).scalars().all()
    conf_l, conf_r, pend_l, pend_r, amb_l, amb_r = set(), set(), set(), set(), set(), set()
    # 1) Explicit allocations are authoritative for CONFIRMED.
    for a in db.execute(select(MatchAllocation).where(MatchAllocation.run_id == run.id)).scalars().all():
        (conf_l if a.side == "left" else conf_r).add(a.transaction_id)
    groups_with_allocations = set(db.execute(
        select(MatchAllocation.group_id).where(MatchAllocation.run_id == run.id)).scalars().all())
    # 2) Membership by current status for everything not explicitly allocated.
    # NO legacy fallback: a CONFIRMED group without allocation rows is
    # legacy-unverified — its members count as PENDING REVIEW (or AMBIGUOUS
    # for ambiguous-origin groups), never as confirmed, until the controlled
    # legacy migration (app.legacy_migration) proves them.
    for g in groups:
        members = db.execute(select(_Member).where(_Member.group_id == g.id)).scalars().all()
        for m in members:
            if g.status == "CONFIRMED":
                if g.id in groups_with_allocations:
                    # selected -> already in confirmed sets; unselected alternatives
                    # of an ambiguous-origin group stay ambiguous (unresolved),
                    # unselected members of suggested-origin groups fall to unmatched.
                    if g.classification == "AMBIGUOUS":
                        (amb_l if m.side == "left" else amb_r).add(m.transaction_id)
                elif g.classification == "AMBIGUOUS":
                    (amb_l if m.side == "left" else amb_r).add(m.transaction_id)
                else:
                    (pend_l if m.side == "left" else pend_r).add(m.transaction_id)
            elif g.status == "SUGGESTED":
                (pend_l if m.side == "left" else pend_r).add(m.transaction_id)
            elif g.status == "AMBIGUOUS":
                (amb_l if m.side == "left" else amb_r).add(m.transaction_id)
            # REJECTED: members fall through to unmatched (unless allocated elsewhere)
    totals = _control_totals(left, right, conf_l, conf_r, pend_l, pend_r, amb_l, amb_r,
                             load_currency_scales(db))
    totals["candidate_search_truncated"] = run.candidate_search_truncated
    run.control_totals = totals
    return totals
