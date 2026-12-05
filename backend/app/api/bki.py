"""Запрос в БКИ по кнопке (решение владельца): стадия Б после дешёвых
проверок ждёт в awaiting_bki, сотрудник выбирает вид отчёта — «обычный» или
«подробный» (дороже), bki.report_types в правилах. Заказ пишется
(bki_request_orders, audit_log), дальше стадию Б довершает фоновая задача
(app/tasks/stage_b.py::request_bki_report_task) — платный вызов бюро идёт
там, вне запроса сотрудника."""

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.engine.bki_report_only import pending_report_only_order, report_only_allowed
from app.engine.versions import get_active_ruleset_version, load_config
from app.engine.stage_b_pipeline import _consent_bki_valid
from app.engine.state_machine import REOPEN_FOR_BKI_FROM, reopen_for_bki
from app.models import Application, BkiRequestOrder, Decision, Employee, StatusHistory
from app.security.audit import record_audit
from app.security.deps import require_roles

router = APIRouter(prefix="/api", tags=["bki"])

_BKI_REQUEST_ROLES = ("operator", "admin")

# Отчёт можно заказать — впервые или заново — после любого решения с
# анкетой (серая зона, отказ, одобрение): «всё можно проверить заново»
# (решение владельца 16.11.2026), в том числе когда CRM не прислала согласие
# на КИ (решение владельца 05.12.2026: согласие у клиентов есть всегда —
# сотрудник, заказывая отчёт, его подтверждает, это пишется в аудит).


async def bki_request_state(session: AsyncSession, application: Application) -> str | None:
    """waiting — ждёт первого заказа; retry — решение по анкете уже было,
    отчёт заново — новое решение; report_only — любая другая заявка с
    известным клиентом (решение владельца 05.12.2026: отчёт можно получить
    всегда), отчёт только для просмотра, решение не меняется
    (app/engine/bki_report_only.py); None — запросить нельзя (нет паспорта
    или заявка прямо сейчас в обработке)."""
    if application.status == "awaiting_bki":
        return "waiting"
    if application.status in REOPEN_FOR_BKI_FROM:
        latest = (
            await session.execute(
                select(Decision).where(Decision.application_id == application.id)
                .order_by(Decision.created_at.desc()).limit(1)
            )
        ).scalars().first()
        if latest is not None and latest.stage == "B":
            return "retry"
    if report_only_allowed(application):
        return "report_only"
    return None


class BkiRequestIn(BaseModel):
    report_type: str


class BkiRequestOut(BaseModel):
    status: str
    report_type: str


@router.post(
    "/applications/{application_id}/bki-request",
    response_model=BkiRequestOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_bki_report(
    application_id: UUID,
    payload: BkiRequestIn,
    request: Request,
    employee: Employee = Depends(require_roles(*_BKI_REQUEST_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> BkiRequestOut:
    # FOR UPDATE — две кнопки, нажатые почти одновременно, не дают двух
    # заказов в одном ожидании: второй увидит, что заказ уже есть.
    application = (
        await session.execute(select(Application).where(Application.id == application_id).with_for_update())
    ).scalar_one_or_none()
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="заявка не найдена")
    request_state = await bki_request_state(session, application)
    if request_state is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="отчёт БКИ сейчас запросить нельзя — нет паспортных данных клиента или заявка в обработке",
        )

    ruleset_row = await get_active_ruleset_version(session)
    config = load_config(ruleset_row) if ruleset_row is not None else None
    if config is None or payload.report_type not in config.bki.report_types:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="неизвестный вид отчёта БКИ")

    # В ожидании — один заказ (повтор после неполученного отчёта начинает
    # новое ожидание, прошлые заказы не в счёт).
    waiting_order = (
        await session.execute(
            select(BkiRequestOrder.id)
            .where(BkiRequestOrder.application_id == application_id)
            .where(BkiRequestOrder.created_at >= _waiting_since_subquery(application_id))
            .limit(1)
        )
    ).scalar_one_or_none() if request_state == "waiting" else None
    if request_state == "report_only" and await pending_report_only_order(
        session, application, config.bki.in_flight_timeout_minutes,
    ) is not None:
        waiting_order = True
    if waiting_order is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="отчёт уже заказан — ждём ответа бюро")

    if request_state == "retry":
        # Повторный заказ: снова ждём БКИ — заказ ниже относится к этому ожиданию.
        reopen_for_bki(session, application, employee_id=employee.id)
        await session.flush()
    # Нет согласия на КИ (CRM не прислала, или ручная заявка из старой формы)
    # или оно просрочено — сотрудник, заказывая отчёт, подтверждает, что
    # согласие у клиента есть (решение владельца 05.12.2026); пишем в аудит.
    consent_confirmed = not _consent_bki_valid(application, config.bki.consent_max_age_days)
    if consent_confirmed:
        application.consent_bki_at = datetime.now(timezone.utc)
    session.add(BkiRequestOrder(application_id=application_id, report_type=payload.report_type, employee_id=employee.id))
    await record_audit(
        session, employee_id=employee.id, action="request_bki_report",
        object_type="application", object_id=application_id, request=request,
        details={"report_type": payload.report_type, **({"consent_confirmed_by_employee": True} if consent_confirmed else {})},
    )
    await session.commit()

    from app.tasks.stage_b import fetch_bki_report_only_task, request_bki_report_task

    if request_state == "report_only":
        fetch_bki_report_only_task.delay(str(application_id))
    else:
        request_bki_report_task.delay(str(application_id))
    return BkiRequestOut(status="queued", report_type=payload.report_type)


def _waiting_since_subquery(application_id: UUID):
    return (
        select(StatusHistory.created_at)
        .where(StatusHistory.application_id == application_id, StatusHistory.to_status == "awaiting_bki")
        .order_by(StatusHistory.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )

