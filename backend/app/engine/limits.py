"""Лимиты сделки (ТЗ, «Лимиты сделки»): срок и сумма в рассрочку.

Тарифы убраны (решение владельца 05.12.2026): CRM тариф не присылает, у
«Базового» взнос 0%, а лимит суммы у всех тарифов общий — подбор другого
тарифа ничего не менял, а причина отказа звучала как «не проходит ни по
одному тарифу». Теперь отказ называет, что именно вне лимита, с фактическим
значением и порогом (сработавшее «правило» — для текста оператору, см.
config/status_mapping.yaml, reason_notes)."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.engine.schema import LimitsConfig


@dataclass(frozen=True)
class DealLimitsOutcome:
    passed: bool
    reason_code: str | None = None
    # Сработавшие лимиты в виде сериализованных правил (как у движка правил):
    # id, field, op, expected, actual, reason — текст оператору по reason.
    triggered_rules: list[dict[str, Any]] = field(default_factory=list)


def _rule(rule_id: str, field_name: str, op: str, expected: Any, actual: Any, reason: str) -> dict[str, Any]:
    return {
        "id": rule_id, "field": field_name, "op": op, "expected": expected, "actual": actual,
        "reason": reason, "action": "reject", "freeze": False,
    }


def evaluate_deal_limits(
    *, goods_price: Decimal, down_payment: Decimal, term_months: int, limits: LimitsConfig,
) -> DealLimitsOutcome:
    """Сумма в рассрочку = цена − первый взнос; она и срок должны быть в
    пределах limits. Нарушение — отказ: срок — TERM_OUT_OF_RANGE, сумма —
    AMOUNT_OUT_OF_RANGE, в triggered_rules — что именно и насколько."""
    if term_months < limits.term_min:
        return DealLimitsOutcome(
            passed=False, reason_code="TERM_OUT_OF_RANGE",
            triggered_rules=[_rule("term_min", "deal.term_months", "gte", limits.term_min, term_months, "TERM_BELOW_MIN")],
        )
    if term_months > limits.term_max:
        return DealLimitsOutcome(
            passed=False, reason_code="TERM_OUT_OF_RANGE",
            triggered_rules=[_rule("term_max", "deal.term_months", "lte", limits.term_max, term_months, "TERM_ABOVE_MAX")],
        )

    financed = goods_price - down_payment
    if financed < limits.amount_min:
        return DealLimitsOutcome(
            passed=False, reason_code="AMOUNT_OUT_OF_RANGE",
            triggered_rules=[
                _rule("amount_min", "deal.financed_amount", "gte", float(limits.amount_min), float(financed), "AMOUNT_BELOW_MIN"),
            ],
        )
    if financed > limits.amount_max:
        return DealLimitsOutcome(
            passed=False, reason_code="AMOUNT_OUT_OF_RANGE",
            triggered_rules=[
                _rule("amount_max", "deal.financed_amount", "lte", float(limits.amount_max), float(financed), "AMOUNT_ABOVE_MAX"),
            ],
        )
    return DealLimitsOutcome(passed=True)
