"""Exact financial arithmetic + currency metadata service.

Single source of truth for currency scales is the ``currencies`` DB table
(versioned rows). Write paths (import, adjustments) MUST validate through the
DB-backed scale lookup (`load_currency_scales` / `currency_scale(code, db=...)`).
`SEED_MINOR_UNITS` below is only (a) bootstrap data inserted into the table at
startup/migration if missing, and (b) a display-formatting fallback for values
already validated at write time. Scales are ISO 4217 minor units.
"""
from __future__ import annotations
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SEED_MINOR_UNITS: dict[str, int] = {
    "USD": 2, "EUR": 2, "GBP": 2, "CHF": 2, "CAD": 2, "AUD": 2, "NZD": 2,
    "JPY": 0, "KRW": 0, "VND": 0, "BHD": 3, "JOD": 3, "KWD": 3, "OMR": 3, "TND": 3,
    "INR": 2, "BRL": 2, "MXN": 2, "SGD": 2, "HKD": 2, "ZAR": 2, "PLN": 2,
    "SEK": 2, "NOK": 2, "DKK": 2, "CZK": 2, "HUF": 2, "ILS": 2,
    # MENA / target markets (ISO 4217 minor units)
    "AED": 2, "SAR": 2, "QAR": 2, "DZD": 2, "EGP": 2, "MAD": 2, "TRY": 2, "CNY": 2,
}
# Backwards-compatible alias (startup seeding).
CURRENCY_MINOR_UNITS = SEED_MINOR_UNITS
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
METADATA_PROVENANCE = "ISO 4217 minor units (seed v1)"
MAX_SIGNIFICANT_DIGITS = 38  # NUMERIC(38,10) column bound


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


def quantize_money(value: Decimal, currency: str, db=None, scales: dict | None = None) -> Decimal:
    """Quantize to minor units (ROUND_HALF_UP).

    ONLY for derived display/totals of already-validated amounts. Raw evidence
    must go through validate_amount_for_currency(), which rejects instead."""
    if isinstance(value, float):
        raise FinancialError("float is forbidden for financial amounts")
    q = Decimal(1).scaleb(-currency_scale(currency, db=db, scales=scales))
    return Decimal(value).quantize(q, rounding=ROUND_HALF_UP)


def _check_overflow(v: Decimal) -> None:
    if len(v.as_tuple().digits) > MAX_SIGNIFICANT_DIGITS or abs(v) >= Decimal(10) ** 38:
        raise FinancialError(f"amount {v} exceeds NUMERIC(38) capacity")


def parse_decimal_text(text: object, *, decimal_sep: str = ".", thousands_sep: str = ",") -> Decimal:
    """Parse an amount from source text using an explicit profile. Never guesses
    separators: the profile declares them. Rejects floats and sci-notation."""
    if isinstance(text, bool):
        raise FinancialError("invalid amount type")
    if isinstance(text, float):
        raise FinancialError("float input forbidden; pass source text or Decimal")
    if isinstance(text, Decimal):
        return text
    if isinstance(text, int):
        return Decimal(text)
    if text is None:
        raise FinancialError("missing amount")
    s = str(text).strip()
    if not s:
        raise FinancialError("empty amount")
    neg = False
    if s.startswith("(") and s.endswith(")"):  # accounting negative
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
    """Parse and REQUIRE exact representability at the currency scale.
    No silent rounding of evidence or adjustments — ever."""
    v = parse_decimal_text(text, decimal_sep=decimal_sep, thousands_sep=thousands_sep)
    _check_overflow(v)
    scale = currency_scale(currency, db=db, scales=scales)
    q = Decimal(1).scaleb(-scale)
    quantized = v.quantize(q, rounding=ROUND_HALF_UP)
    if quantized != v:
        raise FinancialError(
            f"amount {v} is not representable in {currency} (scale {scale}); refusing silent rounding")
    return quantized


def sum_by_currency(items) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for amt, cur in items:
        if isinstance(amt, float):
            raise FinancialError("float in sum")
        out[cur] = out.get(cur, Decimal(0)) + Decimal(amt)
    return out


def format_money(v: Decimal, currency: str, db=None, scales: dict | None = None) -> str:
    scale = currency_scale(currency, db=db, scales=scales)
    return f"{quantize_money(Decimal(v), currency, db=db, scales=scales):.{scale}f}"
