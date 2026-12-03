"""Проверки человека по всем его заявкам (решение владельца 03.12.2026).

- GET /api/applications/{id}/person-checks — ручные проверки (ФССП,
  банкротство) заявителя и поручителя из других заявок того же человека: с
  датой, номером заявки и отметкой «устарели». Карточка показывает их, пока в
  самой заявке проверку не прошли; на решение они не влияют.
- GET /api/clients/{id}/checks — профиль человека: последний ответ каждого
  источника по всем его заявкам (заявителем или поручителем).

Ничего не пишут, кроме audit_log (view_client — просмотр персданных)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.applications import FsspProductionOut, _fssp_details
from app.db import get_session
from app.engine.compliance_overrides import suppress_reviewed_false_positive
from app.engine.guarantors import current_guarantor
from app.engine.person_checks import (
    CARRIED_SOURCES,
    PersonCheck,
    is_stale,
    latest_person_checks,
    stale_after_days,
)
from app.engine.schema import RulesetConfig
from app.engine.versions import get_active_ruleset_version, load_config
from app.models import Application, Client, Employee
from app.security.audit import record_audit
from app.security.deps import has_full_pii, require_roles

router = APIRouter(prefix="/api", tags=["person-checks"])

_VIEW_ROLES = ("admin", "operator", "viewer")
# МВД (отменённый реестр) нигде не показываем — как в карточке.
_HIDDEN_SOURCES = ("mvd",)


class PersonCheckOut(BaseModel):
    """Проверка человека из другой его заявки."""

    # Субъект ЭТОЙ заявки, к которому относится проверка (applicant / guarantor
    # + id поручителя этой заявки) — карточка ставит её под его строку.
    subject_type: str
    subject_id: UUID | None
    source: str
    status: str
    checked_at: datetime
    from_application_id: UUID
    from_application_number: int
    # Кем человек был в той заявке.
    from_subject_type: str
    stale: bool
    stale_after_days: int | None
    parsed: dict[str, Any] | None
    fssp_details: list[FsspProductionOut] | None = None


class PersonChecksResponse(BaseModel):
    items: list[PersonCheckOut]


class ClientCheckOut(BaseModel):
    source: str
    status: str
    checked_at: datetime
    application_id: UUID
    application_number: int
    subject_type: str
    # Только для ручных проверок (ФССП, банкротство) — у остальных срока нет.
    stale: bool | None
    stale_after_days: int | None
    parsed: dict[str, Any] | None
    fssp_details: list[FsspProductionOut] | None = None


class ClientChecksResponse(BaseModel):
    items: list[ClientCheckOut]


async def _active_config(session: AsyncSession) -> RulesetConfig | None:
    row = await get_active_ruleset_version(session)
    return load_config(row) if row is not None else None


def _carried_out(
    item: PersonCheck, *, subject_type: str, subject_id: UUID | None, config: RulesetConfig | None, full_pii: bool,
) -> PersonCheckOut:
    days = stale_after_days(config, item.check.source)
    return PersonCheckOut(
        subject_type=subject_type, subject_id=subject_id, source=item.check.source, status=item.check.status,
        checked_at=item.checked_at, from_application_id=item.application_id,
        from_application_number=item.application_number, from_subject_type=item.check.subject_type,
        stale=is_stale(item.checked_at, days), stale_after_days=days,
        parsed=item.check.parsed if full_pii else None,
        fssp_details=_fssp_details(item.check, full_pii),
    )


@router.get("/applications/{application_id}/person-checks", response_model=PersonChecksResponse)
async def application_person_checks(
    application_id: UUID,
    request: Request,
    employee: Employee = Depends(require_roles(*_VIEW_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> PersonChecksResponse:
    application = await session.get(Application, application_id)
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="заявка не найдена")

    subjects: list[tuple[str, UUID | None, UUID]] = []
    if application.client_id is not None:
        subjects.append(("applicant", None, application.client_id))
    guarantor = await current_guarantor(session, application.id)
    if guarantor is not None and guarantor.client_id is not None:
        subjects.append(("guarantor", guarantor.id, guarantor.client_id))
    if not subjects:
        return PersonChecksResponse(items=[])

    config = await _active_config(session)
    full_pii = has_full_pii(employee)
    items: list[PersonCheckOut] = []
    for subject_type, subject_id, client_id in subjects:
        latest = await latest_person_checks(
            session, client_id=client_id, sources=CARRIED_SOURCES, exclude_application_id=application.id,
        )
        for source in CARRIED_SOURCES:
            if source in latest:
                items.append(_carried_out(
                    latest[source], subject_type=subject_type, subject_id=subject_id, config=config, full_pii=full_pii,
                ))

    if items and full_pii:
        for subject_type, _subject_id, client_id in subjects:
            await record_audit(
                session, employee_id=employee.id, action="view_client", object_type="client", object_id=client_id,
                request=request, details={"application_id": str(application.id), "subject_type": subject_type},
            )
        await session.commit()
    return PersonChecksResponse(items=items)


@router.get("/clients/{client_id}/checks", response_model=ClientChecksResponse)
async def client_checks(
    client_id: UUID,
    request: Request,
    employee: Employee = Depends(require_roles(*_VIEW_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> ClientChecksResponse:
    client = await session.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="клиент не найден")

    config = await _active_config(session)
    full_pii = has_full_pii(employee)
    latest = await latest_person_checks(session, client_id=client_id)
    items: list[ClientCheckOut] = []
    for source, item in sorted(latest.items(), key=lambda pair: pair[1].checked_at, reverse=True):
        if source in _HIDDEN_SOURCES:
            continue
        check_status = item.check.status
        if source == "rosfinmon":
            # Совпадение с перечнем, признанное ложным, — как в решении по заявке.
            check_status, _parsed = await suppress_reviewed_false_positive(
                session, client_id=client_id, check_status=check_status, check_parsed=item.check.parsed,
            )
        carried = source in CARRIED_SOURCES
        days = stale_after_days(config, source) if carried else None
        items.append(ClientCheckOut(
            source=source, status=check_status, checked_at=item.checked_at,
            application_id=item.application_id, application_number=item.application_number,
            subject_type=item.check.subject_type,
            stale=is_stale(item.checked_at, days) if carried else None, stale_after_days=days,
            parsed=item.check.parsed if full_pii else None,
            fssp_details=_fssp_details(item.check, full_pii),
        ))

    if full_pii:
        await record_audit(
            session, employee_id=employee.id, action="view_client", object_type="client", object_id=client_id,
            request=request, details={"what": "checks"},
        )
        await session.commit()
    return ClientChecksResponse(items=items)
