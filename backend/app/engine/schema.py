from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Operator(StrEnum):
    EQ = "eq"
    NE = "ne"
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"
    BETWEEN = "between"
    IN = "in"
    NOT_IN = "not_in"
    IS_NULL = "is_null"


_LIST_OPERATORS = (Operator.IN, Operator.NOT_IN)


class RuleDef(BaseModel):
    """Одно правило из hard_stops / stage_b_pre_bki / soft_rules.

    Доступ к полю — по пути через точку (checks.mvd.status, features.pti),
    см. app.engine.rules.get_field.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    field: str
    op: Operator
    value: Any = None
    reason: str | None = None
    action: str | None = None
    freeze: bool = False

    @model_validator(mode="after")
    def _check_value_shape(self) -> "RuleDef":
        if self.op is Operator.IS_NULL:
            if self.value is not None:
                raise ValueError(f"rule {self.id!r}: op 'is_null' не принимает value")
            return self

        if self.value is None:
            raise ValueError(f"rule {self.id!r}: op {self.op!r} требует value")

        if self.op is Operator.BETWEEN:
            if not isinstance(self.value, list) or len(self.value) != 2:
                raise ValueError(f"rule {self.id!r}: op 'between' требует value из двух элементов")
        elif self.op in _LIST_OPERATORS:
            if not isinstance(self.value, list) or not self.value:
                raise ValueError(f"rule {self.id!r}: op {self.op!r} требует непустой список value")
        return self


class OcrConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_confidence_key_fields: float = Field(ge=0, le=1)


class LimitsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_min: Decimal
    amount_max: Decimal
    term_min: int
    term_max: int
    pti_max: float
    # T22: pti_max — порог отказа и для ПДН по КИ (после БКИ), а не только
    # для заявленного ПДН до БКИ (ТЗ, «Начальные значения»: «ПДН, отказ —
    # выше 60%»). False — как было до T22 (старые версии правил): по КИ
    # действует только ручная проверка из soft_rules.
    pti_max_applies_to_credit_history: bool = False
    declared_income_cap: Decimal
    # Наценка — доля от суммы рассрочки (0.2 = 20%): запасной расчёт платежа
    # по рассрочке для ПДН, когда CRM не прислала deal.monthly_payment.
    # Раньше жила в тарифах (убраны 05.12.2026). None — версии правил до этого:
    # берётся наценка «Базового» тарифа из их tariffs.
    fallback_markup_pct: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_ranges(self) -> "LimitsConfig":
        if self.amount_min >= self.amount_max:
            raise ValueError("limits.amount_min должен быть меньше limits.amount_max")
        if self.term_min >= self.term_max:
            raise ValueError("limits.term_min должен быть меньше limits.term_max")
        return self


class BkiReportTypeConfig(BaseModel):
    """Вид отчёта БКИ, который сотрудник выбирает кнопкой (ручной запрос)."""

    model_config = ConfigDict(extra="forbid")

    label: str
    # Код вида отчёта у бюро (Спектрум Бюро, cbch.ru: reportCode 1 — полный
    # кредитный отчёт, 2 — информационная часть КИ).
    provider_code: str
    # False — в отчёте нет сведений о кредитах (информационная часть):
    # одобрить по нему нельзя, только «решение за оператором».
    allows_approval: bool = True


class BkiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cache_days: int = Field(ge=0)
    on_unavailable: str
    # Согласие на КИ действует ограниченный срок (ТЗ, «Согласия») — старше
    # этого возраста нельзя использовать для запроса, даже если поле заполнено.
    consent_max_age_days: int = Field(ge=1)
    # T11: строка in_flight старше этого возраста считается зависшей (воркер
    # упал после записи, не успев ни завершить, ни пометить сбой) — не блокирует
    # новые запросы по этому клиенту навсегда.
    in_flight_timeout_minutes: int = Field(ge=1)
    # Виды отчёта для ручного запроса (кнопки в карточке). Пусто — кнопки без
    # выбора вида не показываются (старые версии правил).
    report_types: dict[str, BkiReportTypeConfig] = Field(default_factory=dict)
    # Бюро отдаёт суммы и количества диапазонами («100000-149999»): какую
    # границу брать для ПДН и правил — lower | middle | upper (осторожнее).
    range_bound: Literal["lower", "middle", "upper"] = "upper"


class TariffConfig(BaseModel):
    """Тариф из версий правил до 05.12.2026 (тарифы убраны — решение
    владельца). Только чтобы старые версии из истории читались; в расчётах
    не участвует, кроме markup_pct «Базового» — см.
    RulesetConfig.installment_markup_pct."""

    model_config = ConfigDict(extra="forbid")

    down_payment_min_pct: float = Field(ge=0, le=1)
    requires_repeat_client: bool = False
    markup_pct: float | None = Field(default=None, ge=0)


class ScoreThresholdsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    auto_approve_above: float
    auto_reject_below: float

    @model_validator(mode="after")
    def _check_order(self) -> "ScoreThresholdsConfig":
        if self.auto_reject_below >= self.auto_approve_above:
            raise ValueError("score_thresholds.auto_reject_below должен быть меньше auto_approve_above")
        return self


class MatrixEntry(BaseModel):
    """Условие вида {amount_gt: 200000} и переопределение порогов/параметров сделки.
    Ключ when — поле [+ суффикс оператора], см. app.engine.rules.parse_matrix_key."""

    model_config = ConfigDict(extra="forbid")

    when: dict[str, Any]
    override: dict[str, Any]
    # false — строка остаётся в правилах, но не действует (решение владельца
    # 09.12.2026: ликвидность товара пока ни на что не влияет, продумаем позже).
    enabled: bool = True


class StageBCompletenessConfig(BaseModel):
    """Какие верхнеуровневые секции анкеты (ТЗ, «Анкета»: deal/employment/
    income/obligations/family/address/contact/guarantor) обязательны для
    запуска дешёвых проверок стадии Б. Поручитель сюда не входит — он
    опционален по своей природе. Проверка на уровне секций, не отдельных
    полей внутри них: формат анкеты у заказчика не описан на уровне полей
    (StageBFields.* — произвольные dict в fake_partner), детальная проверка
    была бы гаданием."""

    model_config = ConfigDict(extra="forbid")

    required_sections: list[str] = Field(min_length=1)


class AntifraudConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_applications_per_phone_30d: int = Field(ge=1)
    duplicate_window_days: int = Field(ge=1)


class RosfinmonSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name_match_min_similarity: float = Field(ge=0, le=1)


class RegistriesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_staleness_days: int = Field(ge=1)


class PassportSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Справочник кодов подразделений — hflabs/fms-unit (config/reference/fms_unit.csv,
    # см. docs/registries.md и config/reference/fms_unit.SOURCE.md).
    department_code_check_enabled: bool
    # Дата выдачи раньше года бланка (цифры 3-4 серии) или позже него больше чем
    # на N лет — флаг оператору (bланки не лежат на складе десятилетиями), не
    # автоотказ. Год бланка позже текущего года — отдельный hard_stop
    # PASSPORT_BLANK_YEAR_FUTURE (структурно невалидная серия, не порог конфига).
    blank_year_max_issue_offset_years: int = Field(ge=0)


class FsspCategory(StrEnum):
    CREDIT_DEBT = "credit_debt"  # взыскание по кредитному договору — сильный сигнал
    NOISE = "noise"  # штрафы ГИБДД и т.п. на небольшие суммы — шум
    OTHER = "other"  # не подошло ни под одно правило — не шум, но не кредитный долг


class FsspClassificationRule(BaseModel):
    """Классификация типа исполнительного производства ФССП по подстрокам в
    названии/предмете производства (ТЗ: штрафы ГИБДД — шум, взыскание по
    кредитному договору — сильный сигнал). Правила проверяются по порядку,
    выигрывает первое совпавшее (без учёта регистра); производство, не
    подошедшее ни под одно правило, получает категорию FsspCategory.OTHER.
    Формулировки — стартовые, правятся по живым данным (T09), без изменения кода."""

    model_config = ConfigDict(extra="forbid")

    category: FsspCategory
    match: list[str] = Field(min_length=1)


class FsspSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classification: list[FsspClassificationRule] = Field(default_factory=list)


class SourcesConfig(BaseModel):
    """Пороги локальных источников стадии А, шаг 2 (ТЗ, «Источники данных», T08)
    и классификация ФССП, шаг 3 (T09). Таймауты/повторы внешних источников —
    технические, не бизнес-параметры, см. app.config.Settings."""

    model_config = ConfigDict(extra="forbid")

    rosfinmon: RosfinmonSourceConfig
    registries: RegistriesConfig
    passport: PassportSourceConfig
    fssp: FsspSourceConfig


class DashboardConfig(BaseModel):
    """Пороги для ФОРМУЛИРОВОК аналитики (T17, часть 5, ваше явное указание:
    порог — ключ конфига, не константа в коде фронта/бэкенда). Не влияет ни
    на одно решение по заявке — только на то, какой заголовок-вывод показать
    на графике «Недоступность источников»."""

    model_config = ConfigDict(extra="forbid")

    # Доля source_unavailable, начиная с которой источник считается проблемным
    # («Чаще всего недоступен …»); ниже — «Источники работают стабильно».
    source_unavailable_warn_threshold: float = Field(ge=0, le=1, default=0.05)


# --- T23: рейтинг клиента («Рейтинг клиента.docx» от заказчика) -----------------
# Экспертная скоркарта заказчика: баллы по возрасту, контактам, работе и
# прописке складываются в одну сумму. ПОКА ИНФОРМАЦИОННО — показывается в
# карточке заявки, на решение не влияет: пороги суммы (с какой одобрять /
# отказывать) заказчик ещё не назвал (affects_decision — задел, сейчас false).


class RatingAgeBand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: int = Field(ge=0)
    max: int = Field(ge=0)
    points: int
    # Баллы, если поручитель есть («до 21: −500, с поручителем 0»).
    points_with_guarantor: int | None = None
    requires_guarantor: bool = False


class RatingContactRule(BaseModel):
    """Правило по контактам из анкеты. Применяется ПЕРВОЕ подошедшее по порядку."""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    points: int
    age_min: int | None = None
    age_max: int | None = None
    has_all: list[str] = Field(default_factory=list)  # все эти виды контактов есть
    has_any: list[str] = Field(default_factory=list)  # хотя бы один есть
    lacks: list[str] = Field(default_factory=list)  # ни одного из этих нет
    only: list[str] = Field(default_factory=list)  # все контакты — только из этих видов


class RatingWorkCategory(BaseModel):
    """Категория работы. Первая подошедшая по порядку: по словам в месте
    работы/должности (начало слова) или по типу занятости из анкеты."""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    points: int
    keywords: list[str] = Field(default_factory=list)
    employment_types: list[str] = Field(default_factory=list)


class RatingPlaceGroup(BaseModel):
    """Группа мест прописки (города/районы/сёла). Совпадение — целым словом или
    фразой в адресе регистрации из паспорта. Первая подошедшая по порядку."""

    model_config = ConfigDict(extra="forbid")

    label: str
    points: int | None = None  # None — у группы нет баллов (отказная прописка)
    places: list[str] = Field(min_length=1)
    requires_guarantor: bool = False
    refused: bool = False


class RatingGuarantorProductRule(BaseModel):
    """Автозапрос поручителя по товару: категория + сумма + возраст."""

    model_config = ConfigDict(extra="forbid")

    label: str
    goods_category_codes: list[str] = Field(min_length=1)
    financed_amount_min: Decimal
    age_max: int


class ClientRatingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    affects_decision: bool = False
    age_bands: list[RatingAgeBand] = Field(min_length=1)
    contact_relations: dict[str, str] = Field(default_factory=dict)  # код -> подпись
    contact_rules: list[RatingContactRule] = Field(default_factory=list)
    work_categories: list[RatingWorkCategory] = Field(default_factory=list)
    registration_groups: list[RatingPlaceGroup] = Field(default_factory=list)
    guarantor_product_rules: list[RatingGuarantorProductRule] = Field(default_factory=list)
    # Критерии из документа заказчика, которые ещё не считаются (ждут уточнений) —
    # только подписи для карточки, чтобы сумма не выглядела полной.
    not_yet_counted: list[str] = Field(default_factory=list)
    # Решение владельца 07.12.2026: рейтинг (сумма баллов скоркарты, как в
    # карточке: «160 из 600») ниже этого — нужен поручитель. None — по
    # рейтингу не требуем.
    guarantor_required_below: int | None = None
    # Нужен поручитель (по любой причине: рейтинг, возраст, прописка, товар), а
    # годного поручителя нет — автоматически не одобряем, только серая зона
    # (GUARANTOR_REQUIRED). False — причины только показываются в карточке.
    guarantor_required_for_approval: bool = False


class PersonChecksConfig(BaseModel):
    """Проверки человека из прошлых заявок (решение владельца 03.12.2026):
    ручные ФССП и банкротство, пройденные в другой заявке того же человека,
    карточка показывает с датой. Старше stale_after_days[источник] дней —
    плашка «устарели, можно перепроверить». На решение они не влияют ни
    свежими, ни старыми (app/engine/person_checks.py)."""

    model_config = ConfigDict(extra="forbid")

    stale_after_days: dict[Literal["fssp", "fedresurs"], Annotated[int, Field(ge=0)]] = Field(default_factory=dict)


class RulesetConfig(BaseModel):
    """Полная схема YAML-конфига правил (ТЗ, «Конфиг правил и пороги»)."""

    model_config = ConfigDict(extra="forbid")

    version: int
    comment: str | None = None
    effective_from: date

    ocr: OcrConfig
    sources: SourcesConfig
    hard_stops: list[RuleDef] = Field(default_factory=list)
    stage_b_pre_bki: list[RuleDef] = Field(default_factory=list)
    soft_rules: list[RuleDef] = Field(default_factory=list)
    limits: LimitsConfig
    # Тарифы убраны (решение владельца 05.12.2026). Ключи остаются
    # необязательными, чтобы читались версии правил из истории; на решение
    # не влияют.
    tariffs: dict[str, TariffConfig] = Field(default_factory=dict)
    default_tariff: str | None = None
    stage_b_completeness: StageBCompletenessConfig
    bki: BkiConfig
    score_thresholds: ScoreThresholdsConfig
    matrix: list[MatrixEntry] = Field(default_factory=list)
    antifraud: AntifraudConfig
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    # T16, ваше явное указание: без проверки ФССП (заявитель, и поручитель,
    # если используется) approved невозможен — максимум gray_zone с причиной
    # FSSP_NOT_CHECKED, тем же путём, что и BKI_NOT_CONFIGURED
    # (app/engine/stage_b_pipeline.py). По умолчанию true — выключить можно
    # явно новой версией конфига, не кодом (правило 2 CLAUDE.md).
    fssp_required_for_approval: bool = True
    # T23: рейтинг клиента — информационно, см. ClientRatingConfig. Необязателен:
    # версии правил до T23 его не содержат.
    client_rating: ClientRatingConfig | None = None
    # Проверки человека из прошлых заявок — срок, после которого они
    # «устарели». Необязателен: версии правил до 03.12.2026 его не содержат —
    # тогда любая перенесённая проверка считается устаревшей.
    person_checks: PersonChecksConfig | None = None


    def installment_markup_pct(self) -> float | None:
        """Наценка для запасного расчёта платежа: limits.fallback_markup_pct;
        у версий до 05.12.2026 — markup_pct тарифа по умолчанию («Базовый»).
        None — наценка не задана: платёж без данных CRM не считаем."""
        if self.limits.fallback_markup_pct is not None:
            return self.limits.fallback_markup_pct
        legacy = self.tariffs.get(self.default_tariff or "standard")
        return legacy.markup_pct if legacy is not None else None


def parse_ruleset(raw: dict[str, Any]) -> RulesetConfig:
    """Валидирует уже распарсенный YAML. Опечатка в ключе — ValidationError, не молчание."""
    return RulesetConfig.model_validate(raw)


def load_ruleset_from_yaml(path: str | Path) -> RulesetConfig:
    text = Path(path).read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    return parse_ruleset(raw)
