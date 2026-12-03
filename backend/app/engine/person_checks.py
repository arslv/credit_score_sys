"""Проверки человека, а не заявки (решение владельца 03.12.2026).

Строки checks по-прежнему принадлежат заявке (application_id + субъект) — их
не копируем и не переписываем (правило 1 CLAUDE.md). Человек — это clients:
заявитель через applications.client_id, поручитель через guarantors.client_id.
Отсюда «все проверки человека» — проверки по всем его заявкам, в какой бы
роли его ни проверяли.

Карточка новой заявки показывает ручные проверки (ФССП, банкротство) из
прошлых заявок того же человека с датой, пока в самой заявке их не прошли.
Старше person_checks.stale_after_days[источник] дней — «устарели, можно
перепроверить». На решение перенесённые проверки не влияют ни свежими, ни
старыми (решение владельца): app/engine/stage_b_pipeline.py по-прежнему
смотрит только на checks самой заявки."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.schema import RulesetConfig
from app.models import Application, Check, Guarantor

# Ручные проверки — их проходит человек (капча ФССП, поиск на Федресурсе),
# поэтому их и стоит подтягивать. Автоматические (перечни, чёрный список, ФНС)
# и так заново проходят в каждой заявке — свежий ответ лучше старого.
CARRIED_SOURCES = ("fssp", "fedresurs")
# Настоящий ответ источника. «Сайт недоступен» и ошибка — не результат.
ANSWERED_STATUSES = ("ok", "hit", "no_data")


@dataclass(frozen=True)
class PersonCheck:
    check: Check
    application_id: UUID
    application_number: int
    checked_at: datetime


def _checked_at(check: Check) -> datetime:
    return check.finished_at or check.started_at


def _person_condition(client_id: UUID):
    """Строка checks относится к человеку: он был заявителем этой заявки или
    её поручителем."""
    guarantor_ids = select(Guarantor.id).where(Guarantor.client_id == client_id)
    return or_(
        and_(Check.subject_type == "applicant", Application.client_id == client_id),
        and_(Check.subject_type == "guarantor", Check.subject_id.in_(guarantor_ids)),
    )


async def latest_person_checks(
    session: AsyncSession,
    *,
    client_id: UUID,
    sources: tuple[str, ...] | None = None,
    exclude_application_id: UUID | None = None,
) -> dict[str, PersonCheck]:
    """Последний настоящий ответ по каждому источнику среди всех заявок
    человека. sources=None — все источники; exclude_application_id — без
    этой заявки (для карточки: её собственные проверки она и так показывает)."""
    stmt = (
        select(Check, Application.id, Application.number)
        .join(Application, Application.id == Check.application_id)
        .where(_person_condition(client_id), Check.status.in_(ANSWERED_STATUSES))
    )
    if sources is not None:
        stmt = stmt.where(Check.source.in_(sources))
    if exclude_application_id is not None:
        stmt = stmt.where(Check.application_id != exclude_application_id)
    rows = (await session.execute(stmt)).all()

    latest: dict[str, PersonCheck] = {}
    for check, app_id, number in rows:
        item = PersonCheck(check=check, application_id=app_id, application_number=number, checked_at=_checked_at(check))
        current = latest.get(check.source)
        if current is None or item.checked_at > current.checked_at:
            latest[check.source] = item
    return latest


def stale_after_days(config: RulesetConfig | None, source: str) -> int | None:
    if config is None or config.person_checks is None:
        return None
    return config.person_checks.stale_after_days.get(source)


def is_stale(checked_at: datetime, days: int | None, *, now: datetime | None = None) -> bool:
    """Срока в правилах нет (версия правил до 03.12.2026 или источник не
    указан) — считаем устаревшей: свежей её назвать не на чем."""
    if days is None:
        return True
    now = now or datetime.now(timezone.utc)
    return now - checked_at > timedelta(days=days)
