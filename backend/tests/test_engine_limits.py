from decimal import Decimal

from app.engine.limits import evaluate_deal_limits
from app.engine.schema import LimitsConfig

_LIMITS = LimitsConfig(
    amount_min=Decimal("15000"), amount_max=Decimal("500000"),
    term_min=3, term_max=24, pti_max=0.6, declared_income_cap=Decimal("80000"),
)


def _evaluate(**overrides):
    params = dict(goods_price=Decimal("100000"), down_payment=Decimal("0"), term_months=12, limits=_LIMITS)
    params.update(overrides)
    return evaluate_deal_limits(**params)


def test_within_limits_passes():
    outcome = _evaluate()
    assert outcome.passed is True
    assert outcome.reason_code is None
    assert outcome.triggered_rules == []


def test_term_above_max_names_actual_and_limit():
    outcome = _evaluate(term_months=36)
    assert outcome.passed is False
    assert outcome.reason_code == "TERM_OUT_OF_RANGE"
    [rule] = outcome.triggered_rules
    assert (rule["reason"], rule["actual"], rule["expected"]) == ("TERM_ABOVE_MAX", 36, 24)


def test_term_below_min():
    outcome = _evaluate(term_months=2)
    assert outcome.reason_code == "TERM_OUT_OF_RANGE"
    assert outcome.triggered_rules[0]["reason"] == "TERM_BELOW_MIN"


def test_financed_amount_above_max_names_actual_and_limit():
    outcome = _evaluate(goods_price=Decimal("700000"), down_payment=Decimal("88000"))
    assert outcome.passed is False
    assert outcome.reason_code == "AMOUNT_OUT_OF_RANGE"
    [rule] = outcome.triggered_rules
    assert (rule["reason"], rule["actual"], rule["expected"]) == ("AMOUNT_ABOVE_MAX", 612000.0, 500000.0)
    assert rule["action"] == "reject"


def test_down_payment_brings_amount_within_limit():
    outcome = _evaluate(goods_price=Decimal("600000"), down_payment=Decimal("100000"))
    assert outcome.passed is True


def test_financed_amount_below_min():
    outcome = _evaluate(goods_price=Decimal("20000"), down_payment=Decimal("10000"))
    assert outcome.reason_code == "AMOUNT_OUT_OF_RANGE"
    assert outcome.triggered_rules[0]["reason"] == "AMOUNT_BELOW_MIN"
