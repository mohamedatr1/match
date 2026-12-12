"""Exact financial arithmetic. Floats are rejected at every boundary."""
from __future__ import annotations
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

# ISO 4217 minor units (subset required by seed + tests; extend via Currency table).
CURRENCY_MINOR_UNITS: dict[str, int] = {
    "USD": 2, "EUR": 2, "GBP": 2, "CHF": 2, "CAD": 2, "AUD": 2, "NZD": 2,
    "JPY": 0, "KRW": 0, "VND": 0, "BHD": 3, "JOD": 3, "KWD": 3, "OMR": 3,
    "INR": 2, "BRL": 2, "MXN": 2, "SGD": 2, "HKD": 2, "ZAR": 2, "PLN": 2,
    "SEK": 2, "NOK": 2, "DKK": 2, "CZK": 2, "HUF": 2, "ILS": 2,
}
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class FinancialError(ValueError):
    pass


def currency_scale(code: str) -> int:
    if not CURRENCY_RE.match(code or ""):
        raise FinancialError(f"Invalid currency code: {code!r}")
    if code not in CURRENCY_MINOR_UNITS:
        raise FinancialError(f"Unknown currency code (no metadata): {code!r}")
    return CURRENCY_MINOR_UNITS[code]


def quantize_money(value: Decimal, currency: str) -> Decimal:
    """Quantize to the currency's minor unit using ROUND_HALF_UP (explicit policy)."""
    if isinstance(value, float):
        raise FinancialError("float is forbidden for financial amounts")
    q = Decimal(1).scaleb(-currency_scale(currency))
    return Decimal(value).quantize(q, rounding=ROUND_HALF_UP)


_NUM_RE = re.compile(r"^-?\d[\d\s.,]*$")


def parse_decimal_text(text: object, *, decimal_sep: str = ".", thousands_sep: str = ",") -> Decimal:
    """Parse an amount from source text using an explicit profile. Never guesses
    separators: the profile declares them. Rejects floats and sci-notation."""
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
    # Remove currency symbols/letters only at edges check: keep strict numeric body.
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


def validate_amount_for_currency(text: object, currency: str, *, decimal_sep=".", thousands_sep=",") -> Decimal:
    """Parse and ensure the value is exactly representable at currency scale
    (no silent rounding of imported evidence)."""
    v = parse_decimal_text(text, decimal_sep=decimal_sep, thousands_sep=thousands_sep)
    scale = currency_scale(currency)
    q = quantize_money(v, currency)
    if q != v:
        # e.g. 10.005 USD or 100.5 JPY: imported evidence must not be silently changed.
        raise FinancialError(
            f"amount {v} is not representable in {currency} (scale {scale}); refusing silent rounding")
    return q


def sum_by_currency(items) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for amt, cur in items:
        if isinstance(amt, float):
            raise FinancialError("float in sum")
        out[cur] = out.get(cur, Decimal(0)) + Decimal(amt)
    return out


def format_money(v: Decimal, currency: str) -> str:
    return f"{quantize_money(Decimal(v), currency):.{currency_scale(currency)}f}"
