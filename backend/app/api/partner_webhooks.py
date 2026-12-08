"""Вход от CRM — по их API (api.yml от CRM, «Исходящие запросы» с их стороны).
Полный контракт — docs/integration_contract.md.

Три входа (базовый адрес, который мы даём CRM: https://<наш хост>/api/v1/crm):
- POST /new-order — новая заявка с сайта: номер заявки (orderId), ФИО,
  телефон, фото паспорта (passportPhotos: первое — разворот, второе —
  прописка; base64 или ссылка). Сразу 200, дальше асинхронно: OCR → стадия А.
- POST /scoring — «Рассмотреть»: категория, цена, первый взнос, срок, доход,
  платежи по кредитам, согласие на БКИ, поручители. 200 → стадия Б.
- POST /status — смена статуса заказа в CRM (отказ, одобрение, на доработку…):
  решение оператора пишем в manual_overrides, наш статус не меняем.

Их тела переводим во внутренний формат анкеты (тот же снимок external_
snapshots stage="B", что читает стадия Б) — конвейер от формата CRM не
зависит. Поля, которых в их API нет, но которые мы примем, если CRM начнёт их
присылать (employment, contacts, applicant, goodsName, monthlyPayment,
markup, totalPrice, partner, salePoint, productType, tariff), — необязательные расширения, см. контракт.

Идемпотентность (правило 11 CLAUDE.md): event_id в их запросах нет — свой
ключ: /new-order — по orderId; /scoring — по orderId + содержимому тела
(тот же запрос повторно — ничего не делаем; анкету поправили — новая стадия Б)."""

import base64
import hashlib
import hmac
import ipaddress
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.engine.state_machine import reopen_on_crm_update
from app.integrations.adapter import content_hash as compute_content_hash
from app.integrations.status_mapping import get_crm_decision
from app.models import (
    Application, Decision, Document, ExternalSnapshot, IntegrationEvent, ManualOverride, PartnerInboundEvent,
    StatusHistory,
)
from app.ocr.service import crm_form_ocr_result, fields_from_crm
from app.storage.base import Storage
from app.system_settings import is_ocr_enabled

logger = structlog.get_logger()

router = APIRouter(prefix="/api/v1/crm", tags=["crm"])


def _ip_allowed(client_ip: str | None, allowlist: list[str]) -> bool:
    """Адрес или подсеть (172.16.0.0/12 — CRM в Docker на том же сервере:
    адрес контейнера меняется, подсеть — нет)."""
    if client_ip is None:
        return False
    try:
        address = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for entry in allowlist:
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


async def verify_partner_webhook(request: Request) -> None:
    """Статичный токен в заголовке (разный для test/prod — значение из env,
    не код) + опциональный allowlist IP (ТЗ T18). Пустой allowlist — проверка
    выключена: в dev/test заголовок приходит из docker-сети/локалхоста,
    allowlist там бессмысленен, заполнять его обязаны в проде (docs/deployment.md)."""
    settings = get_settings()
    auth_header = request.headers.get("authorization", "")
    token = auth_header.removeprefix("Bearer ").strip() if auth_header.lower().startswith("bearer ") else ""
    # T21: сравнение за постоянное время — по времени ответа нельзя подобрать
    # токен посимвольно.
    if not token or not hmac.compare_digest(token.encode(), settings.partner_inbound_token.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or missing token")

    allowlist = [ip.strip() for ip in settings.partner_ip_allowlist.split(",") if ip.strip()]
    if allowlist:
        client_ip = request.client.host if request.client else None
        if not _ip_allowed(client_ip, allowlist):
            logger.warning("partner_webhook_ip_rejected", client_ip=client_ip)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="ip not allowed")


class NewOrderIn(BaseModel):
    """NewOrderNotification из их api.yml."""

    model_config = ConfigDict(extra="ignore")

    orderId: int
    lastName: str
    firstName: str
    fatherName: str | None = None
    # CRM присылает phone: null, когда телефона в заявке нет (логи CRM,
    # 01.12.2026: 422 на каждый /new-order). Без телефона заявку принимаем —
    # клиент просто не привяжется, пока телефон не впишут в анкету.
    phone: str | None = None
    # Первое — разворот, второе — прописка; base64 (можно с префиксом
    # data:image/...;base64,) или https-ссылка. Остальные (если пришлют) не
    # используем — селфи не принимаем (ваше явное указание).
    passportPhotos: list[str] = Field(default_factory=list)


class ScoringGuarantorIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    lastName: str | None = None
    firstName: str | None = None
    fatherName: str | None = None
    phone: str | None = None
    income: Decimal | None = None
    otherCreditPayments: Decimal | None = None
    # Расширение: без даты рождения и паспорта поручителя не проверить
    # (перечни, ФССП, БКИ) — примем, если CRM начнёт присылать.
    birthDate: str | None = None
    passportSeries: str | None = None
    passportNumber: str | None = None
    issuedDate: str | None = None
    registrationAddress: str | None = None


class ScoringSpouseIn(BaseModel):
    """Расширение (08.12.2026): супруг(а) клиента из CRM (customer_spouse) —
    ФИО, телефон, дата рождения; для проверок супруга."""

    model_config = ConfigDict(extra="ignore")

    lastName: str | None = None
    firstName: str | None = None
    fatherName: str | None = None
    phone: str | None = None
    birthDate: str | None = None


class ApplicantPassportIn(BaseModel):
    """Расширение: паспортные данные заявителя — нужны только когда
    распознавание фото выключено в админке (заявка ждёт в awaiting_data)."""

    model_config = ConfigDict(extra="ignore")

    lastName: str | None = None
    firstName: str | None = None
    fatherName: str | None = None
    birthDate: str | None = None
    birthPlace: str | None = None
    gender: str | None = None
    passportSeries: str | None = None
    passportNumber: str | None = None
    issuedDate: str | None = None
    issuedBy: str | None = None
    divisionCode: str | None = None
    registrationAddress: str | None = None
    # Телефон клиента: у заказов, заведённых менеджером в панели CRM,
    # /new-order не бывает — телефон приходит только здесь.
    phone: str | None = None


class ContactIn(BaseModel):
    """Расширение: контактное лицо для рейтинга клиента. relation — parent |
    sibling | relative | spouse | friend | colleague | other."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    phone: str | None = None
    relation: str = "other"


class EmploymentIn(BaseModel):
    """Расширение: занятость (обязательна для стадии Б по правилам —
    stage_b_completeness)."""

    model_config = ConfigDict(extra="ignore")

    type: str | None = None
    employer: str | None = None
    position: str | None = None


class ScoringIn(BaseModel):
    """ScoringRequest из их api.yml + необязательные расширения."""

    model_config = ConfigDict(extra="ignore")

    orderId: int
    productCategory: str | None = None
    price: Decimal | None = None
    firstPayment: Decimal | None = None
    period: int | None = None
    clientIncome: Decimal | None = None
    otherCreditPayments: Decimal | None = None
    bkiConsent: bool = False
    guarantors: list[ScoringGuarantorIn] = Field(default_factory=list)

    goodsName: str | None = None
    tariff: str | None = None
    # T21: ежемесячный платёж по рассрочке из их графика; без него —
    # запасной расчёт по наценке из правил.
    monthlyPayment: Decimal | None = Field(default=None, gt=0)
    # 07.12.2026: условия сделки из заказа CRM (merging, total_price, партнёр,
    # точка продаж, тип продукта) — для карточки «Условия сделки». Пустое или
    # отрицательное — как не присланное: заявку из-за них не отклоняем (422).
    markup: Decimal | None = None
    totalPrice: Decimal | None = None
    partner: str | None = None
    salePoint: str | None = None
    productType: str | None = None
    employment: EmploymentIn | None = None
    contacts: list[ContactIn] = Field(default_factory=list)
    applicant: ApplicantPassportIn | None = None
    spouse: ScoringSpouseIn | None = None


# T21: фото — только JPEG или PNG. Проверяем и заголовок ответа (для url), и
# сами байты (сигнатуру файла) — заголовку отправителя на слово не верим.
_ALLOWED_PHOTO_TYPES = ("image/jpeg", "image/png")
_PHOTO_SIGNATURES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


def _photo_too_large(max_bytes: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        detail=f"фото больше допустимого размера {max_bytes // (1024 * 1024)} МБ",
    )


def _check_image_bytes(data: bytes) -> bytes:
    if not any(data.startswith(signature) for signature in _PHOTO_SIGNATURES):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="фото должно быть в формате JPEG или PNG",
        )
    return data


def _check_photo_url(url: str) -> None:
    """Только https и только хосты из PARTNER_PHOTO_HOSTS (точное имя, без
    поддоменов) — иначе ссылка в заявке становилась бы способом заставить наш
    сервер сходить по любому адресу (в том числе во внутреннюю сеть)."""
    settings = get_settings()
    parts = urlsplit(url)
    allowed_schemes = ("https", "http") if settings.partner_photo_allow_http else ("https",)
    if parts.scheme not in allowed_schemes:
        raise HTTPException(status_code=422, detail="ссылка на фото должна быть https")
    allowed_hosts = {h.strip().lower() for h in settings.partner_photo_hosts.split(",") if h.strip()}
    host = (parts.hostname or "").lower()
    if not allowed_hosts or host not in allowed_hosts:
        raise HTTPException(
            status_code=422,
            detail="хост ссылки на фото не разрешён — фото принимаем только с согласованных хостов "
            "(см. docs/integration_contract.md), либо передайте base64",
        )


def _decode_base64_photo(value: str, max_bytes: int) -> bytes:
    if value.startswith("data:"):
        value = value.split(",", 1)[1] if "," in value else ""
    # Оценка до декодирования: 4 символа base64 = 3 байта.
    if len(value) * 3 // 4 > max_bytes + 3:
        raise _photo_too_large(max_bytes)
    try:
        data = base64.b64decode(value, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"не удалось разобрать base64 фото: {exc}") from exc
    if len(data) > max_bytes:
        raise _photo_too_large(max_bytes)
    return _check_image_bytes(data)


async def _fetch_photo(ref: str) -> bytes:
    """Строка из passportPhotos: ссылка (http/https) или base64."""
    settings = get_settings()
    max_bytes = settings.partner_photo_max_bytes
    if not ref.lower().startswith(("http://", "https://")):
        return _decode_base64_photo(ref.strip(), max_bytes)

    _check_photo_url(ref)
    chunks: list[bytes] = []
    received = 0
    try:
        # Редиректы не следуем (по умолчанию httpx) — иначе разрешённый хост
        # мог бы перенаправить на неразрешённый.
        async with httpx.AsyncClient(timeout=settings.partner_photo_timeout_seconds) as client:
            async with client.stream("GET", ref) as response:
                # Правило 14 CLAUDE.md: ответ любого HTTP-вызова проверяется явно.
                if response.status_code != 200:
                    raise HTTPException(status_code=422, detail=f"фото по url вернуло HTTP {response.status_code}")
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type not in _ALLOWED_PHOTO_TYPES:
                    raise HTTPException(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        detail="фото по ссылке должно отдаваться как image/jpeg или image/png",
                    )
                declared_length = response.headers.get("content-length")
                if declared_length is not None and declared_length.isdigit() and int(declared_length) > max_bytes:
                    raise _photo_too_large(max_bytes)
                async for chunk in response.aiter_bytes():
                    received += len(chunk)
                    if received > max_bytes:  # Content-Length мог соврать или не прийти
                        raise _photo_too_large(max_bytes)
                    chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=422, detail=f"фото по url недоступно: {exc.__class__.__name__}") from exc
    return _check_image_bytes(b"".join(chunks))


async def _already_received(session: AsyncSession, event_id: str) -> bool:
    found = (
        await session.execute(select(PartnerInboundEvent.id).where(PartnerInboundEvent.event_id == event_id))
    ).scalar_one_or_none()
    return found is not None


@router.post("/new-order", dependencies=[Depends(verify_partner_webhook)])
async def receive_new_order(
    payload: NewOrderIn, request: Request, session: AsyncSession = Depends(get_session),
) -> dict:
    external_id = str(payload.orderId)
    event_id = f"new-order:{external_id}"
    if await _already_received(session, event_id):
        return {"status": "accepted"}

    existing_application_id = (
        await session.execute(select(Application.id).where(Application.external_id == external_id))
    ).scalar_one_or_none()

    # Распознавание выключено в админке -> заявка ждёт паспортные данные от
    # CRM в /scoring, стадия А сейчас не запускается.
    ocr_enabled = await is_ocr_enabled(session)
    photos: dict[str, bytes] = {}
    if existing_application_id is None:
        if ocr_enabled:
            # Распознаём фото — без двух фото заявку не из чего проверять.
            if len(payload.passportPhotos) < 2:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="нужны два фото паспорта: passportPhotos[0] — разворот с фото, [1] — прописка",
                )
            # Фото — ДО записи в базу: сеть может подвести, не хотим частично
            # созданную заявку без документов на руках.
            photos["passport_main"] = await _fetch_photo(payload.passportPhotos[0])
            photos["passport_reg"] = await _fetch_photo(payload.passportPhotos[1])
        else:
            # Распознавание выключено — фото не нужны (паспорт придёт в
            # /scoring): заявку принимаем и без них (решение владельца
            # 25.11.2026, CRM получала 422 и заявка не создавалась). Пришли —
            # сохраним как документы; битые фото заявку не валят.
            for kind, value in zip(("passport_main", "passport_reg"), payload.passportPhotos[:2]):
                try:
                    photos[kind] = await _fetch_photo(value)
                except HTTPException as exc:
                    logger.warning(
                        "partner_photo_skipped", external_id=external_id, kind=kind, reason=str(exc.detail)[:120],
                    )

    now = datetime.now(timezone.utc)
    initial_status = "received" if ocr_enabled else "awaiting_data"
    form = {
        "last_name": payload.lastName, "first_name": payload.firstName,
        "middle_name": payload.fatherName, "phone": payload.phone,
    }
    if existing_application_id is None:
        application = Application(
            external_id=external_id,
            status=initial_status,
            # Параметры сделки на этом шаге неизвестны — придут в /scoring.
            goods_name="—",
            goods_price=Decimal("0"),
            down_payment=Decimal("0"),
            term_months=0,
            tariff="unknown",
            requested_amount=Decimal("0"),
            profile=form,
            consent_pd_at=now,
            submitted_at=now,
            partner_last_known_status="new",
        )
        session.add(application)
        await session.flush()
        application_id = application.id
        session.add(
            StatusHistory(
                application_id=application_id, from_status=None, to_status=initial_status, actor_type="system",
            )
        )

        storage: Storage = request.app.state.storage
        for kind, data in photos.items():
            sha = hashlib.sha256(data).hexdigest()
            storage_key = await storage.save(f"{application_id}/{kind}/{sha}.bin", data)
            session.add(
                Document(
                    application_id=application_id, kind=kind, storage_key=storage_key,
                    sha256=sha, mime="image/png", size_bytes=len(data),
                )
            )

        # Правило 3 CLAUDE.md: сырой снимок анкеты сохраняется до разбора
        # (без фото — они уже лежат документами).
        form_payload = {"form": form}
        session.add(
            ExternalSnapshot(
                application_id=application_id, stage="A",
                payload_raw=form_payload, content_hash=compute_content_hash(form_payload),
            )
        )
        created = True
    else:
        application_id = existing_application_id
        created = False

    session.add(
        PartnerInboundEvent(
            event_id=event_id, endpoint="new-order", external_id=external_id, application_id=application_id,
        )
    )
    await session.commit()

    if created and initial_status == "received":
        from app.tasks.stage_a import process_single_application_task

        process_single_application_task.delay(str(application_id))

    return {"status": "accepted"}


def _applicant_values(applicant: ApplicantPassportIn | None, profile: dict[str, Any]) -> dict[str, Any]:
    """Расширение applicant (их стиль имён) → наш формат паспортных полей."""
    a = applicant or ApplicantPassportIn()
    return {
        "last_name": a.lastName or profile.get("last_name"),
        "first_name": a.firstName or profile.get("first_name"),
        "middle_name": a.fatherName or profile.get("middle_name"),
        "birth_date": a.birthDate,
        "birth_place": a.birthPlace,
        "gender": a.gender,
        "passport_series": a.passportSeries,
        "passport_number": a.passportNumber,
        "issue_date": a.issuedDate,
        "issued_by": a.issuedBy,
        "department_code": a.divisionCode,
        "registration_address": a.registrationAddress,
    }


def _guarantor_payload(g: ScoringGuarantorIn) -> dict[str, Any]:
    payload = {
        "last_name": g.lastName,
        "first_name": g.firstName,
        "middle_name": g.fatherName,
        "phone": g.phone,
        "birth_date": g.birthDate,
        "passport_series": g.passportSeries,
        "passport_number": g.passportNumber,
        "issue_date": g.issuedDate,
        "registration_address": g.registrationAddress,
        "income": str(g.income) if g.income is not None else None,
        "other_credit_payments": str(g.otherCreditPayments) if g.otherCreditPayments is not None else None,
    }
    return {k: v for k, v in payload.items() if v is not None}


def _spouse_payload(sp: ScoringSpouseIn) -> dict[str, Any] | None:
    payload = {
        "last_name": sp.lastName, "first_name": sp.firstName, "middle_name": sp.fatherName,
        "phone": sp.phone, "birth_date": sp.birthDate,
    }
    payload = {k: v.strip() for k, v in payload.items() if v is not None and v.strip()}
    return payload or None


def _application_from_scoring(external_id: str, payload: "ScoringIn") -> Application:
    """Заявка из /scoring, когда /new-order не приходил: ФИО — из applicant,
    телефона в /scoring нет. Паспортные данные проверяются ниже, как у
    заявки в awaiting_data."""
    applicant = payload.applicant or ApplicantPassportIn()
    now = datetime.now(timezone.utc)
    return Application(
        external_id=external_id,
        status="awaiting_data",
        goods_name="—",
        goods_price=Decimal("0"),
        down_payment=Decimal("0"),
        term_months=0,
        tariff="unknown",
        requested_amount=Decimal("0"),
        profile={
            "last_name": applicant.lastName, "first_name": applicant.firstName,
            "middle_name": applicant.fatherName, "phone": applicant.phone,
        },
        consent_pd_at=now,
        submitted_at=now,
        partner_last_known_status="new",
    )


@router.post("/scoring", dependencies=[Depends(verify_partner_webhook)])
async def receive_scoring(payload: ScoringIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    external_id = str(payload.orderId)
    raw_body = await request.json()
    body_hash = hashlib.sha256(
        json.dumps(raw_body, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    event_id = f"scoring:{external_id}:{body_hash}"
    if await _already_received(session, event_id):
        return {"status": "accepted"}

    application = (
        await session.execute(select(Application).where(Application.external_id == external_id))
    ).scalar_one_or_none()
    if application is None:
        # «Рассмотреть» по заявке, которой у нас нет (/new-order не дошёл —
        # например, CRM слала его на старый адрес): создаём заявку прямо из
        # /scoring (решение владельца 20.11.2026). Фото нет — паспорт берём из
        # блока applicant, заявка ждёт паспортные данные (awaiting_data) и
        # ниже идёт обычным путём (без паспорта — ждёт его в админке).
        application = _application_from_scoring(external_id, payload)
        session.add(application)
        await session.flush()
        session.add(
            StatusHistory(
                application_id=application.id, from_status=None, to_status="awaiting_data", actor_type="system",
            )
        )
        form_payload = {"form": application.profile, "created_from": "scoring"}
        session.add(
            ExternalSnapshot(
                application_id=application.id, stage="A",
                payload_raw=form_payload, content_hash=compute_content_hash(form_payload),
            )
        )

    # Заявка ждёт паспортные данные (распознавание выключено). Пришли в
    # applicant — сразу проверка. Не пришли (CRM блок applicant не шлёт —
    # логи CRM, 01.12.2026: 422 на каждый /scoring) — условия сделки всё равно
    # сохраняем, заявка остаётся в awaiting_data, паспорт вписывает наш
    # сотрудник в админке («Изменить анкету»), и проверка идёт оттуда.
    crm_passport = None
    waiting_for_passport = False
    if application.status == "awaiting_data":
        if payload.applicant and payload.applicant.phone and not (application.profile or {}).get("phone"):
            application.profile = {**(application.profile or {}), "phone": payload.applicant.phone}
        values = _applicant_values(payload.applicant, application.profile or {})
        fields, missing = fields_from_crm(values)
        if missing:
            waiting_for_passport = True
            logger.info(
                "partner_scoring_without_passport", external_id=external_id,
                application_id=str(application.id), missing=missing,
            )
        else:
            crm_passport = (values, fields)

    application.goods_name = payload.goodsName or payload.productCategory or application.goods_name
    if payload.price is not None:
        application.goods_price = payload.price
    if payload.firstPayment is not None:
        application.down_payment = payload.firstPayment
    if payload.period is not None:
        application.term_months = payload.period
    if payload.tariff is not None:
        application.tariff = payload.tariff
    application.requested_amount = application.goods_price - application.down_payment
    if payload.bkiConsent:
        application.consent_bki_at = datetime.now(timezone.utc)

    # Внутренний формат анкеты стадии Б (тот же, что читает конвейер).
    # Поручитель у нас один — первый из guarantors; все — в сыром теле.
    employment = payload.employment.model_dump(exclude_none=True) if payload.employment else {}
    markup = payload.markup if payload.markup is not None and payload.markup >= 0 else None
    total_cost = payload.totalPrice if payload.totalPrice is not None and payload.totalPrice > 0 else None
    if total_cost is None and markup is not None and payload.price is not None:
        total_cost = payload.price + markup
    if markup is None and total_cost is not None and payload.price is not None and total_cost >= payload.price:
        markup = total_cost - payload.price
    monthly = payload.monthlyPayment
    if monthly is None and total_cost is not None and payload.period:
        # Как у ручной заявки: (стоимость − взнос) / срок — точнее запасного
        # расчёта по наценке из правил.
        monthly = ((total_cost - (payload.firstPayment or Decimal("0"))) / payload.period).quantize(Decimal("0.01"))
        if monthly <= 0:
            monthly = None

    def text(value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    stage_b_payload = {
        "deal": {
            "goods_category_code": payload.productCategory,
            "goods_price": str(payload.price) if payload.price is not None else None,
            "down_payment": str(payload.firstPayment) if payload.firstPayment is not None else None,
            "term_months": payload.period,
            "tariff": payload.tariff,
            "monthly_payment": str(monthly) if monthly is not None else None,
            "markup": str(markup) if markup is not None else None,
            "total_cost": str(total_cost) if total_cost is not None else None,
            "product_type": text(payload.productType),
            "partner": text(payload.partner),
            "sales_point": text(payload.salePoint),
        },
        "employment": employment,
        "income": {"declared_monthly": str(payload.clientIncome)} if payload.clientIncome is not None else {},
        "obligations": (
            {"monthly_payment_total": str(payload.otherCreditPayments)}
            if payload.otherCreditPayments is not None else {}
        ),
        "guarantor": _guarantor_payload(payload.guarantors[0]) if payload.guarantors else None,
        "contacts": [c.model_dump(exclude_none=True) for c in payload.contacts],
        "spouse": _spouse_payload(payload.spouse) if payload.spouse else None,
    }
    # Правило 3 CLAUDE.md: сырое тело — рядом с разобранным.
    payload_raw = {"stage_b": stage_b_payload, "crm_raw": raw_body}
    session.add(
        ExternalSnapshot(
            application_id=application.id, stage="B", payload_raw=payload_raw,
            content_hash=compute_content_hash(payload_raw),
        )
    )
    if crm_passport is not None:
        values, fields = crm_passport
        session.add(crm_form_ocr_result(application.id, raw={"applicant": values}, fields=fields))
    # Изменённая анкета по уже решённой заявке (CRM шлёт её заново после
    # правок в lk dialog) — решение пересчитываем (решение владельца 08.12.2026).
    reopened = reopen_on_crm_update(session, application)
    if reopened:
        logger.info("partner_scoring_reopened", external_id=external_id, application_id=str(application.id))
    session.add(
        PartnerInboundEvent(event_id=event_id, endpoint="scoring", external_id=external_id, application_id=application.id)
    )
    await session.commit()
    application_id = application.id

    if crm_passport is not None:
        # Стадия А по данным CRM, затем сразу стадия Б (app/tasks/stage_a.py).
        from app.tasks.stage_a import process_crm_data_task

        process_crm_data_task.delay(str(application_id))
    elif not waiting_for_passport:
        # (Ждёт паспорт — проверку запустит сохранение анкеты в админке.)
        from app.tasks.stage_b import process_single_application_task

        process_single_application_task.delay(str(application_id))

    return {"status": "accepted"}


class OrderStatusIn(BaseModel):
    """Смена статуса заказа в CRM (правка CRM 03.12.2026, ИЗМЕНЕНИЯ.md):
    status — их type_name (denied, allow, returned…), statusLabel — подпись
    статуса в CRM, changedAt — когда сменили (ISO, UTC)."""

    model_config = ConfigDict(extra="ignore")

    orderId: int
    status: str
    statusLabel: str | None = None
    changedAt: str | None = None


_OVERRIDE_REASON = {"approve": "PARTNER_OPERATOR_OVERRIDE_APPROVE", "reject": "PARTNER_OPERATOR_OVERRIDE_REJECT"}


@router.post("/status", dependencies=[Depends(verify_partner_webhook)])
async def receive_status(payload: OrderStatusIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Оператор CRM сменил статус заказа. Решение (отказ / одобрение — по
    crm_decisions конфига) — новой строкой в manual_overrides: карточка и
    список показывают его рядом с нашим решением. Наш статус заявки не
    меняется (решение владельца 03.12.2026). Заказ, которого у нас нет, и
    статусы-не-решения — только в журнал, ответ всё равно 200."""
    external_id = str(payload.orderId)
    raw_body = await request.json()
    body_hash = hashlib.sha256(
        json.dumps(raw_body, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    event_id = f"status:{external_id}:{body_hash}"
    if await _already_received(session, event_id):
        return {"status": "accepted"}

    application = (
        await session.execute(select(Application).where(Application.external_id == external_id))
    ).scalar_one_or_none()
    application_id = application.id if application is not None else None
    outcome = get_crm_decision(payload.status)

    # Правило 3 CLAUDE.md: сырое тело — до разбора.
    session.add(
        IntegrationEvent(
            application_id=application_id, direction="inbound", operation="crm_status", status="ok", request=raw_body,
        )
    )
    recorded = False
    if application is not None and outcome is not None:
        latest_decision = (
            await session.execute(
                select(Decision)
                .where(Decision.application_id == application.id)
                .order_by(Decision.created_at.desc())
                .limit(1)
            )
        ).scalars().first()
        latest_override = (
            await session.execute(
                select(ManualOverride)
                .where(ManualOverride.application_id == application.id)
                .order_by(ManualOverride.created_at.desc())
                .limit(1)
            )
        ).scalars().first()
        # Одобрение в CRM проходит несколько статусов подряд (одобрено -> к
        # сделке -> к договору) — это одно решение, вторую строку не пишем.
        same_as_last = (
            latest_override is not None
            and latest_override.to_outcome == outcome
            and (latest_decision is None or latest_override.created_at >= latest_decision.created_at)
        )
        if not same_as_last:
            session.add(
                ManualOverride(
                    application_id=application.id,
                    decision_id=latest_decision.id if latest_decision is not None else None,
                    employee_id=None,
                    from_outcome=latest_decision.outcome if latest_decision is not None else application.status,
                    to_outcome=outcome,
                    reason_code=_OVERRIDE_REASON[outcome],
                    comment=payload.statusLabel,
                )
            )
            recorded = True
    session.add(
        PartnerInboundEvent(event_id=event_id, endpoint="status", external_id=external_id, application_id=application_id)
    )
    await session.commit()
    logger.info(
        "partner_crm_status", external_id=external_id,
        application_id=str(application_id) if application_id else None,
        crm_status=payload.status, outcome=outcome, recorded=recorded,
    )
    return {"status": "accepted"}
