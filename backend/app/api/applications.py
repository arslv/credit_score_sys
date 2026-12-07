"""T12: заявки — список и карточка, только просмотр (решения принимаются в
системе заказчика, ТЗ «Карточка заявки»). T23 (решение владельца): роли
admin/operator/viewer, персданные видят все три; каждый просмотр с ПД —
в audit_log."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ValidationError
from sqlalchemy import Text, and_, case, cast, exists, func, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.engine.pipeline import _subject_from_ocr, unwrap_ocr_fields
from app.engine.rules import resolve_matrix_overrides
from app.engine.client_rating import compute_client_rating
from app.engine.fssp_alerts import active_alert_condition
from app.engine.guarantors import current_guarantor
from app.engine.versions import get_active_ruleset_version, load_config
from app.integrations.status_mapping import _render_rule_text, build_operator_comment, get_all_reason_notes
from app.api.search import all_tokens_match, any_of, like_pattern, search_tokens
from app.models import (
    Application,
    BkiBureauCheck,
    BkiReport,
    BkiRequestOrder,
    Check,
    Client,
    Decision,
    Document,
    Employee,
    ExternalSnapshot,
    FeatureSnapshot,
    FreezeLift,
    FsspPostDecisionAlert,
    GoodsCategory,
    Guarantor,
    ManualOverride,
    OcrResult,
    RulesetVersion,
    StatusHistory,
)
from app.security.audit import record_audit
from app.security.deps import ROLES_WITH_FULL_PII, get_current_employee, require_roles
from app.security.pagination import Page, PageParams
from app.sources.base import Subject
from app.sources.factory import build_fns_egrip_source, build_fns_npd_source
from app.sources.fssp import parse_fssp_details
from app.sources.spectrum import credit_history_details
from app.sources.runner import record_check
from app.storage.base import Storage

router = APIRouter(prefix="/api/applications", tags=["applications"])
logger = structlog.get_logger(__name__)

_MASKED_NAME = "Клиент скрыт"


def _join_name(parts: list) -> str | None:
    name = " ".join(p.strip() for p in parts if isinstance(p, str) and p.strip())
    return name or None


def _form_name(application: Application) -> str | None:
    """ФИО из анкеты new-order (или ручной заявки) — пока клиента ещё нет
    (паспорт не проверен), чтобы в списке и карточке было видно, кто это."""
    profile = application.profile or {}
    return _join_name([profile.get("last_name"), profile.get("first_name"), profile.get("middle_name")])


async def _application_name(session: AsyncSession, application: Application) -> str | None:
    """ФИО этой заявки: из последних паспортных данных (после правки анкеты —
    уже исправленное), иначе из анкеты. Запись clients хранит данные с
    первого появления клиента (app/engine/clients.py) и для заявки может
    быть устаревшей."""
    ocr_row = (
        await session.execute(
            select(OcrResult).where(OcrResult.application_id == application.id)
            .order_by(OcrResult.created_at.desc()).limit(1)
        )
    ).scalars().first()
    if ocr_row is not None:
        fields = unwrap_ocr_fields(ocr_row.fields)

        def value(name: str):
            entry = fields.get(name)
            return entry.get("value") if isinstance(entry, dict) else entry

        name = _join_name([value("last_name"), value("first_name"), value("middle_name")])
        if name:
            return name
    return _form_name(application)
# T17, часть 4 (ваше указание): оператор видит ФИО в СПИСКЕ заявок тоже (раньше —
# только в карточке). Остальные списки/экраны по-прежнему по ROLES_WITH_FULL_PII.
_LIST_PII_ROLES = (*ROLES_WITH_FULL_PII, "operator")
# Часовой пояс сервиса — для «Сегодня» (заявки за текущие сутки по Москве).
_SERVICE_TZ = ZoneInfo("Europe/Moscow")
_VIEW_ROLES = ("admin", "viewer", "operator")
# T23: фото и кредитный отчёт — admin и operator (к operator перешёл разбор
# совпадений с перечнем, для него нужно сверить человека).
_PHOTO_ROLES = ("admin", "operator", "viewer")  # T23: без скрытия персданных
_CREDIT_REPORT_ROLES = ("admin", "operator", "viewer")
_RETRY_ROLES = ("admin",)
# T16 (ваша правка): ПД в КАРТОЧКЕ заявки (не в списке, не у клиентов, не в
# симуляции правил — там has_full_pii/ROLES_WITH_FULL_PII не меняем) —
# operator нужно видеть ФИО/дату рождения/адрес регистрации заявителя и
# поручителя, чтобы выбрать регион ФССП и отличить должника из найденного
# производства от однофамильца. Фото и кредитный отчёт — не входят
# (_PHOTO_ROLES/_CREDIT_REPORT_ROLES выше не трогаем), не запрошено.
_DETAIL_PII_ROLES = (*ROLES_WITH_FULL_PII, "operator")
# Только эти источники имеют смысл повторять руками (ваше уточнение):
# МВД/Росфинмониторинг/чёрный список — локальные (БД), их "недоступность" —
# не то, что чинится нажатием кнопки; БКИ — платный запрос, повтор только
# через «Рассмотреть» оператором; ФССП (T16) — вообще не через эту кнопку,
# у него свой экран с капчей (app/api/fssp.py).
_RETRYABLE_SOURCES = ("fns_inn", "fns_npd", "fns_egrip")
# Повтор — когда источник не дал ответа: недоступен или упал с ошибкой
# (решение владельца 16.11.2026: «ошибка проверки» тоже повторяется); ИНН —
# ещё и когда налоговая его не нашла (данные могли поправить в анкете).
_RETRYABLE_STATUSES = ("source_unavailable", "error")


def _can_retry(source: str, status: str) -> bool:
    if source not in _RETRYABLE_SOURCES:
        return False
    return status in _RETRYABLE_STATUSES or (source == "fns_inn" and status == "no_data")


def get_storage(request: Request) -> Storage:
    return request.app.state.storage


class ApplicationListItem(BaseModel):
    id: UUID
    number: int
    external_id: str
    # live — из CRM; manual — заведена вручную в админке (в CRM её нет).
    source: str
    submitted_at: datetime
    client_name: str | None
    goods_price: Decimal
    goods_name: str
    requested_amount: Decimal
    term_months: int
    status: str
    stage_a_outcome: str | None
    stage_b_outcome: str | None
    score: Decimal | None
    has_override: bool
    override_matches_system: bool | None
    # Очередь роли (только для «Требуют действия»): вид действия (точка-цвет),
    # короткий текст и момент, с которого заявка ждёт этой роли.
    action_kind: str | None
    action_text: str | None
    waiting_since: datetime | None
    # Как в списке CRM (решение владельца 23.11.2026): точка продаж из анкеты,
    # сколько анкет (заявитель + поручители) и когда система приняла решение.
    sales_point: str | None = None
    anket_count: int = 1
    # Сколько заявок у этого человека в нашей системе (решение владельца
    # 03.12.2026 — вместо «анкет»); человек не определён — 1.
    application_count: int = 1
    decided_at: datetime | None = None
    # Итог оператора CRM (approve | reject) после последнего решения системы.
    crm_decision: str | None = None
    # Итог пришёл недавно — заявка ещё видна в «Новых» до new_linger_until
    # (с new_linger_since); иначе оба None.
    new_linger_since: datetime | None = None
    new_linger_until: datetime | None = None


async def _latest_outcome(session: AsyncSession, application_id: UUID, stage: str) -> Decision | None:
    return (
        await session.execute(
            select(Decision)
            .where(Decision.application_id == application_id, Decision.stage == stage)
            .order_by(Decision.created_at.desc())
            .limit(1)
        )
    ).scalars().first()


def _freeze_pending_clause():
    """Есть решение с заморозкой по перечню, которое комплаенс ещё не снял
    (FreezeLift привязан к конкретному решению — decision_id)."""
    return exists(
        select(Decision.id).where(
            Decision.application_id == Application.id,
            Decision.freeze.is_(True),
            ~exists(select(FreezeLift.id).where(FreezeLift.decision_id == Decision.id)),
        )
    )


def _fssp_unchecked_gray_clause():
    """Серая зона из-за непроверенной ФССП (стадия Б, reason FSSP_NOT_CHECKED)."""
    return exists(
        select(Decision.id).where(
            Decision.application_id == Application.id,
            Decision.stage == "B",
            Decision.reason_code == "FSSP_NOT_CHECKED",
        )
    )


def _latest_override_mismatch_clause():
    """Последний итог оператора не совпадает с последним решением нашего
    сервиса — «оператор изменил статус» (то же, что в _to_item: override_matches)."""
    # T23: подзапросы вложены на два уровня (внутри exists) — без явного
    # correlate(Application) каждый брал свой FROM applications и не был
    # привязан к строке заявки: одно расхождение где угодно ставило в очередь
    # admin ВСЕ заявки. Вложенная выборка override — через псевдоним, иначе
    # она коррелирует с manual_overrides внешнего exists.
    latest_outcome = _latest_outcome_subquery()
    newer = aliased(ManualOverride)
    latest_override = (
        select(newer.id)
        .where(newer.application_id == Application.id)
        .order_by(newer.created_at.desc())
        .limit(1)
        .correlate(Application)
        .scalar_subquery()
    )
    return exists(
        select(ManualOverride.id).where(
            ManualOverride.application_id == Application.id,
            ManualOverride.id == latest_override,
            ManualOverride.to_outcome != latest_outcome,
            # Решение CRM по серой зоне — не расхождение (зеркало _to_item).
            Application.status != "gray_zone",
        )
    )


def _latest_outcome_subquery():
    """Исход последнего решения нашего сервиса по заявке внешнего запроса."""
    return (
        select(Decision.outcome)
        .where(Decision.application_id == Application.id)
        .order_by(Decision.created_at.desc())
        .limit(1)
        .correlate(Application)
        .scalar_subquery()
    )


def _latest_override_at_expr():
    """Момент последнего итога оператора, если он расходится с решением."""
    latest_outcome = _latest_outcome_subquery()
    return (
        select(ManualOverride.created_at)
        .where(ManualOverride.application_id == Application.id, ManualOverride.to_outcome != latest_outcome)
        .order_by(ManualOverride.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )


# T17, часть 4 (ваше указание): у каждой роли своя очередь «Требуют действия».
# Заявка, которую роль ничего сделать не может, в её очередь не попадает.
_QUEUE_ROLES = ("operator", "admin")

# Вкладки списка (решение владельца 03.12.2026): «Новые» — CRM по заявке ещё
# не решила (какой бы ни была наша проверка), «Решённые в CRM» — оператор CRM
# одобрил или отказал после последнего решения нашего сервиса. Заявка, ручная
# (в CRM её нет), решена, когда у нас итоговый статус.
_FINAL_STATUSES = ("rejected_a", "rejected_b", "approved", "contracted", "expired")
# Только что решённая заявка ещё 5 минут видна в «Не решены» — бледной, с
# кольцом-таймером, чтобы не пропадала на глазах (решение владельца
# 05.12.2026, было 30). В счётчик «Не решены» не входит.
_NEW_LINGER = timedelta(minutes=5)

# Итог оператора CRM (manual_overrides.to_outcome): approve/reject — вход
# /status; approved/rejected — старый путь через конфликт записи статуса.
_CRM_APPROVE = ("approve", "approved")
_CRM_REJECT = ("reject", "rejected")


def _status_since_expr():
    """С какого момента заявка в текущем статусе (последняя запись истории)."""
    return (
        select(func.max(StatusHistory.created_at))
        .where(StatusHistory.application_id == Application.id, StatusHistory.to_status == Application.status)
        .correlate(Application)
        .scalar_subquery()
    )


def _crm_decided_at_expr():
    """Когда оператор CRM решил (одобрил / отказал) после последнего решения
    нашего сервиса; NULL — ещё не решил."""
    latest_decision_at = (
        select(func.max(Decision.created_at))
        .where(Decision.application_id == Application.id)
        .correlate(Application)
        .scalar_subquery()
    )
    return (
        select(func.max(ManualOverride.created_at))
        .where(
            ManualOverride.application_id == Application.id,
            ManualOverride.to_outcome.in_(_CRM_APPROVE + _CRM_REJECT),
            ManualOverride.created_at >= func.coalesce(latest_decision_at, Application.submitted_at),
        )
        .correlate(Application)
        .scalar_subquery()
    )


def _crm_decided_clause():
    """Оператор CRM уже решил после последнего решения нашего сервиса."""
    return _crm_decided_at_expr().is_not(None)


def _resolved_at_expr():
    """Когда заявка решена: решение CRM; у ручной — вход в итоговый статус."""
    return case(
        (
            and_(Application.source == "manual", Application.status.in_(_FINAL_STATUSES)),
            func.coalesce(_status_since_expr(), Application.submitted_at),
        ),
        else_=_crm_decided_at_expr(),
    )


def _resolved_clause():
    return _resolved_at_expr().is_not(None)


def _new_view_clause():
    """«Новые»: не решена — или решена меньше _NEW_LINGER назад."""
    return or_(
        ~_resolved_clause(),
        _resolved_at_expr() >= datetime.now(timezone.utc) - _NEW_LINGER,
    )


def _gray_open_clause():
    """Серая зона, по которой CRM ещё не решила — вкладка «Серая зона»."""
    return and_(Application.status == "gray_zone", ~_crm_decided_clause())


def _application_search(token: str):
    """Слово нашлось в заявке: ФИО и телефон из анкеты, клиент по паспорту,
    паспортные данные (последние и прежние — после правки анкеты), № в CRM
    или наш номер (№6, 6)."""
    pattern = like_pattern(token)

    def has(column):
        return column.ilike(pattern, escape="\\")

    client_match = Application.client_id.in_(
        select(Client.id).where(
            or_(has(Client.last_name), has(Client.first_name), has(Client.middle_name), has(Client.phone))
        )
    )
    passport_match = exists(
        select(OcrResult.id).where(OcrResult.application_id == Application.id, has(cast(OcrResult.fields, Text)))
    )
    digits = token.lstrip("№#")
    return any_of(
        *(has(Application.profile[key].astext) for key in ("last_name", "first_name", "middle_name", "phone")),
        client_match,
        passport_match,
        has(Application.external_id),
        Application.number == int(digits) if digits.isdigit() and len(digits) < 18 else None,
    )


def _queue_clause(role: str):
    """SQL-условие очереди роли (зеркало _queue_entry — держать в синхроне)."""
    # T23: роли compliance/risk_manager слиты — заморозки по перечню ждут и
    # оператора, и админа; серая зона и расхождения — админа.
    # Заявка ждёт заказа отчёта БКИ (awaiting_bki) — действие сотрудника,
    # в очереди обеих ролей (решение владельца 16.11.2026).
    if role == "operator":
        return or_(
            Application.status.in_(("ocr_failed", "awaiting_bki")),
            and_(_gray_open_clause(), _fssp_unchecked_gray_clause()),
            _freeze_pending_clause(),
        )
    if role == "admin":
        return or_(
            Application.status == "awaiting_bki",
            _gray_open_clause(),
            _latest_override_mismatch_clause(),
            _freeze_pending_clause(),
        )
    return None


def _latest_decision_at_expr(stage: str):
    return (
        select(func.max(Decision.created_at))
        .where(Decision.application_id == Application.id, Decision.stage == stage)
        .scalar_subquery()
    )


def _queue_waiting_expr(role: str):
    """SQL-выражение «ждёт с» для очереди роли — то же, что _queue_entry, но в
    SQL: сортировка и страница делаются в базе, а не в Python по всем заявкам."""
    status_since = (
        select(func.max(StatusHistory.created_at))
        .where(StatusHistory.application_id == Application.id, StatusHistory.to_status == Application.status)
        .scalar_subquery()
    )
    fallback = Application.submitted_at
    freeze_since = (
        select(func.max(Decision.created_at))
        .where(
            Decision.application_id == Application.id,
            Decision.freeze.is_(True),
            ~exists(select(FreezeLift.id).where(FreezeLift.decision_id == Decision.id)),
        )
        .scalar_subquery()
    )
    # T23: заморозка по перечню — в очередях обеих ролей (бывшая очередь compliance).
    if role == "operator":
        expr = case(
            (Application.status.in_(("ocr_failed", "awaiting_bki")), status_since),
            (Application.status == "gray_zone", _latest_decision_at_expr("B")),
            else_=freeze_since,
        )
    elif role == "admin":
        expr = case(
            (Application.status == "awaiting_bki", status_since),
            (Application.status == "gray_zone", _latest_decision_at_expr("B")),
            else_=func.coalesce(_latest_override_at_expr(), freeze_since),
        )
    else:
        return fallback
    return func.coalesce(expr, fallback)


def _queue_entry(
    role: str,
    status: str,
    latest_b: Decision | None,
    freeze_at: datetime | None,
    mismatch_override: ManualOverride | None,
    status_since: datetime,
    crm_decided: bool = False,
) -> tuple[str, str, datetime] | None:
    """(вид действия, короткий текст, с какого момента ждёт) — если заявка в
    очереди этой роли, иначе None. Короткие тексты — для колонки списка; полные
    формулировки — в карточке."""
    if role == "operator":
        # Этапа «звонок» нет (решение владельца 16.11.2026): «передано
        # оператору» в очередь не попадает; паспорт не распознан — анкету
        # заполняют в админке («Изменить анкету»).
        if status == "ocr_failed":
            return ("data", "Заполнить анкету", status_since)
        if status == "awaiting_bki":
            return ("bki", "Запросить КИ", status_since)
        if (
            status == "gray_zone" and not crm_decided
            and latest_b is not None and latest_b.reason_code == "FSSP_NOT_CHECKED"
        ):
            return ("fssp", "Проверить ФССП", latest_b.created_at)
        if freeze_at is not None:
            return ("compliance", "Проверить совпадение с перечнем", freeze_at)
        return None
    if role == "admin":
        if status == "awaiting_bki":
            return ("bki", "Запросить КИ", status_since)
        if status == "gray_zone" and not crm_decided:
            return ("gray", "Решение по серой зоне", latest_b.created_at if latest_b else status_since)
        if mismatch_override is not None:
            return ("override", "Проверить изменение", mismatch_override.created_at)
        if freeze_at is not None:
            return ("compliance", "Проверить совпадение с перечнем", freeze_at)
        return None
    return None


def _service_today_start_utc() -> datetime:
    """Начало текущих суток по Москве, в UTC — для фильтра «Сегодня»."""
    now_local = datetime.now(_SERVICE_TZ)
    return now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


@router.get("/quick-counts")
async def quick_counts(
    status_filter: str | None = Query(None, alias="status"),
    q: str | None = Query(None, max_length=200),
    employee: Employee = Depends(require_roles(*_VIEW_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> dict[str, int | None]:
    """Счётчики быстрых фильтров списка (макет «Заявки»): тот же набор условий,
    что у самих фильтров в list_applications, — цифра на чипе совпадает со
    списком, который откроется по клику. Поиск и фильтр «Статус» тоже
    учитываются (05.12.2026: при поиске чип показывал 4, а список был пуст)."""
    base = []
    tokens = search_tokens(q)
    if tokens:
        base.append(all_tokens_match(tokens, _application_search))
    if status_filter:
        statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
        base.append(Application.status.in_(statuses))

    async def _count(*conditions) -> int:
        stmt = select(func.count(Application.id))
        for condition in (*base, *conditions):
            stmt = stmt.where(condition)
        return (await session.execute(stmt)).scalar_one()

    queue = _queue_clause(employee.role)
    return {
        # None — у роли нет своей очереди (наблюдатель, администратор): чип не показываем.
        "action": await _count(queue) if queue is not None else None,
        "new": await _count(~_resolved_clause()),
        "decided": await _count(_resolved_clause()),
        "gray": await _count(_gray_open_clause()),
        "today": await _count(Application.submitted_at >= _service_today_start_utc()),
        "all": await _count(),
    }


@router.get("", response_model=Page[ApplicationListItem])
async def list_applications(
    params: PageParams = Depends(),
    status_filter: str | None = Query(None, alias="status"),
    submitted_from: date | None = None,
    submitted_to: date | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    goods_category_code: str | None = None,
    has_override: bool | None = None,
    ocr_failed_only: bool = False,
    source_unavailable_only: bool = False,
    # «Расхождения с оператором» — главный инструмент риск-менеджера (ТЗ,
    # «Список заявок»): не просто «есть override» (has_override), а override,
    # который НЕ СОВПАЛ с решением системы. Сравнение по override_matches_system
    # уже не выражается плоским условием в SQL (нужен самый свежий override И
    # самое свежее решение по заявке) — материализуем кандидатов и сравниваем
    # в Python (см. цикл ниже), как уже делает total= для остальных фильтров.
    discrepancies_only: bool = False,
    # Быстрые фильтры макета: action — «Требуют действия», gray — «Серая зона»,
    # today — «Сегодня» (по Москве), all — без ограничения.
    view: str = Query("all", pattern="^(action|new|decided|gray|today|all)$"),
    # Поиск (решение владельца 16.11.2026): ФИО, телефон, № заявки, № в CRM,
    # паспортные данные — см. _application_search.
    q: str | None = Query(None, max_length=200),
    employee: Employee = Depends(require_roles(*_VIEW_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> Page[ApplicationListItem]:
    stmt = select(Application)
    tokens = search_tokens(q)
    if tokens:
        stmt = stmt.where(all_tokens_match(tokens, _application_search))
    queue = _queue_clause(employee.role) if view == "action" else None
    if view == "action":
        if queue is None:
            return Page(items=[], total=0, page=params.page, page_size=params.page_size)
        stmt = stmt.where(queue)
    elif view == "new":
        stmt = stmt.where(_new_view_clause())
    elif view == "decided":
        stmt = stmt.where(_resolved_clause())
    elif view == "gray":
        stmt = stmt.where(_gray_open_clause())
    elif view == "today":
        stmt = stmt.where(Application.submitted_at >= _service_today_start_utc())
    if status_filter:
        # Несколько статусов через запятую — «Отказ» в фильтре это rejected_a и rejected_b.
        statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
        stmt = stmt.where(Application.status.in_(statuses))
    if submitted_from:
        stmt = stmt.where(Application.submitted_at >= submitted_from)
    if submitted_to:
        stmt = stmt.where(Application.submitted_at < submitted_to)
    if amount_min is not None:
        stmt = stmt.where(Application.requested_amount >= amount_min)
    if amount_max is not None:
        stmt = stmt.where(Application.requested_amount <= amount_max)
    if goods_category_code:
        stmt = stmt.where(
            Application.goods_category_id.in_(
                select(GoodsCategory.id).where(GoodsCategory.code == goods_category_code)
            )
        )
    if ocr_failed_only:
        stmt = stmt.where(Application.status == "ocr_failed")
    if discrepancies_only:
        has_override = True
    if has_override is not None:
        override_exists = exists(
            select(ManualOverride.id).where(ManualOverride.application_id == Application.id)
        )
        stmt = stmt.where(override_exists if has_override else ~override_exists)
    if source_unavailable_only:
        stmt = stmt.where(
            exists(
                select(Check.id).where(
                    Check.application_id == Application.id, Check.status == "source_unavailable"
                )
            )
        )
    stmt = stmt.order_by(Application.submitted_at.desc())

    list_pii = employee.role in _LIST_PII_ROLES

    async def _to_item(application: Application) -> tuple[ApplicationListItem, bool | None]:
        client_name = None
        if list_pii:
            client_name = await _application_name(session, application)
            if client_name is None and application.client_id is not None:
                client = await session.get(Client, application.client_id)
                if client is not None:
                    client_name = f"{client.last_name} {client.first_name} {client.middle_name or ''}".strip()
        elif application.client_id is not None:
            client_name = _MASKED_NAME

        decision_a = await _latest_outcome(session, application.id, "A")
        decision_b = await _latest_outcome(session, application.id, "B")
        override = (
            await session.execute(
                select(ManualOverride)
                .where(ManualOverride.application_id == application.id)
                .order_by(ManualOverride.created_at.desc())
                .limit(1)
            )
        ).scalars().first()

        freeze_at = (
            await session.execute(
                select(func.max(Decision.created_at)).where(
                    Decision.application_id == application.id,
                    Decision.freeze.is_(True),
                    ~exists(select(FreezeLift.id).where(FreezeLift.decision_id == Decision.id)),
                )
            )
        ).scalar_one()
        status_since = (
            await session.execute(
                select(func.max(StatusHistory.created_at)).where(
                    StatusHistory.application_id == application.id,
                    StatusHistory.to_status == application.status,
                )
            )
        ).scalar_one() or application.submitted_at

        latest_decision = decision_b or decision_a
        override_matches = None
        if override is not None and latest_decision is not None:
            override_matches = override.to_outcome == latest_decision.outcome
        # Решение CRM по серой зоне — не расхождение: серая зона и ждала его.
        mismatch_override = (
            override if override_matches is False and application.status != "gray_zone" else None
        )
        crm_decision = None
        if override is not None and (latest_decision is None or override.created_at >= latest_decision.created_at):
            if override.to_outcome in _CRM_APPROVE:
                crm_decision = "approve"
            elif override.to_outcome in _CRM_REJECT:
                crm_decision = "reject"
        entry = _queue_entry(
            employee.role, application.status, decision_b, freeze_at, mismatch_override, status_since,
            crm_decided=crm_decision is not None,
        )
        if application.source == "manual":
            resolved_at = status_since if application.status in _FINAL_STATUSES else None
        else:
            resolved_at = override.created_at if crm_decision is not None else None
        linger_until = resolved_at + _NEW_LINGER if resolved_at is not None else None
        lingering = linger_until is not None and datetime.now(timezone.utc) < linger_until

        snapshot_b = (
            await session.execute(
                select(ExternalSnapshot.payload_raw)
                .where(ExternalSnapshot.application_id == application.id, ExternalSnapshot.stage == "B")
                .order_by(ExternalSnapshot.received_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none() or {}
        stage_b_deal = ((snapshot_b.get("stage_b") or {}).get("deal") or {})
        application_count = 1
        if application.client_id is not None:
            application_count = (
                await session.execute(
                    select(func.count(Application.id)).where(Application.client_id == application.client_id)
                )
            ).scalar_one()
        crm_guarantors = (snapshot_b.get("crm_raw") or {}).get("guarantors")
        guarantors = (
            len(crm_guarantors) if isinstance(crm_guarantors, list)
            else (1 if (snapshot_b.get("stage_b") or {}).get("guarantor") else 0)
        )

        item = ApplicationListItem(
            id=application.id, number=application.number, external_id=application.external_id,
            source=application.source,
            submitted_at=application.submitted_at, client_name=client_name,
            goods_price=application.goods_price, goods_name=application.goods_name,
            requested_amount=application.requested_amount, term_months=application.term_months,
            status=application.status,
            stage_a_outcome=decision_a.outcome if decision_a else None,
            stage_b_outcome=decision_b.outcome if decision_b else None,
            score=(decision_b.score if decision_b else None),
            has_override=override is not None,
            override_matches_system=override_matches,
            action_kind=entry[0] if entry else None,
            action_text=entry[1] if entry else None,
            waiting_since=entry[2] if entry else None,
            sales_point=stage_b_deal.get("sales_point") or None,
            anket_count=1 + guarantors,
            application_count=application_count,
            decided_at=latest_decision.created_at if latest_decision else None,
            crm_decision=crm_decision,
            new_linger_since=resolved_at if lingering else None,
            new_linger_until=linger_until if lingering else None,
        )
        return item, override_matches

    if view == "action":
        # Очередь роли: дольше всех ждущие — сверху. Сортировка и страница в SQL
        # (раньше — Python по всем заявкам очереди: ~1.3 с на 260 заявок).
        total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        page_stmt = (
            stmt.order_by(None).order_by(_queue_waiting_expr(employee.role).asc(), Application.id)
            .offset(params.offset)
            .limit(params.page_size)
        )
        applications = (await session.execute(page_stmt)).scalars().all()
        items = [(await _to_item(application))[0] for application in applications]
    elif discrepancies_only:
        candidates = (await session.execute(stmt)).scalars().all()
        matched: list[ApplicationListItem] = []
        for application in candidates:
            item, override_matches = await _to_item(application)
            if override_matches is False:
                matched.append(item)
        total = len(matched)
        items = matched[params.offset : params.offset + params.page_size]
    else:
        total = len((await session.execute(stmt)).scalars().all())
        page_stmt = stmt.offset(params.offset).limit(params.page_size)
        applications = (await session.execute(page_stmt)).scalars().all()
        items = [(await _to_item(application))[0] for application in applications]

    return Page(items=items, total=total, page=params.page, page_size=params.page_size)


class DecisionOut(BaseModel):
    id: UUID
    stage: str
    outcome: str
    reason_code: str | None
    freeze: bool
    triggered_rules: list[dict[str, Any]]
    # Человеческим языком, с фактическими значениями и порогом — ТЗ, «Карточка
    # заявки»: «ПДН 58% при пороге 55%», не служебный код. Один на правило —
    # переиспользует те же тексты reason_notes, что и комментарий оператору
    # (T11, app.integrations.status_mapping).
    triggered_rules_text: list[str]
    # Причина целиком, когда сработавших правил в triggered_rules нет, а
    # reason_code есть (например, повторная заморозка по перечню пишет
    # triggered_rules=[] — см. _reject_for_active_freeze): без этого карточка
    # честно не могла бы объяснить отказ. Тот же текст, что в комментарии
    # оператору (build_operator_comment). None для одобрения.
    reason_text: str | None
    score: Decimal | None
    score_source: str | None
    approved_amount: Decimal | None
    approved_term: int | None
    required_down_pay: Decimal | None
    ruleset_version_id: UUID
    created_at: datetime
    # T17, шаг 3 (ваше явное указание): пороги в карточке — ТОЛЬКО из версии
    # правил, по которой принято ИМЕННО ЭТО решение (ruleset_version_id выше),
    # не из текущей активной версии — иначе карточка старого решения «врёт»
    # после правки порогов. auto_approve_above — с учётом матрицы (сумма
    # сделки), тем же способом, что считает движок на момент решения
    # (app.engine.rules.resolve_matrix_overrides).
    score_auto_approve_above: float | None
    score_auto_reject_below: float | None
    pti_max: float | None
    # Фактический ПДН решения (features.pti из снимка признаков стадии Б,
    # тот же порог pti_max выше из версии правил этого решения) — для
    # сравнения «ПДН против порога» в карточке.
    pti: float | None
    # T20: почему ПДН нет — чтобы карточка писала «не вычислимо», а не 0% и
    # не молчала. Только для стадии Б (на стадии А ПДН не считается вовсе):
    # "computed" — посчитан (в т.ч. честный 0%, если действующих кредитов в КИ
    # нет); "no_income" — дохода в анкете нет/нулевой (declared_pti=None в
    # снимке, см. compute_declared_pti_features); "no_credit_history" — КИ не
    # получена (решение до/без БКИ), а ПДН по ТЗ — по фактическим обязательствам.
    # T21: "no_installment" — неизвестен платёж по нашей рассрочке (заказчик
    # не прислал deal.monthly_payment и в правилах не задана наценка).
    pti_status: Literal["computed", "no_income", "no_installment", "no_credit_history"] | None
    # Число действующих кредитов по КИ (features.bki_active_contracts_count) —
    # объясняет ПДН 0%: «действующих кредитов нет».
    bki_active_contracts_count: int | None
    # T21: платёж по нашей рассрочке, вошедший в ПДН, и откуда он: "partner"
    # (deal.monthly_payment из /review) или "tariff" (расчёт по наценке из
    # правил — карточка помечает «рассчитан нами»). None — старое решение
    # (ПДН без рассрочки) или платёж неизвестен.
    installment_payment: Decimal | None
    installment_payment_source: Literal["partner", "tariff"] | None


def _reason_context(**values: Any) -> dict[str, Any]:
    """Подстановки для текста причины: пустые не передаём (останется
    плейсхолдер-заглушка, а не «None»), целые баллы/пороги — без «.00»."""
    context: dict[str, Any] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, (Decimal, float)) and value == int(value) and key != "required_down_pay":
            value = int(value)
        context[key] = value
    return context


class PassportCheckOut(BaseModel):
    """T23: одна проверка паспорта стадии А — видна и когда всё в порядке
    (раньше паспорт появлялся в карточке только при отказе). status: ok —
    в порядке; fail — нарушение, на которое есть стоп-фактор в версии правил
    решения; warn — нарушение без стоп-фактора (только флаг); unknown — не
    удалось проверить (поле не распознано, код не найден в справочнике)."""

    key: str
    status: str


# Признаки стадии А (app.engine.features) → пункт проверки паспорта. Для
# каждого — признаки, которые означают НАРУШЕНИЕ (True = плохо).
_PASSPORT_CHECK_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("format", ("passport_format_invalid",)),
    ("expiry", ("passport_expired",)),
    ("issue_date", ("passport_issue_date_invalid",)),
    ("blank_year", ("passport_blank_year_future", "passport_blank_year_mismatch")),
    ("department_code", ("passport_department_code_flag",)),
    ("reuse", ("passport_reused",)),
)


def _passport_checks(features: dict[str, Any], hard_stop_fields: set[str]) -> list[PassportCheckOut]:
    """Проверки паспорта из снимка признаков стадии А. Пункта нет, если
    признак не считался вовсе (проверка выключена в конфиге — код
    подразделения; старые снимки без признака)."""
    values = dict(features)
    if "passport_format_valid" in values:
        # В снимке хранится «формат верен»; нарушение — обратное.
        values["passport_format_invalid"] = not values["passport_format_valid"]
    # Правило формата в конфиге ссылается на passport_format_valid.
    stop_fields = set(hard_stop_fields)
    if "passport_format_valid" in stop_fields:
        stop_fields.add("passport_format_invalid")

    items: list[PassportCheckOut] = []
    for key, fields in _PASSPORT_CHECK_FIELDS:
        present = [f for f in fields if f in values]
        if key == "department_code" and values.get("passport_department_code_not_found"):
            items.append(PassportCheckOut(key=key, status="unknown"))
            continue
        if not present:
            if key in ("expiry", "issue_date", "blank_year") and "passport_format_valid" in values:
                # Признак считается, но поле не распознано (дата/серия) — честно «не проверено».
                items.append(PassportCheckOut(key=key, status="unknown"))
            continue
        broken = [f for f in present if values[f] is True]
        if not broken:
            status_value = "ok" if all(values[f] is False for f in present) else "unknown"
        else:
            status_value = "fail" if any(f in stop_fields for f in broken) else "warn"
        items.append(PassportCheckOut(key=key, status=status_value))
    return items


class CheckOut(BaseModel):
    id: UUID
    subject_type: str
    subject_id: UUID | None
    source: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    error_text: str | None
    # Сырой ответ и разбор — только ролям с полным доступом (T23: admin; как фото и
    # кредитный отчёт): могут содержать ПД (паспортные поля МВД, ФИО из
    # перечня и т.п.), admin/viewer получают null (см. has_full_pii ниже).
    parsed: dict[str, Any] | None
    response_raw: dict[str, Any] | None
    can_retry: bool
    # ФССП: все производства (действующие и оконченные) с подробностями — из
    # сохранённого ответа сайта, для разворота в карточке. Только показ:
    # решение считается по действующим (parsed.productions).
    fssp_details: list["FsspProductionOut"] | None = None


class FsspProductionItemOut(BaseModel):
    subject: str
    amount: str | None


class FsspProductionOut(BaseModel):
    number: str
    date: str | None
    document: str | None
    status: str  # active | ended
    ended_at: str | None
    end_reason: str | None  # статья окончания, например «ст. 47 ч. 1 п. 1»
    items: list[FsspProductionItemOut]
    department: str | None
    # Остаток долга по производству — «Сумма долга» на сайте ФССП.
    debt_rest: str | None = None


def _fssp_details(check, full_pii: bool) -> list[FsspProductionOut] | None:
    """Разбор сохранённого ответа ФССП (checks.response_raw.html) — и для
    проверок, сделанных до появления подробностей: ответ хранится целиком."""
    if check.source != "fssp" or not full_pii:
        return None
    html = (check.response_raw or {}).get("html")
    if not isinstance(html, str):
        return None
    details = parse_fssp_details(html)
    return [FsspProductionOut(**d) for d in details] if details is not None else None


CheckOut.model_rebuild()


class StatusHistoryOut(BaseModel):
    from_status: str | None
    to_status: str
    actor_type: str
    employee_id: UUID | None
    created_at: datetime


class DocumentOut(BaseModel):
    id: UUID
    kind: str
    mime: str
    size_bytes: int
    uploaded_at: datetime


class ManualOverrideOut(BaseModel):
    id: UUID
    # Этап решения, которое переопределили: «передано оператору» на стадии А
    # и «серая зона» на стадии Б — разные подписи, поэтому этап нужен фронту.
    decision_stage: str | None
    from_outcome: str
    to_outcome: str
    reason_code: str
    comment: str | None
    created_at: datetime


class OcrResultOut(BaseModel):
    provider: str
    fields: dict[str, Any]
    min_confidence: Decimal | None
    created_at: datetime


class ExternalSnapshotOut(BaseModel):
    id: UUID
    stage: str
    payload_raw: dict[str, Any]
    received_at: datetime


class ClientRatingItemOut(BaseModel):
    criterion: str
    title: str
    # Что именно учтено (возраст, место работы, район прописки) — ПД, только
    # ролям с полным доступом к карточке; остальным null (баллы видны всем).
    value: str | None
    label: str
    points: int | None
    # T23: границы критерия по правилам — «+100 из 100».
    min_points: int
    max_points: int


class GuarantorReasonOut(BaseModel):
    reason: str
    satisfied: bool


class ClientRatingOut(BaseModel):
    """T23: рейтинг клиента по скоркарте заказчика — информационно, на решение
    не влияет (affects_decision=false), см. app/engine/client_rating.py."""

    total: int
    # T23: границы суммы по правилам — от худшего до лучшего клиента.
    min_total: int
    max_total: int
    items: list[ClientRatingItemOut]
    guarantor_reasons: list[GuarantorReasonOut]
    guarantor_present: bool
    not_yet_counted: list[str]
    affects_decision: bool
    ruleset_version: int


class BureauCheckOut(BaseModel):
    id: UUID
    subject_type: str
    source: str
    block: str
    status: str
    report_type: str | None
    created_at: datetime
    parsed: dict[str, Any] | None


class BkiReportTypeOut(BaseModel):
    code: str
    label: str
    allows_approval: bool


class BkiOrderOut(BaseModel):
    report_type: str
    label: str
    employee_name: str | None
    created_at: datetime
    # Заказ сделан в текущем ожидании (после последнего перехода в
    # awaiting_bki) — ответа бюро ещё нет; False — заказ прошлого круга.
    pending: bool


class BkiResultOut(BaseModel):
    """Итог последнего запроса в БКИ по заявке — одной строкой в карточке.
    Сам отчёт — /credit-report (с записью просмотра в audit_log)."""

    status: str  # ok | no_data | source_unavailable | error (bki_reports.status)
    report_type: str | None
    label: str | None
    score: Decimal | None
    requested_at: datetime
    # Сводка кредитной истории (действующие и закрытые кредиты, просрочки,
    # плохие долги, обращения) — из сохранённого ответа бюро, для разворота.
    credit_details: dict[str, Any] | None = None
    # Где балл относительно порогов из правил (score_thresholds): low — ниже
    # порога автоотказа, mid — между порогами, high — от порога одобрения.
    # Только для цвета плитки (решение владельца 06.12.2026); None — балла
    # нет или пороги выключены.
    score_band: Literal["low", "mid", "high"] | None = None


class ApplicationDetail(BaseModel):
    id: UUID
    number: int
    external_id: str
    source: str  # live — из CRM; manual — заведена вручную (решения в CRM не уходят)
    status: str
    client_name: str | None
    goods_name: str
    goods_price: Decimal
    down_payment: Decimal
    term_months: int
    requested_amount: Decimal
    submitted_at: datetime
    decisions: list[DecisionOut]
    checks: list[CheckOut]
    status_history: list[StatusHistoryOut]
    documents: list[DocumentOut]
    manual_overrides: list[ManualOverrideOut]
    has_guarantor: bool
    guarantor_id: UUID | None
    # Категория товара — человекочитаемое название из справочника (код из
    # анкеты заказчика в карточку не выводим, см. правило «без сырых кодов»).
    goods_category: str | None
    # T16, п.3 ваших правок: ФССП пришёл ПОСЛЕ уже принятого решения и сработал
    # бы на hard_stop — список субъектов (applicant/guarantor), по которым это
    # случилось, для заметного предупреждения в карточке (fssp_post_decision_alerts).
    fssp_post_decision_alert_subjects: list[str]
    # Анкета/распознавание/снимки — ПД, только ролям с полным доступом (T23: admin) и operator.
    # profile — неизменяемый снимок на момент подачи (см. Application.profile).
    # external_snapshots — ВСЕ снимки анкеты по стадиям (T04/T10:
    # app/integrations/adapter.py пишет новую строку в external_snapshots при
    # КАЖДОМ изменении содержимого — идемпотентно по content_hash), в порядке
    # получения; подсветку полей, изменённых оператором между запусками стадии
    # Б, строит фронт, сравнивая соседние снимки с stage="B".
    profile: dict[str, Any] | None
    ocr_result: OcrResultOut | None
    external_snapshots: list[ExternalSnapshotOut]
    # T16 (ваша правка после отчёта): operator видит ПД ТОЛЬКО в этой карточке —
    # без ФИО/даты рождения/адреса регистрации заявителя и поручителя нельзя ни
    # выбрать регион ФССП, ни отличить должника из найденного производства от
    # однофамильца. Список заявок, клиенты, сотрудники/аудит/правила/импорт —
    # по-прежнему закрыты (_DETAIL_PII_ROLES используется только здесь).
    guarantor_profile: dict[str, Any] | None
    # T23: None — в действующей версии правил нет раздела client_rating.
    client_rating: ClientRatingOut | None = None
    # T23: проверки паспорта последнего решения стадии А; пусто — стадии А
    # ещё не было или снимок признаков старый.
    passport_checks: list[PassportCheckOut] = []
    # Ручной запрос в БКИ: виды отчёта для кнопок (bki.report_types в
    # действующих правилах) и последний заказ по заявке.
    bki_report_types: list[BkiReportTypeOut] = []
    bki_order: BkiOrderOut | None = None
    # Кнопки запроса в БКИ: waiting — ждём первого заказа; retry — заново,
    # с новым решением; report_only — только посмотреть; None — кнопок нет
    # (app/api/bki.py).
    bki_request_state: str | None = None
    # Согласия на КИ нет или оно просрочено — заказывая отчёт, сотрудник его
    # подтверждает (решение владельца 05.12.2026).
    bki_consent_missing: bool = False
    bki_result: BkiResultOut | None = None
    # Проверки из подробного отчёта бюро (ФССП, банкротство…) — рядом с
    # нашими, с пометкой «от БКИ»; в решение не входят.
    bureau_checks: list[BureauCheckOut] = []


async def _bki_request_info(
    session: AsyncSession, application: Application,
) -> tuple[list[BkiReportTypeOut], BkiOrderOut | None]:
    types: list[BkiReportTypeOut] = []
    in_flight_timeout = None
    ruleset_row = await get_active_ruleset_version(session)
    if ruleset_row is not None:
        try:
            bki_config = load_config(ruleset_row).bki
            report_types, in_flight_timeout = bki_config.report_types, bki_config.in_flight_timeout_minutes
        except ValidationError:
            report_types = {}
        types = [
            BkiReportTypeOut(code=code, label=t.label, allows_approval=t.allows_approval)
            for code, t in report_types.items()
        ]
    row = (
        await session.execute(
            select(BkiRequestOrder, Employee.full_name)
            .join(Employee, Employee.id == BkiRequestOrder.employee_id)
            .where(BkiRequestOrder.application_id == application.id)
            .order_by(BkiRequestOrder.created_at.desc())
            .limit(1)
        )
    ).first()
    order = None
    if row is not None:
        labels = {t.code: t.label for t in types}
        waiting_since = (
            await session.execute(
                select(StatusHistory.created_at)
                .where(StatusHistory.application_id == application.id, StatusHistory.to_status == "awaiting_bki")
                .order_by(StatusHistory.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        ordered_now = waiting_since is not None and row[0].created_at >= waiting_since
        # После заказа заявка сразу уходит awaiting_bki -> stage_b и там ждёт
        # бюро (секунды): это тоже «ждём ответа», пока стадия Б не закончилась.
        waiting_bureau = application.status == "awaiting_bki"
        if application.status == "stage_b" and ordered_now:
            last = (
                await session.execute(
                    select(StatusHistory.from_status, StatusHistory.created_at)
                    .where(StatusHistory.application_id == application.id)
                    .order_by(StatusHistory.created_at.desc())
                    .limit(1)
                )
            ).first()
            waiting_bureau = last is not None and last[0] == "awaiting_bki" and last[1] >= row[0].created_at
        if application.status not in ("stage_b", "awaiting_bki") and in_flight_timeout is not None:
            # Отчёт «только посмотреть» (app/engine/bki_report_only.py): ждём,
            # пока после заказа не появится попытка обращения к бюро.
            from app.engine.bki_report_only import pending_report_only_order

            waiting_bureau = ordered_now = (
                await pending_report_only_order(session, application, in_flight_timeout)
            ) is not None
        order = BkiOrderOut(
            report_type=row[0].report_type, label=labels.get(row[0].report_type, row[0].report_type),
            employee_name=row[1], created_at=row[0].created_at,
            pending=waiting_bureau and ordered_now,
        )
    return types, order


async def _bki_consent_missing(session: AsyncSession, application: Application) -> bool:
    from app.engine.stage_b_pipeline import _consent_bki_valid

    ruleset_row = await get_active_ruleset_version(session)
    if ruleset_row is None:
        return application.consent_bki_at is None
    try:
        max_age = load_config(ruleset_row).bki.consent_max_age_days
    except ValidationError:
        return application.consent_bki_at is None
    return not _consent_bki_valid(application, max_age)


async def _bki_result(
    session: AsyncSession, application: Application, types: list[BkiReportTypeOut],
) -> BkiResultOut | None:
    report = (
        await session.execute(
            select(BkiReport).where(BkiReport.application_id == application.id)
            .order_by(BkiReport.requested_at.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if report is None:
        return None
    labels = {t.code: t.label for t in types}
    raw = (report.report_raw or {}).get("raw")
    return BkiResultOut(
        status=report.status, report_type=report.report_type,
        label=labels.get(report.report_type or "", report.report_type), score=report.score,
        requested_at=report.requested_at,
        credit_details=credit_history_details(raw) if isinstance(raw, dict) else None,
        score_band=await _score_band(session, report.score) if report.status == "ok" else None,
    )


async def _score_band(session: AsyncSession, score: Decimal | None) -> str | None:
    if score is None:
        return None
    ruleset_row = await get_active_ruleset_version(session)
    if ruleset_row is None:
        return None
    try:
        thresholds = load_config(ruleset_row).score_thresholds
    except ValidationError:
        return None
    return score_band(score, thresholds)


def score_band(score: Decimal, thresholds) -> str | None:
    """low — ниже auto_reject_below, high — от auto_approve_above, иначе mid."""
    if not thresholds.enabled:
        return None
    value = float(score)
    if value < thresholds.auto_reject_below:
        return "low"
    return "high" if value >= thresholds.auto_approve_above else "mid"


async def _client_rating(session: AsyncSession, application: Application, *, full_pii: bool) -> ClientRatingOut | None:
    """По ДЕЙСТВУЮЩЕЙ версии правил (рейтинг информационный и появился позже
    большинства решений — по версии решения его часто было бы не посчитать)."""
    ruleset_row = await get_active_ruleset_version(session)
    if ruleset_row is None:
        return None
    try:
        config = load_config(ruleset_row).client_rating
    except ValidationError:
        return None
    if config is None:
        return None

    ocr_row = (
        await session.execute(
            select(OcrResult).where(OcrResult.application_id == application.id)
            .order_by(OcrResult.created_at.desc()).limit(1)
        )
    ).scalars().first()
    fields = unwrap_ocr_fields(ocr_row.fields) if ocr_row is not None else {}
    birth_raw = (fields.get("birth_date") or {}).get("value")
    try:
        birth_date = date.fromisoformat(birth_raw) if birth_raw else None
    except ValueError:
        birth_date = None
    address = (fields.get("registration_address") or {}).get("value")

    snapshot = (
        await session.execute(
            select(ExternalSnapshot)
            .where(ExternalSnapshot.application_id == application.id, ExternalSnapshot.stage == "B")
            .order_by(ExternalSnapshot.received_at.desc()).limit(1)
        )
    ).scalars().first()
    stage_b = (snapshot.payload_raw or {}).get("stage_b") if snapshot is not None else None
    as_of = (snapshot.received_at if snapshot is not None else application.submitted_at).date()

    rating = compute_client_rating(
        config, birth_date=birth_date, as_of=as_of, registration_address=address, stage_b=stage_b,
        financed_amount=application.requested_amount if stage_b else None,
    )
    return ClientRatingOut(
        total=rating.total, min_total=rating.min_total, max_total=rating.max_total,
        items=[
            ClientRatingItemOut(
                criterion=i.criterion, title=i.title, value=i.value if full_pii else None,
                label=i.label, points=i.points, min_points=i.min_points, max_points=i.max_points,
            )
            for i in rating.items
        ],
        guarantor_reasons=[
            GuarantorReasonOut(
                # Причина называет возраст/село — ПД; без доступа — без подробностей.
                reason=r.reason if full_pii else "условие для поручителя",
                satisfied=r.satisfied,
            )
            for r in rating.guarantor_reasons
        ],
        guarantor_present=rating.guarantor_present,
        not_yet_counted=rating.not_yet_counted,
        affects_decision=rating.affects_decision,
        ruleset_version=ruleset_row.version,
    )


@router.get("/{application_id}", response_model=ApplicationDetail)
async def get_application(
    application_id: UUID,
    request: Request,
    employee: Employee = Depends(require_roles(*_VIEW_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> ApplicationDetail:
    application = await session.get(Application, application_id)
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="заявка не найдена")

    full_pii = employee.role in _DETAIL_PII_ROLES
    client_name = None
    if full_pii:
        client_name = await _application_name(session, application)
        if client_name is None and application.client_id is not None:
            client = await session.get(Client, application.client_id)
            if client is not None:
                client_name = f"{client.last_name} {client.first_name} {client.middle_name or ''}".strip()
    elif application.client_id is not None:
        client_name = _MASKED_NAME

    decisions = (
        await session.execute(
            select(Decision).where(Decision.application_id == application_id).order_by(Decision.created_at)
        )
    ).scalars().all()
    checks = (
        await session.execute(
            select(Check).where(Check.application_id == application_id).order_by(Check.started_at)
        )
    ).scalars().all()
    history = (
        await session.execute(
            select(StatusHistory)
            .where(StatusHistory.application_id == application_id)
            .order_by(StatusHistory.created_at)
        )
    ).scalars().all()
    documents = (
        await session.execute(
            select(Document).where(Document.application_id == application_id).order_by(Document.uploaded_at)
        )
    ).scalars().all()
    overrides = (
        await session.execute(
            select(ManualOverride)
            .where(ManualOverride.application_id == application_id)
            .order_by(ManualOverride.created_at)
        )
    ).scalars().all()
    guarantor_row = await current_guarantor(session, application_id)
    guarantor_id = guarantor_row.id if guarantor_row is not None else None
    guarantor_profile = guarantor_row.profile if (full_pii and guarantor_row is not None) else None
    fssp_alert_subjects = sorted(
        (
            await session.execute(
                select(FsspPostDecisionAlert.subject_type)
                .where(FsspPostDecisionAlert.application_id == application_id, active_alert_condition())
                .distinct()
            )
        ).scalars().all()
    )

    goods_category = None
    if application.goods_category_id is not None:
        category_row = await session.get(GoodsCategory, application.goods_category_id)
        if category_row is not None:
            goods_category = category_row.name
    if goods_category is None:
        # Категорию присылают кодом в анкете (CRM — productCategory, ручная
        # заявка — из списка), а ссылка у самой заявки не проставляется —
        # раньше в шапке была «—». Название — из справочника, иначе сам код.
        latest_b = (
            await session.execute(
                select(ExternalSnapshot.payload_raw)
                .where(ExternalSnapshot.application_id == application.id, ExternalSnapshot.stage == "B")
                .order_by(ExternalSnapshot.received_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none() or {}
        code = ((latest_b.get("stage_b") or {}).get("deal") or {}).get("goods_category_code")
        if code:
            category_row = (
                await session.execute(select(GoodsCategory).where(GoodsCategory.code == code))
            ).scalars().first()
            goods_category = category_row.name if category_row is not None else str(code)

    stage_by_decision_id = {d.id: d.stage for d in decisions}

    notes = get_all_reason_notes()
    ocr_result = None
    profile = None
    external_snapshots: list[ExternalSnapshotOut] = []
    if full_pii:
        profile = application.profile
        ocr_row = (
            await session.execute(
                select(OcrResult)
                .where(OcrResult.application_id == application_id)
                .order_by(OcrResult.created_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if ocr_row is not None:
            # fields=ocr_row.fields — ЦЕЛИКОМ, с обёрткой {"fields":...,
            # "flags":...}, намеренно: фронту нужны и сами поля, и флаги
            # (unreadable/cropped/name_mismatch), не только значения. Это не
            # место для unwrap_ocr_fields — та распаковка для кода, которому
            # нужен ПЛОСКИЙ словарь полей (Subject и т.п.), не для ответа API.
            ocr_result = OcrResultOut(
                provider=ocr_row.provider, fields=ocr_row.fields,
                min_confidence=ocr_row.min_confidence, created_at=ocr_row.created_at,
            )
        snapshot_rows = (
            await session.execute(
                select(ExternalSnapshot)
                .where(ExternalSnapshot.application_id == application_id)
                .order_by(ExternalSnapshot.received_at)
            )
        ).scalars().all()
        external_snapshots = [
            ExternalSnapshotOut(id=s.id, stage=s.stage, payload_raw=s.payload_raw, received_at=s.received_at)
            for s in snapshot_rows
        ]

    if full_pii:
        await record_audit(
            session, employee_id=employee.id, action="view_application",
            object_type="application", object_id=application_id, request=request,
        )
        await session.commit()

    # T17, шаг 3: пороги для КАЖДОГО решения — из ЕГО СОБСТВЕННОЙ версии
    # правил (ruleset_version_id), не из текущей активной — иначе карточка
    # старого решения показывала бы порог, который на момент решения мог быть
    # другим. Кэш на запрос — несколько решений часто ссылаются на одну и ту
    # же версию (та же стадия, без правки правил между попытками).
    thresholds_cache: dict[UUID, tuple[float | None, float | None, float | None]] = {}
    hard_stop_fields_cache: dict[UUID, set[str]] = {}
    passport_checks: list[PassportCheckOut] = []
    decisions_out: list[DecisionOut] = []
    for d in decisions:
        thresholds = thresholds_cache.get(d.ruleset_version_id)
        if thresholds is None:
            ruleset_row = await session.get(RulesetVersion, d.ruleset_version_id)
            thresholds = (None, None, None)
            if ruleset_row is not None:
                try:
                    decision_config = load_config(ruleset_row)
                except ValidationError:
                    # Битая историческая строка не должна ронять всю карточку: это
                    # только отображение порогов, решение от него не зависит.
                    decision_config = None
                if decision_config is not None:
                    hard_stop_fields_cache[d.ruleset_version_id] = {r.field for r in decision_config.hard_stops}
                    resolved, _missing = resolve_matrix_overrides(
                        decision_config, {"amount": float(application.requested_amount)}
                    )
                    thresholds = (
                        resolved.get("auto_approve_above"), resolved.get("auto_reject_below"),
                        decision_config.limits.pti_max,
                    )
            thresholds_cache[d.ruleset_version_id] = thresholds
        approve_above, reject_below, pti_max = thresholds
        pti = None
        pti_status = None
        active_contracts = None
        installment_payment = None
        installment_source = None
        if d.feature_snapshot_id is not None:
            snapshot_row = await session.get(FeatureSnapshot, d.feature_snapshot_id)
            if snapshot_row is not None:
                snapshot_features = snapshot_row.features or {}
                if d.stage == "A":
                    # Решения идут по времени — остаётся последнее решение стадии А.
                    passport_checks = _passport_checks(
                        snapshot_features, hard_stop_fields_cache.get(d.ruleset_version_id, set()),
                    )
                bki_features = snapshot_features.get("features") or {}
                pti = bki_features.get("pti")
                active_contracts = bki_features.get("bki_active_contracts_count")
                raw_installment = snapshot_features.get("installment_monthly_payment")
                if raw_installment is not None:
                    installment_payment = Decimal(str(raw_installment)).quantize(Decimal("0.01"))
                    installment_source = snapshot_features.get("installment_payment_source")
                if d.stage == "B":
                    if pti is not None:
                        pti_status = "computed"
                    elif snapshot_features.get("pti_unavailable_reason") in ("no_income", "no_installment"):
                        pti_status = snapshot_features["pti_unavailable_reason"]
                    elif "declared_pti" in snapshot_features and snapshot_features["declared_pti"] is None:
                        # Снимки до T21 — без явной причины: declared_pti=None
                        # тогда означал только отсутствие дохода.
                        pti_status = "no_income"
                    else:
                        pti_status = "no_credit_history"
        reason_text = None
        if d.outcome != "approve" and (d.triggered_rules or d.reason_code):
            # T23: без контекста шаблоны вида «балл {score} между порогом {…}»
            # выходили с пустыми местами («…порогом автоодобрения .»).
            reason_text = build_operator_comment(
                reason_code=d.reason_code, triggered_rules=d.triggered_rules,
                context=_reason_context(
                    score=d.score, auto_approve_above=approve_above, auto_reject_below=reject_below,
                    required_down_pay=d.required_down_pay,
                ),
            )
        decisions_out.append(
            DecisionOut(
                id=d.id, stage=d.stage, outcome=d.outcome, reason_code=d.reason_code, freeze=d.freeze,
                triggered_rules=d.triggered_rules,
                triggered_rules_text=[_render_rule_text(r, notes) for r in d.triggered_rules],
                reason_text=reason_text,
                score=d.score, score_source=d.score_source,
                approved_amount=d.approved_amount, approved_term=d.approved_term,
                required_down_pay=d.required_down_pay,
                ruleset_version_id=d.ruleset_version_id, created_at=d.created_at,
                score_auto_approve_above=approve_above, score_auto_reject_below=reject_below, pti_max=pti_max,
                pti=pti, pti_status=pti_status, bki_active_contracts_count=active_contracts,
                installment_payment=installment_payment, installment_payment_source=installment_source,
            )
        )

    bki_types, bki_order = await _bki_request_info(session, application)
    from app.api.bki import bki_request_state

    request_state = await bki_request_state(session, application)
    bureau_rows = (
        await session.execute(
            select(BkiBureauCheck).where(BkiBureauCheck.application_id == application.id)
            .order_by(BkiBureauCheck.created_at)
        )
    ).scalars().all()
    return ApplicationDetail(
        id=application.id, number=application.number, external_id=application.external_id,
        source=application.source,
        status=application.status, client_name=client_name, goods_name=application.goods_name,
        goods_price=application.goods_price, down_payment=application.down_payment,
        term_months=application.term_months,
        requested_amount=application.requested_amount, submitted_at=application.submitted_at,
        decisions=decisions_out,
        checks=[
            CheckOut(
                id=c.id, subject_type=c.subject_type, subject_id=c.subject_id, source=c.source, status=c.status,
                started_at=c.started_at, finished_at=c.finished_at, duration_ms=c.duration_ms,
                error_text=c.error_text,
                parsed=c.parsed if full_pii else None,
                response_raw=c.response_raw if full_pii else None,
                can_retry=_can_retry(c.source, c.status),
                fssp_details=_fssp_details(c, full_pii),
            )
            for c in checks
        ],
        status_history=[
            StatusHistoryOut(
                from_status=h.from_status, to_status=h.to_status, actor_type=h.actor_type,
                employee_id=h.employee_id, created_at=h.created_at,
            )
            for h in history
        ],
        documents=[
            DocumentOut(id=d.id, kind=d.kind, mime=d.mime, size_bytes=d.size_bytes, uploaded_at=d.uploaded_at)
            for d in documents
        ],
        manual_overrides=[
            ManualOverrideOut(
                id=o.id, decision_stage=stage_by_decision_id.get(o.decision_id),
                from_outcome=o.from_outcome, to_outcome=o.to_outcome, reason_code=o.reason_code,
                comment=o.comment, created_at=o.created_at,
            )
            for o in overrides
        ],
        has_guarantor=guarantor_id is not None,
        guarantor_id=guarantor_id,
        goods_category=goods_category,
        guarantor_profile=guarantor_profile,
        fssp_post_decision_alert_subjects=fssp_alert_subjects,
        profile=profile,
        ocr_result=ocr_result,
        external_snapshots=external_snapshots,
        client_rating=await _client_rating(session, application, full_pii=full_pii),
        passport_checks=passport_checks,
        bki_report_types=bki_types,
        bki_order=bki_order,
        bki_request_state=request_state,
        bki_consent_missing=request_state is not None and await _bki_consent_missing(session, application),
        bki_result=await _bki_result(session, application, bki_types),
        bureau_checks=[
            BureauCheckOut(
                id=b.id, subject_type=b.subject_type, source=b.source, block=b.block, status=b.status,
                report_type=b.report_type, created_at=b.created_at, parsed=b.parsed,
            )
            for b in bureau_rows
        ],
    )


class CreditReportOut(BaseModel):
    status: str
    report_raw: dict[str, Any] | None
    features: dict[str, Any] | None
    score: Decimal | None
    requested_at: datetime


@router.get("/{application_id}/credit-report", response_model=CreditReportOut)
async def get_credit_report(
    application_id: UUID,
    request: Request,
    employee: Employee = Depends(require_roles(*_CREDIT_REPORT_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> CreditReportOut:
    application = await session.get(Application, application_id)
    if application is None or application.client_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="кредитный отчёт недоступен")

    report = (
        await session.execute(
            select(BkiReport)
            .where(BkiReport.client_id == application.client_id, BkiReport.status == "ok")
            .order_by(BkiReport.requested_at.desc())
            .limit(1)
        )
    ).scalars().first()
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="кредитный отчёт недоступен")

    await record_audit(
        session, employee_id=employee.id, action="view_credit_report",
        object_type="application", object_id=application_id, request=request,
    )
    await session.commit()

    return CreditReportOut(
        status=report.status, report_raw=report.report_raw, features=report.features,
        score=report.score, requested_at=report.requested_at,
    )


@router.get("/{application_id}/documents/{document_id}")
async def view_document(
    application_id: UUID,
    document_id: UUID,
    request: Request,
    response: Response,
    employee: Employee = Depends(require_roles(*_PHOTO_ROLES)),
    session: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
) -> Response:
    """Фото — через сессию, не подписанной ссылкой (ваше уточнение): ссылка с
    ключом в адресе остаётся в истории браузера и в логах. Каждый просмотр —
    в audit_log; Cache-Control: no-store — ни браузер, ни промежуточный прокси
    не должны сохранять снимок паспорта на диске."""
    document = await session.get(Document, document_id)
    if document is None or document.application_id != application_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="документ не найден")

    data = await storage.read(document.storage_key)

    await record_audit(
        session, employee_id=employee.id, action="view_document",
        object_type="document", object_id=document_id, request=request,
    )
    await session.commit()

    return Response(content=data, media_type=document.mime, headers={"Cache-Control": "no-store"})


class RetryCheckResult(BaseModel):
    check: CheckOut | None = None
    """Новая строка проверки — когда повтор выполнен сразу (ФНС: НПД, ЕГРИП)."""
    queued: bool = False
    """ИНН ищется в фоне (налоговая отвечает до нескольких минут): результат
    появится новой строкой проверок, карточка подхватит его сама."""


def _subject_payload(subject: Subject) -> dict:
    """Subject → dict для фоновой задачи ФНС (обратно — _subject_from_payload там)."""
    def iso(value):
        return value.isoformat() if value is not None else None

    return {
        "last_name": subject.last_name, "first_name": subject.first_name, "middle_name": subject.middle_name,
        "birth_date": iso(subject.birth_date), "passport_series": subject.passport_series,
        "passport_number": subject.passport_number, "passport_issue_date": iso(subject.passport_issue_date),
    }


@router.post("/{application_id}/checks/{check_id}/retry", response_model=RetryCheckResult)
async def retry_check(
    application_id: UUID,
    check_id: UUID,
    request: Request,
    employee: Employee = Depends(require_roles(*_RETRY_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> RetryCheckResult:
    """Повтор проверки для недоступного источника (ТЗ, «Состояния карточки»:
    «Источник недоступен — плашка с кнопкой повтора»). Только admin (T23, раньше risk_manager);
    только ФНС/Федресурс (_RETRYABLE_SOURCES) и только пока последний результат
    по этому источнику — source_unavailable (иначе незачем повторно дёргать
    рабочий источник или платный БКИ)."""
    application = await session.get(Application, application_id)
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="заявка не найдена")

    check = await session.get(Check, check_id)
    if check is None or check.application_id != application_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="проверка не найдена")
    if check.source not in _RETRYABLE_SOURCES:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="повтор недоступен для этого источника")
    if not _can_retry(check.source, check.status):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="повтор возможен, только когда источник был недоступен или проверка упала с ошибкой",
        )
    # Check — append-only (правило 1 CLAUDE.md): у ИСХОДНОЙ строки status
    # никогда не поменяется, даже после успешного повтора (он пишет НОВУЮ
    # строку). Поэтому "уже повторяли" проверяем не по check.status, а по
    # тому, остаётся ли эта строка САМОЙ СВЕЖЕЙ для источника — иначе один и
    # тот же устаревший check_id можно было бы "повторять" бесконечно.
    latest_id_for_source = (
        await session.execute(
            select(Check.id)
            .where(
                Check.application_id == application_id, Check.subject_type == check.subject_type,
                Check.subject_id == check.subject_id, Check.source == check.source,
            )
            .order_by(Check.started_at.desc())
            .limit(1)
        )
    ).scalar_one()
    if latest_id_for_source != check_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="по этому источнику уже есть более новый результат — повторите по нему",
        )

    if check.subject_type == "applicant":
        ocr_row = (
            await session.execute(
                select(OcrResult)
                .where(OcrResult.application_id == application_id)
                .order_by(OcrResult.created_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if ocr_row is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="нет данных распознавания для повтора")
        subject = _subject_from_ocr(unwrap_ocr_fields(ocr_row.fields), application)
    else:
        guarantor = await session.get(Guarantor, check.subject_id) if check.subject_id else None
        if guarantor is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="поручитель не найден")
        payload = guarantor.profile
        subject = Subject(
            last_name=payload.get("last_name"), first_name=payload.get("first_name"),
            middle_name=payload.get("middle_name"),
            birth_date=date.fromisoformat(payload["birth_date"]) if payload.get("birth_date") else None,
            passport_series=payload.get("passport_series"), passport_number=payload.get("passport_number"),
            phone=payload.get("phone"),
        )

    # Правило 13 CLAUDE.md: внешний вызов — без открытой транзакции. В ней уже
    # обновлена отметка активности сессии сотрудника (app/security/sessions.py)
    # — пока транзакция открыта, строка сессии заблокирована, и любой другой
    # запрос этого сотрудника ждёт её (сайт висел на «Загрузка…», пока ФНС/ФССП
    # отвечали — до нескольких минут). expire_on_commit=False — объекты целы.
    await session.commit()
    settings = get_settings()
    if check.source == "fns_inn":
        # Налоговая отвечает долго (несколько попыток с паузами) — в фоне, той
        # же задачей, что и после подачи заявки (app/tasks/fns_checks.py);
        # нашёлся ИНН — она же сразу проверит самозанятость и ИП.
        from app.tasks.fns_checks import run_fns_checks_task

        await record_audit(
            session, employee_id=employee.id, action="retry_check",
            object_type="check", object_id=check_id, request=request,
            details={"source": check.source, "queued": True},
        )
        await session.commit()
        run_fns_checks_task.delay(
            str(application_id), check.subject_type, str(check.subject_id) if check.subject_id else None,
            _subject_payload(subject),
        )
        return RetryCheckResult(queued=True)
    else:
        # fns_npd/fns_egrip принимают ИНН, не Subject — берём его из самого
        # свежего fns_inn-результата по этому же subject (ваше указание: без
        # ИНН спрашивать нечего, тот же принцип, что в app/tasks/fns_checks.py).
        inn_check = (
            await session.execute(
                select(Check)
                .where(
                    Check.application_id == application_id, Check.subject_type == check.subject_type,
                    Check.subject_id == check.subject_id, Check.source == "fns_inn", Check.status == "ok",
                )
                .order_by(Check.started_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if inn_check is None or not (inn_check.parsed or {}).get("inn"):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="нет найденного ИНН для повтора")
        inn = inn_check.parsed["inn"]

        started_at = datetime.now(timezone.utc)
        if check.source == "fns_npd":
            result = await build_fns_npd_source(settings).check_by_inn(inn, as_of=date.today())
        else:
            result = await build_fns_egrip_source(settings).check_by_inn(inn)
        new_check = await record_check(
            session, application_id=application_id, subject_type=check.subject_type,
            subject_id=check.subject_id, source_name=check.source, result=result,
            started_at=started_at, finished_at=datetime.now(timezone.utc), duration_ms=0,
        )

    await record_audit(
        session, employee_id=employee.id, action="retry_check",
        object_type="check", object_id=check_id, request=request,
        details={"source": check.source, "new_check_id": str(new_check.id)},
    )
    await session.commit()

    return RetryCheckResult(
        check=CheckOut(
            id=new_check.id, subject_type=new_check.subject_type, subject_id=new_check.subject_id,
            source=new_check.source, status=new_check.status, started_at=new_check.started_at,
            finished_at=new_check.finished_at, duration_ms=new_check.duration_ms,
            error_text=new_check.error_text, parsed=new_check.parsed, response_raw=new_check.response_raw,
            can_retry=_can_retry(new_check.source, new_check.status),
        )
    )


# --- удаление заявки ---------------------------------------------------------

_DELETE_ROLES = ("admin",)


@router.delete("/{application_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_application(
    application_id: UUID,
    request: Request,
    confirm_number: int = Query(..., description="номер заявки — подтверждение, что удаляют именно её"),
    employee: Employee = Depends(require_roles(*_DELETE_ROLES)),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Удалить заявку целиком (решение владельца 26.11.2026: кнопка в админке
    — раньше только консольная команда app/cli/delete_application.py, та же
    логика). Осознанное исключение из правила 1 CLAUDE.md: удаляются заявка и
    всё, что на неё ссылается (проверки, решения, история…); клиент и фото в
    хранилище остаются. Только администратор, с подтверждением номером
    заявки. Факт удаления — в журнал аудита (номер и номер в CRM, без
    персданных); запись аудита остаётся."""
    from app.cli.delete_application import delete_applications

    application = await session.get(Application, application_id)
    if application is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="заявка не найдена")
    if confirm_number != application.number:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="номер для подтверждения не совпадает с номером заявки",
        )
    number, external_id = application.number, application.external_id
    session.expunge(application)
    await delete_applications(session, [application_id], dry_run=False)
    await record_audit(
        session, employee_id=employee.id, action="delete_application",
        object_type="application", object_id=application_id, request=request,
        details={"number": number, "external_id": external_id},
    )
    await session.commit()
    logger.warning("application_deleted", application_number=number, external_id=external_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
