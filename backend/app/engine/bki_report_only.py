"""Отчёт БКИ «только посмотреть» (решение владельца 05.12.2026: отчёт можно
получить у любой заявки, при любых обстоятельствах). Для заявок, по которым
решения с отчётом нет и не будет сейчас — отказ на первых проверках, ждёт
анкету от CRM, договор и т. п.: сотрудник заказывает отчёт, он сохраняется
и показывается в карточке, а статус заявки, решение и CRM не трогаются.

Заявки, по которым решение принимается по отчёту (ждёт БКИ, серая зона,
отказ или одобрение по анкете), идут прежним путём — finalize_stage_b.

Запрос — настоящий платный вызов бюро (сотрудник нажал кнопку явно): тот же
клейм от двойной оплаты и журнал попыток (bki_reports), что и в стадии Б;
отчёт потом подхватит кэш, если заявка дойдёт до решения по БКИ."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.engine.bki_cache import claim_in_flight, record_attempt, release_in_flight
from app.engine.bki_features import compute_bki_features
from app.engine.stage_b_pipeline import _record_bureau_checks
from app.engine.versions import get_active_ruleset_version, load_config
from app.models import Application, BkiReport, BkiRequestOrder, Client
from app.sources.base import CheckStatus, Subject
from app.sources.bki import BkiProvider, BkiProviderResult, serialize_report
from app.sources.factory import build_bki_provider

logger = structlog.get_logger()

# Статусы, где отчёт заказывают не «просто посмотреть», а для решения
# (app/api/bki.py::bki_request_state) или где заявка ещё в работе.
_IN_PROGRESS = frozenset({"received", "ocr", "stage_a", "stage_b", "awaiting_bki"})


def report_only_allowed(application: Application) -> bool:
    return application.client_id is not None and application.status not in _IN_PROGRESS


async def pending_report_only_order(session, application: Application, timeout_minutes: int) -> BkiRequestOrder | None:
    """Заказ «только посмотреть», по которому ответа бюро ещё нет: после
    заказа не было попытки (bki_reports) и не прошло timeout_minutes —
    дальше считаем, что воркер не довёл, и кнопки снова доступны."""
    order = (
        await session.execute(
            select(BkiRequestOrder).where(BkiRequestOrder.application_id == application.id)
            .order_by(BkiRequestOrder.created_at.desc()).limit(1)
        )
    ).scalars().first()
    if order is None or datetime.now(timezone.utc) - order.created_at > timedelta(minutes=timeout_minutes):
        return None
    answered = (
        await session.execute(
            select(BkiReport.id).where(
                BkiReport.application_id == application.id, BkiReport.requested_at >= order.created_at,
            ).limit(1)
        )
    ).scalar_one_or_none()
    return None if answered is not None else order


async def fetch_report_only(
    session_factory: async_sessionmaker, application_id: UUID, *, bki_provider: BkiProvider | None = None,
) -> str:
    """Запрашивает отчёт по последнему заказу. Возвращает исход (для логов и
    тестов): ok | no_data | source_unavailable | error | not_configured |
    no_client | busy."""
    bki_provider = bki_provider or build_bki_provider(get_settings())
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        if application is None or application.client_id is None:
            return "no_client"
        order = (
            await session.execute(
                select(BkiRequestOrder).where(BkiRequestOrder.application_id == application_id)
                .order_by(BkiRequestOrder.created_at.desc()).limit(1)
            )
        ).scalars().first()
        report_type = order.report_type if order is not None else None
        config = load_config(await get_active_ruleset_version(session))
        client = await session.get(Client, application.client_id)
        client_id = client.id
        subject = Subject(
            last_name=client.last_name, first_name=client.first_name, middle_name=client.middle_name,
            birth_date=client.birth_date, passport_series=client.passport_series,
            passport_number=client.passport_number, phone=client.phone,
        )
    # Сессия закрыта до обращения к бюро (правило 13 CLAUDE.md).

    if not bki_provider.is_configured:
        logger.info("bki_report_only_not_configured", application_id=str(application_id))
        return "not_configured"

    in_flight_id = await claim_in_flight(
        session_factory, client_id=client_id, application_id=application_id,
        timeout_minutes=config.bki.in_flight_timeout_minutes,
    )
    if in_flight_id is None:
        logger.info("bki_report_only_in_flight_busy", application_id=str(application_id))
        return "busy"

    try:
        entry = config.bki.report_types.get(report_type) if report_type else None
        result = await bki_provider.request_report(subject, report_code=(entry.provider_code or None) if entry else None)
    except Exception:  # провайдер обязан не бросать (app/sources/bki.py) — защита
        logger.exception("bki_provider_raised", application_id=str(application_id))
        result = BkiProviderResult(status=CheckStatus.ERROR, error_text="провайдер БКИ выбросил исключение")

    report_ok = result.status in (CheckStatus.OK, CheckStatus.NO_DATA) and result.report is not None
    report_raw = {
        **(serialize_report(result.report) if report_ok else {}),
        **({"raw": result.raw} if result.raw is not None else {}),
    } or None
    features = (
        compute_bki_features(
            # Дохода и сделки тут может не быть — ПДН не считаем (None).
            result.report, monthly_income=Decimal("0"), declared_monthly_obligations=Decimal("0"),
            installment_payment=None,
            today=datetime.now(timezone.utc).date(), range_bound=config.bki.range_bound,
        ).get("features")
        if report_ok
        else None
    )
    score = result.report.score if report_ok else None
    await record_attempt(
        session_factory, client_id=client_id, application_id=application_id, status=result.status.value,
        report_raw=report_raw, features=features,
        score=Decimal(str(score)) if score is not None else None,  # правило 5 — Decimal
        error_text=result.error_text, report_type=report_type,
    )
    await _record_bureau_checks(session_factory, application_id, report_type, result.extra_checks)
    await release_in_flight(session_factory, in_flight_id, failed=not report_ok)
    logger.info("bki_report_only_done", application_id=str(application_id), status=result.status.value)
    return result.status.value
