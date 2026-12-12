"""Exact financial arithmetic + currency metadata service.

PRECISION CONTRACT (single contract for app + database + exports):
- Database: NUMERIC(38,10) — at most 38 significant digits, scale ≤ 10,
  at most 28 integer digits. We never promise more than the DB can store.
- Currency scales (DB `currencies` table, ISO 4217): 0, 2, or 3 minor units.
- Inputs: exact representability at the currency scale is REQUIRED
  (reject, never round) and integer digits ≤ 28, total significant digits ≤ 38.
- Arithmetic: all financial math runs under FINANCIAL_CONTEXT (prec=50,
  ROUND_HALF_UP) via localcontext — never the ambient prec-28 default, which
  would silently round 30-digit amounts and raise InvalidOperation on quantize.
- Rounding exists ONLY at defined boundaries: quantize_money() for derived
  display/totals of already-validated values. Evidence is never rounded.

Single source of truth for scales is the `currencies` DB table (versioned).
`SEED_MINOR_UNITS` is bootstrap data inserted at startup if missing, plus a
display-formatting fallback for already-validated values.
"""
from __future__ import annotations
import re
from decimal import Context, Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

SEED_MINOR_UNITS: dict[str, int] = {
    "USD": 2, "EUR": 2, "GBP": 2, "CHF": 2, "CAD": 2, "AUD": 2, "NZD": 2,
    "JPY": 0, "KRW": 0, "VND": 0, "BHD": 3, "JOD": 3, "KWD": 3, "OMR": 3, "TND": 3,
    "INR": 2, "BRL": 2, "MXN": 2, "SGD": 2, "HKD": 2, "ZAR": 2, "PLN": 2,
    "SEK": 2, "NOK": 2, "DKK": 2, "CZK": 2, "HUF": 2, "ILS": 2,
    "AED": 2, "SAR": 2, "QAR": 2, "DZD": 2, "EGP": 2, "MAD": 2, "TRY": 2, "CNY": 2,
}
CURRENCY_MINOR_UNITS = SEED_MINOR_UNITS
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
METADATA_PROVENANCE = "ISO 4217 minor units (seed v1)"
MAX_SIGNIFICANT_DIGITS = 38
MAX_INTEGER_DIGITS = 28  # NUMERIC(38,10): 38 - 10
MAX_SCALE_DIGITS = 10
FINANCIAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_UP)


class FinancialError(ValueError):
    pass


def load_currency_scales(db) -> dict[str, int]:
    """Authoritative scales from the DB Currency table."""
    from sqlalchemy import select as _select
    from .models import Currency as _Currency
    rows = db.execute(_select(_Currency)).scalars().all()
    return {r.code: int(r.minor_units) for r in rows}


def currency_metadata_version(db) -> int:
    from sqlalchemy import func, select as _select
    from .models import Currency as _Currency
    v = db.execute(_select(func.max(_Currency.metadata_version))).scalar()
    return int(v or 1)


def currency_scale(code: str, db=None, scales: dict | None = None) -> int:
    if not CURRENCY_RE.match(code or ""):
        raise FinancialError(f"Invalid currency code: {code!r}")
    if scales is not None:
        if code not in scales:
            raise FinancialError(f"Unknown currency code (no metadata): {code!r}")
        return int(scales[code])
    if db is not None:
        from .models import Currency as _Currency
        row = db.get(_Currency, code)
        if row is None:
            raise FinancialError(f"Unknown currency code (no metadata): {code!r}")
        return int(row.minor_units)
    if code not in SEED_MINOR_UNITS:
        raise FinancialError(f"Unknown currency code (no metadata): {code!r}")
    return SEED_MINOR_UNITS[code]


def _integer_digits(v: Decimal) -> int:
    if v == 0:
        return 0
    return max(v.adjusted() + 1, 0)


def _check_capacity(v: Decimal) -> None:
    if not isinstance(v, Decimal) or not v.is_finite():
        raise FinancialError(f"amount must be a finite Decimal: {v!r}")
    if _integer_digits(v) > MAX_INTEGER_DIGITS:
        raise FinancialError(f"amount {v} exceeds supported integer digits ({MAX_INTEGER_DIGITS} for NUMERIC(38,10))")
    if len(v.as_tuple().digits) > MAX_SIGNIFICANT_DIGITS:
        raise FinancialError(f"amount {v} exceeds supported precision ({MAX_SIGNIFICANT_DIGITS} significant digits)")
    if -v.as_tuple().exponent > MAX_SCALE_DIGITS:
        raise FinancialError(f"amount {v} exceeds supported scale ({MAX_SCALE_DIGITS} fractional digits)")


def quantize_money(value: Decimal, currency: str, db=None, scales: dict | None = None) -> Decimal:
    """Quantize to minor units (ROUND_HALF_UP) under FINANCIAL_CONTEXT.
    ONLY for derived display/totals of already-validated amounts."""
    if isinstance(value, float):
        raise FinancialError("float is forbidden for financial amounts")
    v = Decimal(value)
    _check_capacity(v)
    scale = currency_scale(currency, db=db, scales=scales)
    q = Decimal(1).scaleb(-scale)
    with localcontext(FINANCIAL_CONTEXT):
        return v.quantize(q, rounding=ROUND_HALF_UP)


def financial_subtract(a: Decimal, b: Decimal) -> Decimal:
    with localcontext(FINANCIAL_CONTEXT):
        return Decimal(a) - Decimal(b)


def parse_decimal_text(text: object, *, decimal_sep: str = ".", thousands_sep: str = ",") -> Decimal:
    """Parse an amount from source text using an explicit profile. Never guesses
    separators: the profile declares them. Rejects floats and sci-notation."""
    if isinstance(text, bool):
        raise FinancialError("invalid amount type")
    if isinstance(text, float):
        raise FinancialError("float input forbidden; pass source text or Decimal")
    if isinstance(text, Decimal):
        if not text.is_finite():
            raise FinancialError("amount must be finite (NaN/Infinity rejected)")
        return text
    if isinstance(text, int):
        return Decimal(text)
    if text is None:
        raise FinancialError("missing amount")
    s = str(text).strip()
    if not s:
        raise FinancialError("empty amount")
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    if s[0] in "+-":
        neg = neg or s[0] == "-"
        s = s[1:].strip()
    s = s.replace("\u00a0", "").replace(" ", thousands_sep if thousands_sep == " " else " ")
    body = s.replace(thousands_sep, "") if thousands_sep else s
    if decimal_sep != ".":
        body = body.replace(decimal_sep, ".")
    if not re.fullmatch(r"\d+(\.\d+)?", body):
        raise FinancialError(f"invalid numeric amount: {text!r}")
    try:
        val = Decimal(body)
    except InvalidOperation as exc:
        raise FinancialError(f"invalid decimal: {text!r}") from exc
    return -val if neg else val


def validate_amount_for_currency(text: object, currency: str, *, decimal_sep=".", thousands_sep=",",
                                 db=None, scales: dict | None = None) -> Decimal:
    """Parse and REQUIRE exact representability + DB capacity. No silent rounding."""
    v = parse_decimal_text(text, decimal_sep=decimal_sep, thousands_sep=thousands_sep)
    _check_capacity(v)
    scale = currency_scale(currency, db=db, scales=scales)
    q = Decimal(1).scaleb(-scale)
    with localcontext(FINANCIAL_CONTEXT):
        quantized = v.quantize(q, rounding=ROUND_HALF_UP)
    if quantized != v:
        raise FinancialError(
            f"amount {v} is not representable in {currency} (scale {scale}); refusing silent rounding")
    return quantized


def sum_by_currency(items) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    with localcontext(FINANCIAL_CONTEXT):
        for amt, cur in items:
            if isinstance(amt, float):
                raise FinancialError("float in sum")
            out[cur] = out.get(cur, Decimal(0)) + Decimal(amt)
    return out


def format_money(v: Decimal, currency: str, db=None, scales: dict | None = None) -> str:
    scale = currency_scale(currency, db=db, scales=scales)
    return f"{quantize_money(Decimal(v), currency, db=db, scales=scales):.{scale}f}"
