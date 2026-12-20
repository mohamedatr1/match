"""Deterministic reconciliation engine. No LLM, no floats, bounded search.
Ambiguity is surfaced, never resolved by guessing.

Strict pass priority (each pass only sees rows not consumed by an earlier pass):
  a) Exact 1:1 — reference match (external_reference / related_ref / memo token)
     + exact signed amount + currency + date window -> eligible for auto-confirm.
  b) Fee-adjusted 1:1 — reference match + exact same-direction fee difference
     bounded by fee_tolerance_amount (or per-currency cap) -> SUGGESTED.
  [refund/reversal linkage — explicit inverse-effect pairing by reference token]
  c) Grouped 1:N / N:1 scoped by shared reference token or matching counterparty.
  d) Ambiguous amount-only collisions (1 left vs >=2 identical rights or vice
     versa, no unique ref/counterparty tie-breaker) -> AMBIGUOUS + exception.
  e) Unique amount 1:1 (no reference) -> SUGGESTED_UNIQUE_AMOUNT.
  f) Unscoped exact-sum fallback (opt-in only, lowest priority, guarded against
     incompatible types/directions) -> low-confidence, human confirmation.
"""
from __future__ import annotations
import itertools
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext

from sqlalchemy import select
from .financial import FINANCIAL_CONTEXT, format_money, load_currency_scales, quantize_money
from .models import (ExceptionCase, MatchAllocation, MatchCandidate, MatchDecision, MatchGroup,
                     MatchGroupMember, NormalizedTransaction, ReconciliationRun)

ENGINE_VERSION = "2.1.0"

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

REFUND_TEXT_RE = re.compile(
    r"\b(AVOIR|REMBOURSEMENTS?|REFUNDS?|CREDIT[\s_-]?NOTES?|REVERSEMENTS?|RETOURS?)\b",
    re.IGNORECASE)
# Reference-like tokens: FAC-2026-101, VIR-9001, A_2026/12 ...
_REF_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[-_/][A-Za-z0-9]+)*")


def _types_compatible(a: str, b: str) -> bool:
    if a == b:
        return True
    return (a, b) in COMPATIBLE or (b, a) in COMPATIBLE


def _days(a, b) -> float:
    return abs((a - b).total_seconds()) / 86400.0


def _dec_setting(raw, default: Decimal = Decimal(0)) -> Decimal:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        d = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return default
    return d if d.is_finite() and d >= 0 else default


def _fee_tolerance(rule_cfg: dict, currency: str) -> Decimal:
    by_cur = rule_cfg.get("fee_tolerance_by_currency")
    if isinstance(by_cur, dict) and currency in by_cur:
        return _dec_setting(by_cur[currency])
    return _dec_setting(rule_cfg.get("fee_tolerance_amount", "0.00"))


def _norm_ref(r: str, mode: str) -> str:
    """Reference normalization: trim (default), trim_case/uppercase, and/or
    strip_separators (removes spaces, '-', '_', '/', '.', ':', ';', ',', '#').
    A combined mode like 'trim,uppercase,strip_separators' is accepted."""
    r = (r or "").strip()
    m = str(mode or "trim").strip().lower()
    parts = [p for p in re.split(r"[,+|\s]+", m) if p]
    if m in ("trim_case", "uppercase", "upper") or "uppercase" in parts or "upper" in parts \
            or "upper" in m or "_case" in m:
        r = r.upper()
    if m in ("strip_separators", "canonical") or "strip_separators" in parts \
            or "canonical" in parts or "strip_separators" in m:
        r = re.sub(r"[\s\-_/.:;,#]+", "", r.upper())
    return r


def _extract_ref_tokens(text, ref_mode: str) -> set[str]:
    out: set[str] = set()
    for tok in _REF_TOKEN_RE.findall(str(text or "")):
        n = _norm_ref(tok, ref_mode)
        if n:
            out.add(n)
    return out


def _txn_ref_tokens(t, ref_mode: str) -> set[str]:
    toks: set[str] = set()
    for val in (getattr(t, "external_reference", None), getattr(t, "related_reference", None),
                getattr(t, "refund_reference", None), getattr(t, "reversal_reference", None)):
        if val is not None and str(val).strip():
            toks.add(_norm_ref(str(val), ref_mode))
    memo = getattr(t, "memo", None)
    if memo:
        toks |= _extract_ref_tokens(memo, ref_mode)
    toks.discard("")
    return toks


def _shared_ref_tokens(l, r, ref_mode: str) -> set[str]:
    return _txn_ref_tokens(l, ref_mode) & _txn_ref_tokens(r, ref_mode)


def _core_ref_values(t, ref_mode: str) -> list[str]:
    vals = []
    for val in (getattr(t, "external_reference", None), getattr(t, "related_reference", None),
                getattr(t, "refund_reference", None), getattr(t, "reversal_reference", None)):
        if val is not None and str(val).strip():
            n = _norm_ref(str(val), ref_mode)
            if n:
                vals.append(n)
    return vals


def _ref_match(l, r, ref_mode: str) -> bool:
    """Reference match via shared normalized token OR containment of a left
    reference inside the right record's reference/related_ref/memo text (with
    alphanumeric boundaries) — never external_reference equality alone."""
    if _shared_ref_tokens(l, r, ref_mode):
        return True
    r_texts = []
    for val in (getattr(r, "external_reference", None), getattr(r, "related_reference", None),
                getattr(r, "memo", None)):
        if val is not None and str(val).strip():
            r_texts.append(_norm_ref(str(val), ref_mode))
    for lref in _core_ref_values(l, ref_mode):
        if len(lref) < 3:
            continue
        pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(lref)}(?![A-Za-z0-9])")
        for txt in r_texts:
            if pat.search(txt):
                return True
    return False


def _norm_party(value) -> str:
    s = re.sub(r"[^\w\s]", " ", str(value or ""), flags=re.UNICODE)
    return " ".join(s.split()).upper()


def _counterparty_match(l, r) -> bool:
    lc = _norm_party(getattr(l, "counterparty", None))
    if len(lc) < 3:
        return False
    for val in (getattr(r, "counterparty", None), getattr(r, "memo", None)):
        rc = _norm_party(val)
        if rc and (rc == lc or lc in rc):
            return True
    return False


def has_refund_intent(t) -> bool:
    """True when the record is explicitly refund-like by mapped type OR its
    description/memo carries an explicit avoir/remboursement/refund marker."""
    if getattr(t, "transaction_type", "") in ("refund", "reversal", "chargeback"):
        return True
    memo = getattr(t, "memo", None)
    return bool(memo and REFUND_TEXT_RE.search(str(memo)))


def _same_sign(a: Decimal, b: Decimal) -> bool:
    return (a > 0 and b > 0) or (a < 0 and b < 0)


def _group_search(target: Decimal, candidates: list, max_size: int, limit: int):
    """Bounded exact subset-sum. Returns (solutions_or_None, truncated_bool)."""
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
    allow_unscoped = bool(rule_cfg.get("allow_unscoped_exact_sum", False))
    group_window = max(tol_days, 30)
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

    def add_ambiguous_group(currency, ltxns, rtxns, amount, reason, evidence_extra=None):
        cand_right = [t.id for t in rtxns]
        cand_left = [t.id for t in ltxns]
        evidence = {"reason": reason,
                    "candidate_left_ids": cand_left, "candidate_right_ids": cand_right,
                    "transaction_ids": cand_left + cand_right,
                    "amount": str(amount), "currency": currency}
        if evidence_extra:
            evidence.update(evidence_extra)
        g = add_group("AMBIGUOUS", "AMBIGUOUS", currency, ltxns, rtxns, evidence)
        add_exception("AMBIGUOUS_MATCH", "high", currency, amount,
                      {"group_id": g.id, "reason": reason,
                       "candidate_left_ids": cand_left, "candidate_right_ids": cand_right,
                       "transaction_ids": cand_left + cand_right}, g)
        return g

    # ---- Pass (a): exact 1:1 — reference token + exact signed amount + currency + date window ----
    for l in left:
        if l.id in matched_left:
            continue
        cands = [r for r in right
                 if r.id not in matched_right and r.currency == l.currency
                 and r.signed_amount == l.signed_amount
                 and _types_compatible(l.transaction_type, r.transaction_type)
                 and _days(l.transaction_at, r.transaction_at) <= tol_days
                 and _ref_match(l, r, ref_mode)]
        if not cands:
            continue
        if len(cands) == 1:
            r = cands[0]
            rivals = [x for x in left
                      if x.id != l.id and x.id not in matched_left
                      and x.currency == r.currency and x.signed_amount == r.signed_amount
                      and _types_compatible(x.transaction_type, r.transaction_type)
                      and _days(x.transaction_at, r.transaction_at) <= tol_days
                      and _ref_match(x, r, ref_mode)]
            if rivals:
                add_ambiguous_group(
                    l.currency, [l] + rivals, [r], l.signed_amount,
                    "multiple source records claim the same reference+amount settlement",
                    {"left_refs": [x.external_reference for x in [l] + rivals],
                     "right_ref": r.external_reference})
                for x in [l] + rivals:
                    add_candidate(x, r, "AMBIGUOUS", {"reason": "reference+amount is not unique"})
                continue
            shared = sorted(_shared_ref_tokens(l, r, ref_mode))
            add_group("EXACT_1_1", "CONFIRMED" if auto_exact else "SUGGESTED", l.currency, [l], [r],
                      {"matched_on": ["reference_token", "signed_amount", "currency", "date_window",
                                      "transaction_type_compatible"],
                       "reference_tokens": shared,
                       "date_tolerance_days": tol_days, "left_ref": l.external_reference,
                       "right_ref": r.external_reference, "amount": str(l.signed_amount),
                       "fee_amount": str(r.fee_amount or l.fee_amount or 0)})
        else:
            for r in cands:
                add_candidate(l, r, "AMBIGUOUS", {"reason": "multiple exact reference+amount candidates",
                                                  "amount": str(l.signed_amount)})
            add_ambiguous_group(l.currency, [l], cands, l.signed_amount,
                                f"{len(cands)} exact reference+amount candidates",
                                {"left_ref": l.external_reference,
                                 "candidate_right_refs": [c.external_reference for c in cands]})

    # ---- Pass (b): fee-adjusted 1:1 — reference token + same-direction numeric gap within fee tolerance ----
    for l in left:
        if l.id in matched_left:
            continue
        tol_fee = _fee_tolerance(rule_cfg, l.currency)
        explicit_l = l.fee_amount or Decimal(0)
        cands = []
        for r in right:
            if r.id in matched_right or r.currency != l.currency:
                continue
            if not _types_compatible(l.transaction_type, r.transaction_type):
                continue
            if _days(l.transaction_at, r.transaction_at) > tol_days:
                continue
            if not _ref_match(l, r, ref_mode):
                continue
            if not _same_sign(l.signed_amount, r.signed_amount):
                continue
            explicit = explicit_l + (r.fee_amount or Decimal(0))
            diff = abs(l.signed_amount) - abs(r.signed_amount)
            if diff <= 0 or diff < explicit:
                continue
            consumed = diff - explicit
            if consumed > tol_fee:
                continue
            cands.append((r, diff, explicit, consumed, tol_fee))
        if len(cands) == 1:
            r, diff, explicit, consumed, tol_fee = cands[0]
            rivals = 0
            for x in left:
                if x.id == l.id or x.id in matched_left or x.currency != r.currency:
                    continue
                if not _types_compatible(x.transaction_type, r.transaction_type) or not _ref_match(x, r, ref_mode):
                    continue
                if not _same_sign(x.signed_amount, r.signed_amount):
                    continue
                if _days(x.transaction_at, r.transaction_at) > tol_days:
                    continue
                xdiff = abs(x.signed_amount) - abs(r.signed_amount)
                xexplicit = (x.fee_amount or Decimal(0)) + (r.fee_amount or Decimal(0))
                if xdiff > 0 and xdiff >= xexplicit and xdiff - xexplicit <= _fee_tolerance(rule_cfg, r.currency):
                    rivals += 1
            if rivals:
                continue
            _fm = lambda v: format_money(v, l.currency)
            add_group("FEE_ADJUSTED", "SUGGESTED", l.currency, [l], [r],
                      {"matched_on": ["reference_token", "signed gross == signed net + fee (same direction)",
                                      "fee_tolerance"],
                       "equation": f"{_fm(l.signed_amount)} == {_fm(r.signed_amount)} + {_fm(diff)} (same-direction signed)",
                       "gross": _fm(l.signed_amount), "net": _fm(r.signed_amount),
                       "directions": {"left": l.direction, "right": r.direction},
                       "fee_total": _fm(diff), "left_fee": _fm(explicit_l), "right_fee": _fm(r.fee_amount or 0),
                       "explicit_fees": _fm(explicit), "fee_tolerance_consumed": _fm(consumed),
                       "fee_tolerance_amount": _fm(tol_fee),
                       "reference_tokens": sorted(_shared_ref_tokens(l, r, ref_mode)),
                       "fee_explains_difference": True}, diff)
        elif len(cands) > 1:
            for r, *_ in cands:
                add_candidate(l, r, "AMBIGUOUS", {"reason": "multiple fee-adjusted reference candidates"})
            add_ambiguous_group(l.currency, [l], [c[0] for c in cands], l.signed_amount,
                                "multiple fee-adjusted candidates for the same reference token")
        # Same-reference discrepancy hint for a row neither exact nor fee-matched
        if l.id not in matched_left:
            same_ref = [r for r in right if r.id not in matched_right and r.currency == l.currency
                        and _ref_match(l, r, ref_mode)
                        and _same_sign(l.signed_amount, r.signed_amount)
                        and _types_compatible(l.transaction_type, r.transaction_type)]
            if same_ref and same_ref[0].signed_amount != l.signed_amount:
                r0 = same_ref[0]
                add_exception("FEE_DISCREPANCY" if (l.fee_amount or r0.fee_amount) else "AMOUNT_DISCREPANCY",
                              "medium", l.currency, l.signed_amount - r0.signed_amount,
                              {"left_id": l.id, "right_id": r0.id, "left_amount": str(l.signed_amount),
                               "right_amount": str(r0.signed_amount), "left_fee": str(l.fee_amount or 0),
                               "right_fee": str(r0.fee_amount or 0),
                               "difference": str(l.signed_amount - r0.signed_amount)})

    # ---- Refund / reversal / chargeback linkage (explicit inverse effect + reference token) ----
    for r in right:
        if r.id in matched_right:
            continue
        if not has_refund_intent(r):
            continue
        cands = [l for l in left if l.id not in matched_left and l.currency == r.currency
                 and l.signed_amount * r.signed_amount < 0
                 and abs(l.signed_amount) == abs(r.signed_amount)
                 and _ref_match(l, r, ref_mode)]
        if len(cands) == 1:
            l = cands[0]
            if r.transaction_type == "refund":
                cls = "REFUND_LINKED"
            elif r.transaction_type == "reversal":
                cls = "REVERSAL_LINKED"
            elif r.transaction_type == "chargeback":
                cls = "CHARGEBACK_LINKED"
            else:
                cls = "REFUND_LINKED"
            add_group(cls, "SUGGESTED", l.currency, [l], [r],
                      {"matched_on": ["reference_token", "opposite canonical direction",
                                      "equal magnitude", "refund_intent"],
                       "linked_via": sorted(_shared_ref_tokens(l, r, ref_mode)),
                       "left_amount": format_money(l.signed_amount, l.currency),
                       "right_amount": format_money(r.signed_amount, r.currency),
                       "refund_text_detected": r.transaction_type not in ("refund", "reversal", "chargeback"),
                       "note": "refund/reversal linked by validated reference token + opposite canonical direction; not treated as duplicate"})
        elif len(cands) > 1:
            add_ambiguous_group(r.currency, cands, [r], r.signed_amount,
                                "multiple source records match this refund/reversal reference token")

    # ---- Pass (c): grouped 1:N / N:1 — scoped by shared reference token or matching counterparty ----
    # 1:N : one left settled by multiple rights
    for l in left:
        if l.id in matched_left:
            continue
        base = [r for r in right if r.id not in matched_right and r.currency == l.currency
                and _same_sign(l.signed_amount, r.signed_amount)
                and _days(l.transaction_at, r.transaction_at) <= group_window
                and _types_compatible(l.transaction_type, r.transaction_type)]
        ref_pool = [r for r in base if _ref_match(l, r, ref_mode)]
        cp_pool = [r for r in base if _counterparty_match(l, r)]
        if ref_pool:
            pool, scope_kind = ref_pool, "shared_reference_token"
            scope_detail = sorted(set().union(*[_shared_ref_tokens(l, r, ref_mode) for r in ref_pool]))
        elif cp_pool:
            pool, scope_kind = cp_pool, "matching_counterparty"
            scope_detail = getattr(l, "counterparty", None)
        else:
            continue  # unscoped sums are only handled by the opt-in fallback
        if len(pool) < 2:
            continue
        if len(pool) > group_candidate_cap:
            pool = pool[:group_candidate_cap]
            truncated = True
        sols, trunc = _group_search(l.signed_amount, pool, max_group, search_limit)
        truncated = truncated or trunc
        if trunc:
            continue
        if sols and len(sols) == 1:
            combo = list(sols[0])
            if any(c.id in matched_right for c in combo):
                continue
            add_group("PARTIAL_SETTLEMENT_1_N", "SUGGESTED", l.currency, [l], combo,
                      {"matched_on": [scope_kind, "exact_sum"], "scope": scope_detail,
                       "confidence": "scoped",
                       "target": str(l.signed_amount),
                       "parts": [str(c.signed_amount) for c in combo],
                       "note": "grouped/partial settlement scoped by shared reference token or counterparty; requires human confirmation by default"})
        elif sols and len(sols) > 1:
            add_exception("AMBIGUOUS_MATCH", "high", l.currency, l.signed_amount,
                          {"left_id": l.id, "reason": f"{len(sols)} distinct scoped subsets sum to target; ambiguous",
                           "candidate_subsets": [[c.id for c in s] for s in sols[:10]]})

    # N:1 : multiple lefts represented by one right
    for r in right:
        if r.id in matched_right:
            continue
        base = [l for l in left if l.id not in matched_left and l.currency == r.currency
                and _same_sign(l.signed_amount, r.signed_amount)
                and _days(l.transaction_at, r.transaction_at) <= group_window
                and _types_compatible(l.transaction_type, r.transaction_type)]
        ref_pool = [l for l in base if _ref_match(l, r, ref_mode)]
        cp_pool = [l for l in base if _counterparty_match(l, r)]
        if ref_pool:
            pool, scope_kind = ref_pool, "shared_reference_token"
            scope_detail = sorted(set().union(*[_shared_ref_tokens(l, r, ref_mode) for l in ref_pool]))
        elif cp_pool:
            pool, scope_kind = cp_pool, "matching_counterparty"
            scope_detail = sorted({str(getattr(l, "counterparty", "")) for l in cp_pool})
        else:
            continue
        if len(pool) < 2:
            continue
        if len(pool) > group_candidate_cap:
            pool = pool[:group_candidate_cap]
            truncated = True
        sols, trunc = _group_search(r.signed_amount, pool, max_group, search_limit)
        truncated = truncated or trunc
        if trunc:
            continue
        if sols and len(sols) == 1:
            combo = list(sols[0])
            if any(c.id in matched_left for c in combo):
                continue
            add_group("AGGREGATED_SETTLEMENT_N_1", "SUGGESTED", r.currency, combo, [r],
                      {"matched_on": [scope_kind, "exact_sum"], "scope": scope_detail,
                       "confidence": "scoped",
                       "target": str(r.signed_amount),
                       "parts": [str(c.signed_amount) for c in combo],
                       "note": "grouped settlement scoped by shared reference token or counterparty; requires human confirmation by default"})
        elif sols and len(sols) > 1:
            add_exception("AMBIGUOUS_MATCH", "high", r.currency, r.signed_amount,
                          {"right_id": r.id, "reason": f"{len(sols)} distinct scoped subsets sum to target; ambiguous",
                           "candidate_subsets": [[c.id for c in s] for s in sols[:10]]})

    # ---- Pass (d): ambiguous amount-only collisions; Pass (e): unique amount 1:1 ----
    if rule_cfg.get("suggest_unique_amount", True):
        # (d) 1 left with >=2 identical-amount right candidates (no unique tie-breaker)
        for l in left:
            if l.id in matched_left:
                continue
            cands = [r for r in right if r.id not in matched_right and r.currency == l.currency
                     and r.signed_amount == l.signed_amount
                     and _types_compatible(l.transaction_type, r.transaction_type)
                     and _days(l.transaction_at, r.transaction_at) <= tol_days]
            if len(cands) < 2:
                continue
            ref_c = [r for r in cands if _ref_match(l, r, ref_mode)]
            if len(ref_c) == 1:
                cands = ref_c
            else:
                cp_c = [r for r in cands if _counterparty_match(l, r)]
                if len(cp_c) == 1:
                    cands = cp_c
            if len(cands) >= 2:
                for r in cands:
                    add_candidate(l, r, "AMBIGUOUS",
                                  {"reason": "multiple identical-amount candidates; no unique reference/counterparty tie-breaker",
                                   "amount": str(l.signed_amount)})
                add_ambiguous_group(
                    l.currency, [l], cands, l.signed_amount,
                    f"{len(cands)} identical-amount candidates (amount+currency+date window) "
                    f"with no unique reference/counterparty tie-breaker",
                    {"left_ref": l.external_reference,
                     "candidate_right_refs": [c.external_reference for c in cands]})
        # (d) symmetric: 1 right with >=2 identical-amount left candidates
        for r in right:
            if r.id in matched_right:
                continue
            cands_l = [l for l in left if l.id not in matched_left and l.currency == r.currency
                       and l.signed_amount == r.signed_amount
                       and _types_compatible(l.transaction_type, r.transaction_type)
                       and _days(l.transaction_at, r.transaction_at) <= tol_days]
            if len(cands_l) < 2:
                continue
            ref_c = [l for l in cands_l if _ref_match(l, r, ref_mode)]
            if len(ref_c) == 1:
                cands_l = ref_c
            else:
                cp_c = [l for l in cands_l if _counterparty_match(l, r)]
                if len(cp_c) == 1:
                    cands_l = cp_c
            if len(cands_l) >= 2:
                for l in cands_l:
                    add_candidate(l, r, "AMBIGUOUS",
                                  {"reason": "multiple identical-amount source candidates; no unique reference/counterparty tie-breaker",
                                   "amount": str(r.signed_amount)})
                add_ambiguous_group(
                    r.currency, cands_l, [r], r.signed_amount,
                    f"{len(cands_l)} identical-amount source candidates (amount+currency+date window) "
                    f"with no unique reference/counterparty tie-breaker",
                    {"right_ref": r.external_reference,
                     "candidate_left_refs": [c.external_reference for c in cands_l]})
        # (e) unique amount 1:1 (never auto-confirm)
        for l in left:
            if l.id in matched_left:
                continue
            cands = [r for r in right if r.id not in matched_right and r.currency == l.currency
                     and r.signed_amount == l.signed_amount
                     and _types_compatible(l.transaction_type, r.transaction_type)
                     and _days(l.transaction_at, r.transaction_at) <= tol_days]
            if len(cands) != 1:
                continue
            r = cands[0]
            rivals = [x for x in left if x.id != l.id and x.id not in matched_left
                      and x.currency == r.currency and x.signed_amount == r.signed_amount
                      and _types_compatible(x.transaction_type, r.transaction_type)
                      and _days(x.transaction_at, r.transaction_at) <= tol_days]
            if rivals:
                continue
            add_candidate(l, r, "SUGGESTED_UNIQUE_AMOUNT",
                          {"reason": "unique amount+currency+date candidate; reference differs",
                           "left_ref": l.external_reference, "right_ref": r.external_reference})
            add_group("SUGGESTED_UNIQUE_AMOUNT", "SUGGESTED", l.currency, [l], [r],
                      {"matched_on": ["amount", "currency", "date_window"],
                       "confidence": "amount-only unique",
                       "left_ref": l.external_reference, "right_ref": r.external_reference,
                       "note": "unique amount+currency+date candidate; no reference match; requires human confirmation"})

    # ---- Pass (f): unscoped exact-sum fallback (OPT-IN, lowest priority, guarded) ----
    if allow_unscoped:
        def _fb_ok(t):
            return (t.transaction_type not in ("refund", "reversal", "chargeback", "fee", "adjustment")
                    and not has_refund_intent(t))

        fallback_evidence = {"matched_on": ["unscoped_exact_sum_fallback"], "confidence": "low",
                             "requires_human_confirmation": True, "unlinked": True,
                             "note": "unscoped exact-sum fallback (low confidence, unlinked); requires human confirmation"}
        for l in left:
            if l.id in matched_left or not _fb_ok(l):
                continue
            pool = [r for r in right if r.id not in matched_right and r.currency == l.currency
                    and _same_sign(l.signed_amount, r.signed_amount)
                    and _days(l.transaction_at, r.transaction_at) <= group_window
                    and _types_compatible(l.transaction_type, r.transaction_type)
                    and _fb_ok(r)]
            if len(pool) > group_candidate_cap:
                pool = pool[:group_candidate_cap]; truncated = True
            if len(pool) < 2:
                continue
            sols, trunc = _group_search(l.signed_amount, pool, max_group, search_limit)
            truncated = truncated or trunc
            if trunc:
                continue
            if sols and len(sols) == 1:
                combo = list(sols[0])
                if any(c.id in matched_right for c in combo):
                    continue
                add_group("PARTIAL_SETTLEMENT_1_N", "SUGGESTED", l.currency, [l], combo,
                          {**fallback_evidence, "target": str(l.signed_amount),
                           "parts": [str(c.signed_amount) for c in combo]})
            elif sols and len(sols) > 1:
                add_exception("AMBIGUOUS_MATCH", "high", l.currency, l.signed_amount,
                              {"left_id": l.id, "reason": f"{len(sols)} distinct unscoped subsets sum to target; ambiguous"})
        for r in right:
            if r.id in matched_right or not _fb_ok(r):
                continue
            pool = [l for l in left if l.id not in matched_left and l.currency == r.currency
                    and _same_sign(l.signed_amount, r.signed_amount)
                    and _days(l.transaction_at, r.transaction_at) <= group_window
                    and _types_compatible(l.transaction_type, r.transaction_type)
                    and _fb_ok(l)]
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
                          {**fallback_evidence, "target": str(r.signed_amount),
                           "parts": [str(c.signed_amount) for c in combo]})
            elif sols and len(sols) > 1:
                add_exception("AMBIGUOUS_MATCH", "high", r.currency, r.signed_amount,
                              {"right_id": r.id, "reason": f"{len(sols)} distinct unscoped subsets sum to target; ambiguous"})

    # ---- Leftovers: exceptions (nothing hidden) ----
    ref_any_currency = defaultdict(list)
    for r in right:
        ref_any_currency[_norm_ref(r.external_reference, ref_mode)].append(r)
    for l in left:
        if l.id not in matched_left:
            hint = None
            for r in right:
                if r.currency == l.currency and r.id not in matched_right \
                        and _norm_ref(r.external_reference, ref_mode) == _norm_ref(l.external_reference, ref_mode) \
                        and r.signed_amount == l.signed_amount:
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
    # currency mismatch: same reference exists only in another currency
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
