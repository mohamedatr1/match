import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decimal import Decimal
import pytest
from hypothesis import given, strategies as st
from app.financial import (FinancialError, parse_decimal_text, quantize_money,
                           validate_amount_for_currency)


def test_exact_decimal_addition_no_float_error():
    assert Decimal("0.10") + Decimal("0.20") == Decimal("0.30")
    assert validate_amount_for_currency("0.10", "USD") + validate_amount_for_currency("0.20", "USD") == Decimal("0.30")


def test_float_rejected():
    with pytest.raises(FinancialError):
        parse_decimal_text(0.1)
    with pytest.raises(FinancialError):
        quantize_money(1.5, "USD")


def test_locale_separators_explicit():
    assert parse_decimal_text("1.234,56", decimal_sep=",", thousands_sep=".") == Decimal("1234.56")
    assert parse_decimal_text("1,234.56", decimal_sep=".", thousands_sep=",") == Decimal("1234.56")
    assert parse_decimal_text("(12.34)") == Decimal("-12.34")
    assert parse_decimal_text("-99.00") == Decimal("-99.00")


def test_currency_scale_enforced_no_silent_rounding():
    assert validate_amount_for_currency("100", "JPY") == Decimal("100")
    with pytest.raises(FinancialError):
        validate_amount_for_currency("100.50", "JPY")  # JPY has 0 minor units
    with pytest.raises(FinancialError):
        validate_amount_for_currency("10.005", "USD")  # would require rounding
    assert validate_amount_for_currency("1.234", "BHD") == Decimal("1.234")  # 3 minor units


def test_invalid_currency_and_text_rejected():
    with pytest.raises(FinancialError):
        validate_amount_for_currency("10.00", "US")
    with pytest.raises(FinancialError):
        validate_amount_for_currency("10.00", "XXX")  # no metadata
    with pytest.raises(FinancialError):
        parse_decimal_text("abc")
    with pytest.raises(FinancialError):
        parse_decimal_text("1e5")  # scientific notation refused for evidence


@given(st.decimals(min_value=-100000, max_value=100000, places=2))
def test_quantize_idempotent_property(v):
    q = quantize_money(v, "USD")
    assert quantize_money(q, "USD") == q
    assert q == q.quantize(Decimal("0.01"))
