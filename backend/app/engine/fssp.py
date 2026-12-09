"""Разбор производств ФССП по типу и сумме (T09, ТЗ «ФССП»): штрафы ГИБДД —
шум, взыскание по кредитному договору — сильный сигнал. Чистые функции, без
БД и сети — классификация полностью в конфиге (sources.fssp.classification),
правится по живым данным без изменения кода."""

import re
from decimal import Decimal
from typing import Any

from app.engine.schema import FsspCategory, FsspClassificationRule


def _normalize(text: str) -> str:
    """Как у рейтинга клиента (client_rating._words): регистр, ё/е, точки,
    дефисы и лишние пробелы не важны — «Адм.штраф» совпадёт с «адм. штраф»."""
    return " ".join(re.sub(r"[^0-9a-zа-я]+", " ", text.lower().replace("ё", "е")).split())


def classify_production(subject_text: str, rules: list[FsspClassificationRule]) -> FsspCategory:
    """Первое правило, чья подстрока встречается в описании производства,
    побеждает (сравнение после _normalize). Ничего не подошло -> OTHER (не
    шум, но и не кредитный долг — по умолчанию не теряется, просто не
    усиливает сигнал)."""
    text = _normalize(subject_text)
    for rule in rules:
        for pattern in rule.match:
            needle = _normalize(pattern)
            if needle and needle in text:
                return rule.category
    return FsspCategory.OTHER


def summarize_productions(
    productions: list[dict[str, Any]], rules: list[FsspClassificationRule]
) -> dict[str, Any]:
    """productions — сырой разбор ответа ФССП: [{"subject": str, "amount": ...}].
    credit_debt_amount/total_amount/count намеренно не учитывают NOISE — иначе
    накопленные мелкие штрафы ГИБДД шумели бы в признаке для ручного разбора
    (features.fssp_total_amount, soft_rule fssp_minor).

    Суммируем в Decimal (правило 5 CLAUDE.md), но признаки для движка правил —
    float: features.* сравниваются оператором gt/between с числами из YAML
    (см. app.engine.rules._apply_operator) и хранятся в JSONB feature_snapshots,
    для которого Decimal не сериализуется без потерь по умолчанию. Сырые суммы
    из ответа ФССП остаются Decimal-строками в checks.response_raw/parsed
    (правило 3) — это единственное место, где точность обязательна."""
    credit_debt_amount = Decimal("0")
    total_amount = Decimal("0")
    count = 0

    for production in productions:
        category = classify_production(str(production.get("subject", "")), rules)
        if category is FsspCategory.NOISE:
            continue
        amount = Decimal(str(production.get("amount", 0)))
        total_amount += amount
        count += 1
        if category is FsspCategory.CREDIT_DEBT:
            credit_debt_amount += amount

    return {
        "fssp_credit_debt_amount": float(credit_debt_amount),
        "fssp_total_amount": float(total_amount),
        "fssp_count": count,
    }
