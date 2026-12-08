"""Оркестратор стадии Б (T10 без БКИ, T11 — БКИ и финансовые правила, ТЗ
«Конвейер» -> «Стадия Б. После звонка»). Запускается по сигналу «Рассмотреть»
— снимок анкеты уже лежит в external_snapshots(stage="B") благодаря T04
(sync_applications). Дешёвые проверки до БКИ: полнота -> шариат + заявленный
ПДН -> лимиты -> согласие на КИ -> поручитель (полный набор проверок
стадии А, включая внешние — тем же submit/poll-механизмом, что и заявитель в
T09) -> запрос в БКИ (кэш/защита от двойной оплаты — app/engine/bki_cache.py)
-> финансовые правила (app/engine/rules.evaluate_financial)."""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.engine.bki_cache import claim_in_flight, get_cached_report_row, record_attempt, release_in_flight
from app.engine.bki_features import (
    compute_bki_features,
    compute_declared_pti_features,
    compute_installment_payment,
    parse_declared_income_and_obligations,
)
from app.engine.client_rating_inputs import rating_for_application
from app.engine.clients import find_or_create_client
from app.engine.compliance_overrides import suppress_reviewed_false_positive
from app.engine.external_checks import queue_fns_checks
from app.engine.features import compute_stage_a_features
from app.engine.freeze import find_active_sanctions_freeze
from app.engine.goods import compute_goods_features
from app.engine.guarantors import current_guarantor
from app.engine.limits import evaluate_deal_limits
from app.engine.rules import (
    TriggeredRule,
    evaluate_financial,
    evaluate_hard_stops,
    evaluate_stage_b_pre_bki,
)
from app.engine.state_machine import transition
from app.engine.versions import get_active_ruleset_version, load_config
from app.integrations.adapter import write_decision_status
from app.integrations.partner_notifier import PartnerNotifier
from app.integrations.status_mapping import build_operator_comment, get_status_mapping, render_comment
from app.models import (
    Application,
    BkiBureauCheck,
    BkiRequestOrder,
    Check,
    Client,
    Decision,
    ExternalSnapshot,
    FeatureSnapshot,
    Guarantor,
    StageBSnapshotAttempt,
    StatusHistory,
)
from app.sources.base import CheckStatus, Subject
from app.sources.bki import BkiProvider, BkiProviderResult, deserialize_report, serialize_report
from app.sources.spectrum import extract_bureau_checks
from app.sources.blacklist import BlacklistSource
from app.sources.factory import build_bki_provider
from app.sources.mvd import MvdSource
from app.sources.rosfinmon import RosfinmonSource
from app.sources.runner import run_and_record_check

logger = structlog.get_logger()

# v2 (T21): ПДН включает ежемесячный платёж по нашей рассрочке
# (installment_monthly_payment/installment_payment_source сверху снимка).
STAGE_B_FEATURE_SET_VERSION = "stage_b.v2"


def _installment_payment(application, deal: dict, config) -> tuple[Decimal | None, str | None]:
    """Платёж по нашей рассрочке для ПДН: из /review (deal.monthly_payment),
    иначе по наценке из правил — см. compute_installment_payment."""
    return compute_installment_payment(
        partner_monthly_payment=deal.get("monthly_payment"), goods_price=application.goods_price,
        down_payment=application.down_payment, term_months=application.term_months,
        markup_pct=config.installment_markup_pct(),
    )


class NoStageBSnapshotError(Exception):
    """Нет ни одного снимка анкеты стадии Б — «Рассмотреть» ещё не нажималось
    либо адаптер его не забрал."""


def _guarantor_ocr_shape(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Данные поручителя приходят от оператора уже введёнными (без OCR) — но
    compute_stage_a_features ожидает форму {"поле": {"value": ...}}, как у
    распознавания. Оборачиваем, чтобы переиспользовать ту же проверенную
    логику формата/срока/года бланка/кода подразделения (T10 п.2)."""
    return {key: {"value": value} for key, value in payload.items() if value is not None}


async def _latest_stage_b_snapshot(session, application_id: UUID) -> ExternalSnapshot | None:
    return (
        await session.execute(
            select(ExternalSnapshot)
            .where(ExternalSnapshot.application_id == application_id, ExternalSnapshot.stage == "B")
            .order_by(ExternalSnapshot.received_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _claim_stage_b_snapshot(session, *, application_id: UUID, snapshot_id: UUID) -> bool:
    """True — этот вызов первым берёт снимок в обработку, можно продолжать.
    False — снимок уже обрабатывался (решение принято, или отправлено
    «неполно» оператору) — no-op, ничего не трогаем.

    Найденный баг (T13c, ваше уточнение): gray_zone/to_operator — валидные
    статусы, в которые заявка ВОЗВРАЩАЕТСЯ после решения (в отличие от
    "received" у стадии А, откуда только уходят) — run_stage_b подбирается по
    статусу, и без этого клейма celery beat решал бы один и тот же снимок
    заново на каждом тике, пока оператор не нажмёт «Рассмотреть» снова.
    UNIQUE на snapshot_id (миграция 0013) — гарантия на уровне БД, не только
    в коде: on_conflict_do_nothing тот же приём, что claim_in_flight в
    app/engine/bki_cache.py для защиты от двойной оплаты БКИ."""
    stmt = (
        pg_insert(StageBSnapshotAttempt)
        .values(application_id=application_id, snapshot_id=snapshot_id)
        .on_conflict_do_nothing(index_elements=[StageBSnapshotAttempt.snapshot_id])
        .returning(StageBSnapshotAttempt.id)
    )
    claimed_id = (await session.execute(stmt)).scalar_one_or_none()
    return claimed_id is not None


async def _latest_checks_for_subject(session, application_id: UUID, subject_type: str, subject_id) -> dict:
    stmt = (
        select(Check)
        .where(
            Check.application_id == application_id,
            Check.subject_type == subject_type,
            Check.subject_id.is_(None) if subject_id is None else Check.subject_id == subject_id,
        )
        .order_by(Check.source, Check.started_at.desc())
        .distinct(Check.source)
    )
    rows = (await session.execute(stmt)).scalars().all()
    return {c.source: {"status": c.status, "parsed": c.parsed} for c in rows}


async def _fssp_checked_for_decision(session, application: Application) -> bool:
    """T16, ваше явное указание: approved невозможен без проверки ФССП — по
    заявителю, и по поручителю тоже, если он использован. "Проверен" —
    означает "есть хотя бы одна строка checks(source=fssp)" для этого
    subject, независимо от status (ok/hit/no_data/error — любой из них
    означает, что оператор реально прошёл капчу и получил ответ; ФССП теперь
    только по его действию, см. app/api/fssp.py, значит сама строка checks
    уже доказывает факт попытки)."""
    applicant_checked = (
        await session.execute(
            select(Check.id).where(
                Check.application_id == application.id, Check.subject_type == "applicant",
                Check.subject_id.is_(None), Check.source == "fssp",
            ).limit(1)
        )
    ).scalar_one_or_none() is not None
    if not applicant_checked:
        return False

    guarantor = await current_guarantor(session, application.id)
    if guarantor is None or guarantor.status != "used":
        return True

    guarantor_checked = (
        await session.execute(
            select(Check.id).where(
                Check.application_id == application.id, Check.subject_type == "guarantor",
                Check.subject_id == guarantor.id, Check.source == "fssp",
            ).limit(1)
        )
    ).scalar_one_or_none() is not None
    return guarantor_checked


async def _build_checks_features(session, client_id, checks: dict) -> dict[str, dict[str, str]]:
    """features["checks"] из сырых Check-строк — с подавлением ранее признанных
    ложными совпадений по перечню (T12, app.engine.compliance_overrides), для
    поручителя тем же способом, что и для заявителя (app/engine/pipeline.py)."""
    result: dict[str, dict[str, str]] = {}
    for source, c in checks.items():
        status = c["status"]
        if source == "rosfinmon":
            status, _parsed = await suppress_reviewed_false_positive(
                session, client_id=client_id, check_status=status, check_parsed=c.get("parsed"),
            )
        result[source] = {"status": status}
    return result


def _serialize_triggered_rules(rules: list[TriggeredRule]) -> list[dict[str, Any]]:
    return [
        {
            "id": r.id, "field": r.field, "op": r.op.value, "expected": r.expected,
            "actual": r.actual, "reason": r.reason, "action": r.action, "freeze": r.freeze,
        }
        for r in rules
    ]


async def _write_back(
    session_factory: async_sessionmaker, partner_client: PartnerNotifier, application: Application,
    our_status: str, *, reason_code: str | None = None, summary: str | None = None,
    triggered_rules: list[dict[str, Any]] | None = None, comment_context: dict[str, Any] | None = None,
    **extra_context: Any,
) -> None:
    mapping = get_status_mapping(our_status)
    reason_text = build_operator_comment(
        reason_code=reason_code, triggered_rules=triggered_rules, context=comment_context,
    )
    comment = render_comment(mapping, reason_text=reason_text, summary=summary or "", **extra_context)
    await write_decision_status(
        session_factory, partner_client, application_id=application.id, external_id=application.external_id,
        # T18: prev_status — их статус, каким они его сообщили вебхуком
        # /review (не захардкоженное "on_review" из polling-эры).
        expected_current_status=application.partner_last_known_status,
        new_status=mapping.partner_status, comment=comment,
        # score — есть только у финансового решения (comment_context несёт
        # его оттуда же, откуда берётся для текста "{score}" в комментарии).
        score=(comment_context or {}).get("score"),
    )


async def _resolve_guarantor(
    session, application: Application, guarantor_payload: dict[str, Any]
) -> Guarantor | None:
    """Создаёт/находит строку guarantors и привязывает к clients (T10 п.2) —
    точно так же, как find_or_create_client для заявителя, но по данным,
    введённым оператором (без OCR)."""
    last_name = guarantor_payload.get("last_name")
    first_name = guarantor_payload.get("first_name")
    middle_name = guarantor_payload.get("middle_name")
    birth_date_raw = guarantor_payload.get("birth_date")
    series = guarantor_payload.get("passport_series")
    number = guarantor_payload.get("passport_number")
    phone = guarantor_payload.get("phone")

    if not (last_name and first_name and birth_date_raw and series and number):
        return None

    client_id = None
    if phone:
        client, _changed = await find_or_create_client(
            session, last_name=last_name, first_name=first_name, middle_name=middle_name,
            birth_date=date.fromisoformat(birth_date_raw), passport_series=series,
            passport_number=number, phone=phone,
        )
        client_id = client.id

    # Тот же человек в повторной анкете («Рассмотреть» ещё раз) — та же строка:
    # уже пройденные по нему проверки (ФССП с капчей) остаются в силе. Новая
    # строка — только если поручитель другой (другой паспорт).
    current = await current_guarantor(session, application.id)
    if current is not None:
        prev = current.profile or {}
        if (prev.get("passport_series"), prev.get("passport_number"), prev.get("birth_date")) == (
            series, number, birth_date_raw,
        ):
            current.profile = guarantor_payload
            current.client_id = client_id or current.client_id
            current.status = "checking"
            await session.flush()
            return current

    guarantor = Guarantor(
        application_id=application.id, client_id=client_id, profile=guarantor_payload, status="checking",
    )
    session.add(guarantor)
    await session.flush()
    return guarantor


def _compute_guarantor_passport_features(config, guarantor_payload: dict) -> tuple[dict, Subject]:
    """Паспортные признаки поручителя по введённым оператором данным (без
    БД) — переиспользуется и там, где локальные проверки ещё НЕ запускались
    (run_stage_b), и там, где они уже записаны и нужно просто пересобрать
    features из уже готовых Check-строк (finalize_stage_b), не гоняя
    МВД/Росфинмониторинг/чёрный список повторно (правило 11 CLAUDE.md —
    идемпотентность, не повторяем проверки)."""
    ocr_shape = _guarantor_ocr_shape(guarantor_payload)
    features = compute_stage_a_features(
        ocr_shape,
        department_code_check_enabled=config.sources.passport.department_code_check_enabled,
        known_department_codes=frozenset(),  # см. открытый пункт в отчёте — справочник кодов не подключён к поручителю
        blank_year_max_issue_offset_years=config.sources.passport.blank_year_max_issue_offset_years,
    )

    subject = Subject(
        last_name=guarantor_payload.get("last_name"),
        first_name=guarantor_payload.get("first_name"),
        middle_name=guarantor_payload.get("middle_name"),
        birth_date=date.fromisoformat(guarantor_payload["birth_date"]) if guarantor_payload.get("birth_date") else None,
        passport_series=guarantor_payload.get("passport_series"),
        passport_number=guarantor_payload.get("passport_number"),
        passport_issue_date=(
            date.fromisoformat(guarantor_payload["issue_date"]) if guarantor_payload.get("issue_date") else None
        ),
        registration_address=guarantor_payload.get("registration_address"),
        phone=guarantor_payload.get("phone"),
    )
    return features, subject


async def _run_guarantor_local_checks(session, config, guarantor: Guarantor, guarantor_payload: dict) -> tuple[dict, Subject]:
    """Тот же набор, что и для заявителя на стадии А: паспортные признаки по
    введённым данным + МВД/Росфинмониторинг/чёрный список (T09/T10). Пишет
    Check-строки — вызывается один раз, из run_stage_b; finalize_stage_b
    читает уже записанное через _latest_checks_for_subject, не повторяя."""
    features, subject = _compute_guarantor_passport_features(config, guarantor_payload)

    sources = (
        MvdSource(session),
        RosfinmonSource(session, name_match_min_similarity=config.sources.rosfinmon.name_match_min_similarity),
        BlacklistSource(session),
    )
    for source in sources:
        await run_and_record_check(
            session, source, application_id=guarantor.application_id,
            subject_type="guarantor", subject_id=guarantor.id, subject=subject,
        )

    checks = await _latest_checks_for_subject(session, guarantor.application_id, "guarantor", guarantor.id)
    features["checks"] = await _build_checks_features(session, guarantor.client_id, checks)

    return features, subject


async def run_stage_b(
    session_factory: async_sessionmaker, application_id: UUID, *, partner_client: PartnerNotifier,
    bki_provider: BkiProvider | None = None, bki_request_mode: str | None = None,
) -> str:
    settings = get_settings()
    bki_provider = bki_provider or build_bki_provider(settings)

    async with session_factory() as session:
        application = await session.get(Application, application_id)
        if application is None:
            raise ValueError(f"заявка {application_id} не найдена")

        snapshot = await _latest_stage_b_snapshot(session, application_id)
        if snapshot is None:
            raise NoStageBSnapshotError(f"нет снимка анкеты стадии Б для {application_id}")

        # Стадия Б запускается ровно один раз на снимок анкеты (ваше явное
        # уточнение — найденный баг T13c): claim ДО любой обработки и ДО
        # смены статуса. gray_zone/to_operator — статусы, в которые заявка
        # ВОЗВРАЩАЕТСЯ после решения (в отличие от "received" у стадии А,
        # откуда только уходят) — без клейма celery beat пере-подбирал бы
        # уже решённую заявку и решал бы тот же снимок заново на каждом тике.
        claimed = await _claim_stage_b_snapshot(session, application_id=application_id, snapshot_id=snapshot.id)
        await session.commit()
        if not claimed:
            logger.info(
                "stage_b_snapshot_already_processed",
                application_id=str(application_id), snapshot_id=str(snapshot.id),
            )
            return application.status

        # "gray_zone" -> "stage_b": повторное «Рассмотреть» после серой зоны
        # (например, БКИ было недоступно или согласие истекло, оператор
        # поправил данные и снова нажал «Рассмотреть») — снимок анкеты уже
        # обновлён sync_applications, здесь просто заново прогоняем конвейер.
        if application.status in ("to_operator", "gray_zone", "awaiting_bki"):
            transition(session, application, "stage_b", actor_type="system")
            await session.commit()

        ruleset_row = await get_active_ruleset_version(session)
        config = load_config(ruleset_row)

        stage_b_payload = (snapshot.payload_raw or {}).get("stage_b") or {}

        missing_sections = [
            section for section in config.stage_b_completeness.required_sections
            if not stage_b_payload.get(section)
        ]
        if missing_sections:
            transition(session, application, "to_operator", actor_type="system")
            await session.commit()
            await _write_back(
                session_factory, partner_client, application, "stage_b_incomplete",
                summary=", ".join(missing_sections),
            )
            logger.info("stage_b_incomplete", application_id=str(application_id), missing=missing_sections)
            return application.status

        deal = stage_b_payload.get("deal") or {}

        # Шариатский фильтр + заявленный ПДН — до лимитов (ТЗ: порядок по
        # стоимости проверки), одним вызовом evaluate_stage_b_pre_bki, чтобы
        # reason_code при совпадении обоих брался по порядку списка в dev.yaml.
        goods_features = await compute_goods_features(session, deal.get("goods_category_code"))
        declared_income, declared_obligations = parse_declared_income_and_obligations(
            stage_b_payload.get("income") or {}, stage_b_payload.get("obligations") or {}
        )
        installment, installment_source = _installment_payment(application, deal, config)
        declared_pti_features = compute_declared_pti_features(
            declared_income, declared_obligations, installment, installment_source, pti_max=config.limits.pti_max
        )
        pre_bki_features = {**goods_features, **declared_pti_features}
        pre_bki_outcome = evaluate_stage_b_pre_bki(config, pre_bki_features)
        if pre_bki_outcome.matched:
            return await _reject_stage_b(
                session, session_factory, application, ruleset_row, pre_bki_outcome.reason_code,
                _serialize_triggered_rules(pre_bki_outcome.triggered_rules), pre_bki_features, partner_client,
            )

        # Лимиты сделки: срок и сумма в рассрочку (тарифы убраны — решение
        # владельца 05.12.2026). Отказ — с фактическим значением и порогом.
        limits_outcome = evaluate_deal_limits(
            goods_price=application.goods_price, down_payment=application.down_payment,
            term_months=application.term_months, limits=config.limits,
        )
        if not limits_outcome.passed:
            return await _reject_stage_b(
                session, session_factory, application, ruleset_row, limits_outcome.reason_code,
                limits_outcome.triggered_rules, pre_bki_features, partner_client,
            )

        # Поручитель — опционален; при наличии полный набор проверок, включая
        # внешние (T10 п.2). Локальный hard_stop по нему -> решение без него,
        # не отказ по всей заявке.
        guarantor_payload = stage_b_payload.get("guarantor")
        if guarantor_payload:
            guarantor = await _resolve_guarantor(session, application, guarantor_payload)
            if guarantor is not None:
                guarantor_freeze = (
                    await find_active_sanctions_freeze(session, client_id=guarantor.client_id)
                    if guarantor.client_id else None
                )
                guarantor_features, guarantor_subject = await _run_guarantor_local_checks(
                    session, config, guarantor, guarantor_payload
                )
                guarantor_stop = evaluate_hard_stops(config, guarantor_features)
                guarantor_ok = guarantor_freeze is None and not guarantor_stop.matched
                await session.commit()

                if guarantor_ok:
                    # T16: ФНС по поручителю — та же фоновая задача, не ждём.
                    # ФССП по поручителю — только по действию оператора
                    # (app/api/fssp.py, subject_type="guarantor").
                    queue_fns_checks(
                        application_id=application.id, subject_type="guarantor", subject_id=guarantor.id,
                        subject=guarantor_subject,
                    )

        # Согласие на КИ — наличие и срок действия (ТЗ, «Согласия»): серая зона,
        # не отказ. После поручителя — чтобы он был проверен и тогда, когда
        # сотрудник потом сам закажет отчёт, подтвердив согласие (app/api/bki.py).
        if not _consent_bki_valid(application, config.bki.consent_max_age_days):
            return await _gray_zone_stage_b(
                session, session_factory, application, ruleset_row, "BKI_CONSENT_MISSING_OR_EXPIRED",
                pre_bki_features, partner_client,
            )

        await session.commit()

    return await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=bki_provider,
        bki_request_mode=bki_request_mode,
    )


async def finalize_stage_b(
    session_factory: async_sessionmaker, application_id: UUID, *, partner_client: PartnerNotifier,
    bki_provider: BkiProvider | None = None, bki_request_mode: str | None = None,
) -> str:
    """Хвост стадии Б: пересобирает поручителя (если был) с уже готовыми
    внешними проверками, запрашивает БКИ (кэш/защита от двойной оплаты —
    app/engine/bki_cache.py) и пишет решение. Идемпотентна, как
    finalize_stage_a — SELECT ... FOR UPDATE на applications; при реальном
    (некэшированном) обращении к бюро транзакция коммитится и лишь ПОТОМ
    происходит платный вызов (правило 13 CLAUDE.md — снимаем блокировку до
    обращения к внешнему источнику, не после)."""
    settings = get_settings()
    bki_provider = bki_provider or build_bki_provider(settings)

    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.id == application_id).with_for_update())
        ).scalar_one()

        if application.status not in ("stage_b", "awaiting_bki"):
            return application.status

        # Запрос в БКИ платный — по кнопке сотрудника (BKI_REQUEST_MODE=manual):
        # без заказа отчёта после перехода в awaiting_bki дальше не идём, CRM
        # ничего не шлём (решение владельца). Заказ — вид отчёта и кто нажал.
        report_type: str | None = None
        # Всё, кроме явного "auto", — ручной режим: платный запрос сам не уходит.
        if (bki_request_mode or settings.bki_request_mode) != "auto":
            order = await _pending_bki_order(session, application_id)
            if order is None:
                # Пересчёт по новой анкете от CRM (08.12.2026): отчёт по этой
                # заявке уже заказывали, и он ещё в кэше — повторно не платим и
                # не ждём кнопки, решаем по нему (тот же вид отчёта).
                reuse = await _reusable_bki_order(session, application)
                if reuse is not None:
                    report_type = reuse.report_type
                    if application.status == "awaiting_bki":
                        transition(session, application, "stage_b", actor_type="system")
                    order = reuse
            if order is None:
                if application.status == "stage_b":
                    transition(session, application, "awaiting_bki", actor_type="system")
                    await session.commit()
                    logger.info("stage_b_awaiting_bki_request", application_id=str(application_id))
                return application.status
            report_type = order.report_type
            if application.status == "awaiting_bki":
                transition(session, application, "stage_b", actor_type="employee", employee_id=order.employee_id)
        elif application.status == "awaiting_bki":
            # Режим переключили на автоматический, пока заявка ждала.
            transition(session, application, "stage_b", actor_type="system")

        ruleset_row = await get_active_ruleset_version(session)
        config = load_config(ruleset_row)

        snapshot = await _latest_stage_b_snapshot(session, application_id)
        stage_b_payload = (snapshot.payload_raw or {}).get("stage_b") or {} if snapshot else {}
        deal = stage_b_payload.get("deal") or {}
        goods_features = await compute_goods_features(session, deal.get("goods_category_code"))

        # Признаки заявителя со стадии А (T09/T11) — переносятся вперёд, не
        # пересчитываются: ФССП по заявителю относится к нему целиком, не к
        # конкретной заявке (features["features"] неймспейс, см. app/engine/fssp.py).
        client_history = await _client_history_snapshot(session, application)
        is_repeat = bool(client_history.get("is_repeat", False))
        carried_features = dict(client_history.get("features") or {})

        guarantor_payload = stage_b_payload.get("guarantor")
        guarantor_used = False
        guarantor_reason_code = None
        if guarantor_payload:
            guarantor = await current_guarantor(session, application_id)
            if guarantor is not None:
                guarantor_freeze = (
                    await find_active_sanctions_freeze(session, client_id=guarantor.client_id)
                    if guarantor.client_id else None
                )
                guarantor_features, _subj = _compute_guarantor_passport_features(config, guarantor_payload)
                checks = await _latest_checks_for_subject(session, application_id, "guarantor", guarantor.id)
                guarantor_features["checks"] = await _build_checks_features(session, guarantor.client_id, checks)
                guarantor_stop = evaluate_hard_stops(config, guarantor_features)
                if guarantor_freeze:
                    guarantor_used = False
                    guarantor_reason_code = guarantor_freeze
                elif guarantor_stop.matched:
                    guarantor_used = False
                    guarantor_reason_code = guarantor_stop.reason_code
                else:
                    guarantor_used = True
                guarantor.status = "used" if guarantor_used else "rejected"

        # T11: bare top-level признаки для матрицы/evaluate_financial — раньше
        # matrix.when (amount_gt/goods_liquidity/is_repeat) никогда не резолвился,
        # потому что их никто не считал (см. отчёт T11).
        income = stage_b_payload.get("income") or {}
        obligations = stage_b_payload.get("obligations") or {}
        declared_income, declared_obligations = parse_declared_income_and_obligations(income, obligations)
        installment, installment_source = _installment_payment(
            application, stage_b_payload.get("deal") or {}, config
        )
        declared_pti_features = compute_declared_pti_features(
            declared_income, declared_obligations, installment, installment_source, pti_max=config.limits.pti_max
        )
        base_features = {
            **goods_features,
            **declared_pti_features,
            "guarantor_used": guarantor_used,
            "amount": float(application.requested_amount),
            "goods_liquidity": (goods_features.get("goods") or {}).get("liquidity"),
            "is_repeat": is_repeat,
        }
        if guarantor_reason_code:
            base_features["guarantor_reason_code"] = guarantor_reason_code

        client_id = application.client_id
        today = datetime.now(timezone.utc).date()

        if not bki_provider.is_configured:
            return await _gray_zone_stage_b(
                session, session_factory, application, ruleset_row, "BKI_NOT_CONFIGURED",
                {**base_features, "features": carried_features}, partner_client,
            )

        if client_id is None:
            # Не должно случаться в реальном потоке (клиент привязывается в
            # OCR стадии А), но данные бывают неполными — не роняем заявку,
            # не запрашиваем платно без идентификатора для кэша/защиты от
            # двойной оплаты.
            return await _gray_zone_stage_b(
                session, session_factory, application, ruleset_row, "BKI_CLIENT_UNKNOWN",
                {**base_features, "features": carried_features}, partner_client,
            )

        cached_row = await get_cached_report_row(
            session, client_id, config.bki.cache_days,
            accepted_types=_cached_types_for(config, report_type),
        )
        if cached_row is not None:
            report = deserialize_report(cached_row.report_raw)
            bki_result_features = compute_bki_features(
                report, monthly_income=declared_income, declared_monthly_obligations=declared_obligations,
                installment_payment=installment, today=today, range_bound=config.bki.range_bound,
            )
            score = float(cached_row.score) if cached_row.score is not None else report.score
            # Проверки бюро (ФССП, банкротство, паспорт…) из сохранённого
            # ответа — и этой заявке: раньше при отчёте из кэша их не было
            # вовсе, блоки «Проверок» оставались без пометок «БКИ». В той же
            # транзакции, что и решение: отдельная сессия упёрлась бы в FOR
            # UPDATE этой заявки (правило 13 CLAUDE.md).
            cached_raw = (cached_row.report_raw or {}).get("raw")
            if isinstance(cached_raw, dict):
                for check in extract_bureau_checks(cached_raw):
                    session.add(BkiBureauCheck(
                        application_id=application_id, subject_type="applicant", source=check.source,
                        block=check.block, status=check.status, parsed=check.parsed,
                        report_type=cached_row.report_type or report_type,
                    ))
            return await _write_financial_decision(
                session, session_factory, application, ruleset_row, config, base_features, carried_features,
                bki_result_features, score, partner_client,
                report_type=cached_row.report_type or report_type,
            )

        client = await session.get(Client, client_id)
        subject = Subject(
            last_name=client.last_name, first_name=client.first_name, middle_name=client.middle_name,
            birth_date=client.birth_date, passport_series=client.passport_series,
            passport_number=client.passport_number, phone=client.phone,
        )
        # Нет кэша — нужен настоящий платный вызов. Коммитим и снимаем FOR
        # UPDATE до обращения к бюро (правило 13 CLAUDE.md): COMMIT завершает
        # транзакцию и освобождает блокировку на уровне Postgres немедленно,
        # не дожидаясь закрытия объекта сессии.
        await session.commit()
        return await _finalize_after_bki_call(
            session_factory, application_id, client_id=client_id, subject=subject, ruleset_row=ruleset_row,
            config=config, base_features=base_features, carried_features=carried_features,
            declared_income=declared_income, declared_obligations=declared_obligations, installment=installment,
            partner_client=partner_client, bki_provider=bki_provider,
            report_type=report_type,
        )


async def _record_bureau_checks(
    session_factory: async_sessionmaker, application_id: UUID, report_type: str | None, checks: list,
) -> None:
    """Проверки из подробного отчёта бюро (ФССП, банкротство, паспорт…) —
    отдельной таблицей, рядом с нашими: в решение и в наши правила не входят
    (решение владельца — наши проверки идут как обычно)."""
    if not checks:
        return
    async with session_factory() as session:
        for check in checks:
            session.add(BkiBureauCheck(
                application_id=application_id, subject_type="applicant", source=check.source, block=check.block,
                status=check.status, parsed=check.parsed, report_type=report_type,
            ))
        await session.commit()


async def _reusable_bki_order(session, application: Application) -> BkiRequestOrder | None:
    """Прошлый заказ отчёта по этой заявке, если сам отчёт ещё в кэше
    (bki.cache_days): пересчёт решения по новой анкете от CRM идёт по нему, без
    нового платного запроса и без кнопки. Нет заказа или отчёт устарел — None
    (тогда, как и раньше, ждём кнопку сотрудника)."""
    if application.client_id is None:
        return None
    previous = (
        await session.execute(
            select(BkiRequestOrder)
            .where(BkiRequestOrder.application_id == application.id)
            .order_by(BkiRequestOrder.created_at.desc())
            .limit(1)
        )
    ).scalars().first()
    if previous is None:
        return None
    config = load_config(await get_active_ruleset_version(session))
    cached = await get_cached_report_row(
        session, application.client_id, config.bki.cache_days,
        accepted_types=_cached_types_for(config, previous.report_type),
    )
    return previous if cached is not None else None


async def _pending_bki_order(session, application_id: UUID) -> BkiRequestOrder | None:
    """Последний заказ отчёта, сделанный после последнего перехода заявки в
    awaiting_bki (старые заказы прежних кругов стадии Б не в счёт)."""
    waiting_since = (
        await session.execute(
            select(StatusHistory.created_at)
            .where(StatusHistory.application_id == application_id, StatusHistory.to_status == "awaiting_bki")
            .order_by(StatusHistory.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if waiting_since is None:
        return None
    return (
        await session.execute(
            select(BkiRequestOrder)
            .where(BkiRequestOrder.application_id == application_id, BkiRequestOrder.created_at >= waiting_since)
            .order_by(BkiRequestOrder.created_at.desc())
            .limit(1)
        )
    ).scalars().first()


def _report_type_allows_approval(config, report_type: str | None) -> bool:
    entry = config.bki.report_types.get(report_type) if report_type else None
    return entry.allows_approval if entry is not None else True


def _cached_types_for(config, report_type: str | None) -> set[str | None] | None:
    """Какие сохранённые отчёты подходят вместо нового запроса: тот же вид
    или прежний (до выбора вида — полный). Для отчёта, по которому одобрять
    нельзя (без кредитов), подходит любой — полный его покрывает."""
    if report_type is None or not _report_type_allows_approval(config, report_type):
        return None
    return {report_type, None}


async def _finalize_after_bki_call(
    session_factory: async_sessionmaker, application_id: UUID, *, client_id: UUID, subject: Subject,
    ruleset_row, config, base_features: dict, carried_features: dict, declared_income: Decimal,
    declared_obligations: Decimal, installment: Decimal | None,
    partner_client: PartnerNotifier, bki_provider: BkiProvider, report_type: str | None = None,
) -> str:
    """Вне какой-либо транзакции: клейм in-flight (защита от двойной оплаты,
    уровень БД) -> платный вызов бюро -> журнал попытки (append-only) ->
    снятие клейма -> запись решения в новой транзакции."""
    in_flight_id = await claim_in_flight(
        session_factory, client_id=client_id, application_id=application_id,
        timeout_minutes=config.bki.in_flight_timeout_minutes,
    )
    if in_flight_id is None:
        # По клиенту уже идёт другой платный запрос — не наш повод отказывать
        # или зависать: заявка остаётся в stage_b, следующий подбор
        # (app/tasks/stage_b.py) повторит попытку.
        logger.info("stage_b_bki_in_flight_busy", application_id=str(application_id), client_id=str(client_id))
        return "stage_b"

    try:
        entry = config.bki.report_types.get(report_type) if report_type else None
        result = await bki_provider.request_report(subject, report_code=(entry.provider_code or None) if entry else None)
    except Exception:  # провайдер обязан не бросать (см. app/sources/bki.py) — защита
        logger.exception("bki_provider_raised", application_id=str(application_id))
        result = BkiProviderResult(status=CheckStatus.ERROR, error_text="провайдер БКИ выбросил исключение")

    today = datetime.now(timezone.utc).date()
    report_ok = result.status in (CheckStatus.OK, CheckStatus.NO_DATA) and result.report is not None
    # Правило 3: сырой ответ бюро — рядом с разобранным отчётом.
    report_raw = {
        **(serialize_report(result.report) if report_ok else {}),
        **({"raw": result.raw} if result.raw is not None else {}),
    } or None
    bki_result_features = (
        compute_bki_features(
            result.report, monthly_income=declared_income, declared_monthly_obligations=declared_obligations,
            installment_payment=installment, today=today, range_bound=config.bki.range_bound,
        )
        if report_ok
        else {"features": {}}
    )
    score = float(result.report.score) if report_ok and result.report.score is not None else None

    await record_attempt(
        session_factory, client_id=client_id, application_id=application_id, status=result.status.value,
        report_raw=report_raw, features=bki_result_features.get("features"),
        score=Decimal(str(score)) if score is not None else None,  # правило 5 CLAUDE.md — Decimal, не float
        error_text=result.error_text, report_type=report_type,
    )
    await _record_bureau_checks(session_factory, application_id, report_type, result.extra_checks)
    await release_in_flight(session_factory, in_flight_id, failed=not report_ok)

    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.id == application_id).with_for_update())
        ).scalar_one()
        if application.status != "stage_b":
            return application.status

        if not report_ok:
            reason_code = "BKI_SOURCE_UNAVAILABLE" if result.status is CheckStatus.SOURCE_UNAVAILABLE else "BKI_ERROR"
            return await _gray_zone_stage_b(
                session, session_factory, application, ruleset_row, reason_code,
                {**base_features, "features": carried_features}, partner_client,
            )

        return await _write_financial_decision(
            session, session_factory, application, ruleset_row, config, base_features, carried_features,
            bki_result_features, score, partner_client, report_type=report_type,
        )


async def _write_financial_decision(
    session, session_factory, application, ruleset_row, config, base_features: dict, carried_features: dict,
    bki_result_features: dict, score, partner_client,
    *, report_type: str | None = None,
) -> str:
    """Финансовые правила (T11, app.engine.rules.evaluate_financial) и точное
    условие альтернативного тарифа по риску: предложение (а не отказ)
    возникает ТОЛЬКО когда решение было бы approve, если бы выполнялось
    require_down_payment из подошедшей строки матрицы, а фактический взнос
    меньше. Скор ниже порога автоотказа — reject независимо от взноса."""
    features = {
        **base_features,
        "score": score,
        "features": {**carried_features, **bki_result_features.get("features", {})},
    }

    financial = evaluate_financial(config, features)
    outcome = financial.outcome
    reason_code = financial.reason_code
    required_down_pay: Decimal | None = None

    if outcome == "approve":
        require_down_payment_pct = financial.thresholds_used.get("require_down_payment")
        if require_down_payment_pct is not None:
            required = (application.goods_price * Decimal(str(require_down_payment_pct))).quantize(Decimal("0.01"))
            if application.down_payment < required:
                outcome = "manual_review"
                reason_code = "RISK_TARIFF_DOWN_PAYMENT_REQUIRED"
                required_down_pay = required

    if outcome == "approve" and not _report_type_allows_approval(config, report_type):
        # Отчёт без сведений о кредитах (например, «обычный» — информационная
        # часть КИ): долговую нагрузку по нему не посчитать, одобрение — только
        # человеком или по подробному отчёту (bki.report_types в правилах).
        outcome = "manual_review"
        reason_code = "BKI_REPORT_TYPE_NO_APPROVAL"

    guarantor_reasons: list[str] = []
    if outcome == "approve" and config.client_rating and config.client_rating.guarantor_required_for_approval:
        # Решение владельца 07.12.2026: нужен поручитель (рейтинг ниже порога,
        # возраст, прописка, товар — client_rating), а годного нет (не прислан
        # или не прошёл проверки) — одобряет только человек.
        rating = await rating_for_application(session, application, config.client_rating)
        if rating.guarantor_reasons and not base_features.get("guarantor_used"):
            outcome = "manual_review"
            reason_code = "GUARANTOR_REQUIRED"
            guarantor_reasons = [r.reason for r in rating.guarantor_reasons]

    if outcome == "approve" and config.fssp_required_for_approval:
        if not await _fssp_checked_for_decision(session, application):
            # T16, ваше явное указание: без проверки ФССП (заявитель и
            # поручитель, если используется) approved невозможен — тот же
            # паттерн, что BKI_NOT_CONFIGURED выше, только на другом шаге
            # (после расчёта финансового решения, не до него — ФССП не
            # блокирует сам расчёт, только одобрение по его итогам).
            outcome = "manual_review"
            reason_code = "FSSP_NOT_CHECKED"

    if guarantor_reasons:
        features["guarantor_required_reasons"] = guarantor_reasons
    feature_snapshot = FeatureSnapshot(
        application_id=application.id, stage="B", features=features, feature_set_ver=STAGE_B_FEATURE_SET_VERSION,
    )
    session.add(feature_snapshot)
    await session.flush()

    decision = Decision(
        application_id=application.id, stage="B", outcome=outcome, reason_code=reason_code,
        triggered_rules=_serialize_triggered_rules(financial.triggered_rules),
        ruleset_version_id=ruleset_row.id, feature_snapshot_id=feature_snapshot.id,
        # правило 5 CLAUDE.md: Decimal для numeric(6,2), не float — score выше
        # (в features) остаётся float для движка правил (op gt/gte с YAML).
        score=Decimal(str(score)) if score is not None else None,
        score_source="bki_score" if score is not None else None,
        approved_amount=application.requested_amount if outcome == "approve" else None,
        approved_term=application.term_months if outcome == "approve" else None,
        required_down_pay=(
            application.down_payment if outcome == "approve"
            else required_down_pay if reason_code == "RISK_TARIFF_DOWN_PAYMENT_REQUIRED" else None
        ),
    )
    session.add(decision)
    await session.flush()

    our_status = {"approve": "approved", "reject": "rejected_b", "manual_review": "gray_zone"}[outcome]
    transition(session, application, our_status, actor_type="system")
    await session.commit()

    write_back_extra: dict[str, Any] = {}
    if outcome == "approve":
        write_back_extra = dict(
            approved_amount=application.requested_amount, approved_term=application.term_months,
            required_down_pay=application.down_payment,
        )

    # Контекст для reason_notes операционных кодов (не из движка правил —
    # SCORE_BELOW_THRESHOLD/SCORE_GRAY_ZONE/RISK_TARIFF_DOWN_PAYMENT_REQUIRED
    # и т.п., см. app.integrations.status_mapping.build_operator_comment).
    comment_context: dict[str, Any] = {**financial.thresholds_used, "score": score}
    if reason_code == "RISK_TARIFF_DOWN_PAYMENT_REQUIRED":
        comment_context["required_down_pay"] = required_down_pay
        comment_context["down_payment"] = application.down_payment
    if reason_code == "GUARANTOR_REQUIRED":
        comment_context["guarantor_reasons"] = "; ".join(r[:1].lower() + r[1:] for r in guarantor_reasons)

    await _write_back(
        session_factory, partner_client, application, our_status, reason_code=reason_code,
        triggered_rules=_serialize_triggered_rules(financial.triggered_rules), comment_context=comment_context,
        **write_back_extra,
    )

    return application.status


async def _reject_stage_b(
    session, session_factory, application, ruleset_row, reason_code, triggered_rules, goods_features, partner_client,
) -> str:
    feature_snapshot = FeatureSnapshot(
        application_id=application.id, stage="B", features=goods_features, feature_set_ver=STAGE_B_FEATURE_SET_VERSION,
    )
    session.add(feature_snapshot)
    await session.flush()

    decision = Decision(
        application_id=application.id, stage="B", outcome="reject", reason_code=reason_code,
        triggered_rules=triggered_rules, ruleset_version_id=ruleset_row.id, feature_snapshot_id=feature_snapshot.id,
    )
    session.add(decision)
    await session.flush()

    transition(session, application, "rejected_b", actor_type="system")
    await session.commit()

    await _write_back(
        session_factory, partner_client, application, "rejected_b",
        reason_code=reason_code, triggered_rules=triggered_rules,
    )
    return application.status


async def _gray_zone_stage_b(
    session, session_factory, application, ruleset_row, reason_code, goods_features, partner_client,
) -> str:
    feature_snapshot = FeatureSnapshot(
        application_id=application.id, stage="B", features=goods_features, feature_set_ver=STAGE_B_FEATURE_SET_VERSION,
    )
    session.add(feature_snapshot)
    await session.flush()

    decision = Decision(
        application_id=application.id, stage="B", outcome="manual_review", reason_code=reason_code,
        triggered_rules=[], ruleset_version_id=ruleset_row.id, feature_snapshot_id=feature_snapshot.id,
    )
    session.add(decision)
    await session.flush()

    transition(session, application, "gray_zone", actor_type="system")
    await session.commit()

    await _write_back(
        session_factory, partner_client, application, "gray_zone", reason_code=reason_code,
    )
    return application.status


def _consent_bki_valid(application: Application, max_age_days: int) -> bool:
    if application.consent_bki_at is None:
        return False
    age = datetime.now(timezone.utc) - application.consent_bki_at
    return age.days <= max_age_days


async def _client_history_snapshot(session, application: Application) -> dict:
    """is_repeat уже посчитан и сохранён в последнем снапшоте стадии А —
    пересчитывать не нужно, читаем оттуда (см. app.engine.clients, T09)."""
    if application.client_id is None:
        return {}
    snapshot = (
        await session.execute(
            select(FeatureSnapshot)
            .where(FeatureSnapshot.application_id == application.id, FeatureSnapshot.stage == "A")
            .order_by(FeatureSnapshot.computed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return snapshot.features if snapshot else {}
