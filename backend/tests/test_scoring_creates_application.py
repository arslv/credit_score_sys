"""«Рассмотреть» по заявке, которой у нас нет (решение владельца 20.11.2026):
/new-order не дошёл (CRM слала его на старый адрес) — /scoring сам создаёт
заявку из своих данных и паспорта applicant, дальше обычный путь."""

from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.models import Application, ExternalSnapshot, OcrResult, PartnerInboundEvent, StatusHistory
from tests._crm import SCORING_PATH, crm_headers, new_order_id, scoring_body_from_internal
from tests.test_engine_pipeline import active_ruleset  # noqa: F401
from tests.test_engine_stage_b import _DEFAULT_STAGE_B_PAYLOAD
from tests.test_ocr_toggle import _applicant


async def _post(body: dict):
    from app.main import app as fastapi_app

    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="https://test") as client:
        return await client.post(SCORING_PATH, json=body, headers=crm_headers())


async def test_scoring_for_unknown_order_creates_application(session_factory, active_ruleset):
    external_id = new_order_id()
    applicant = {**_applicant(), "last_name": "Безновый", "first_name": "Тест", "middle_name": "Тестович"}
    body = scoring_body_from_internal(external_id, _DEFAULT_STAGE_B_PAYLOAD, applicant=applicant)

    with patch("app.tasks.stage_a.process_crm_data_task.delay") as delay:
        response = await _post(body)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "accepted"}

    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.external_id == external_id))
        ).scalar_one()
        # Дальше — как заявка, ждавшая паспорт: сделка из /scoring, паспорт — в OCR-результате.
        assert application.status == "awaiting_data"
        assert application.profile["last_name"] == "Безновый"
        assert application.goods_price > 0 and application.term_months > 0
        history = (
            await session.execute(select(StatusHistory.to_status).where(StatusHistory.application_id == application.id))
        ).scalars().all()
        assert history == ["awaiting_data"]
        stages = (
            await session.execute(select(ExternalSnapshot.stage).where(ExternalSnapshot.application_id == application.id))
        ).scalars().all()
        assert sorted(stages) == ["A", "B"]
        assert (
            await session.execute(select(func.count()).select_from(OcrResult).where(OcrResult.application_id == application.id))
        ).scalar_one() == 1
        assert (
            await session.execute(
                select(func.count()).select_from(PartnerInboundEvent)
                .where(PartnerInboundEvent.external_id == external_id)
            )
        ).scalar_one() == 1
    delay.assert_called_once_with(str(application.id))


async def test_scoring_for_unknown_order_without_passport_waits_for_it(session_factory, active_ruleset):
    """CRM блок applicant не шлёт (логи CRM 01.12.2026: на это был 422 и
    заявка терялась) — заявку создаём, сделку сохраняем, проверку не
    запускаем: паспорт впишет сотрудник в админке."""
    external_id = new_order_id()
    body = scoring_body_from_internal(external_id, _DEFAULT_STAGE_B_PAYLOAD, applicant=None)

    with patch("app.tasks.stage_a.process_crm_data_task.delay") as delay_a,             patch("app.tasks.stage_b.process_single_application_task.delay") as delay_b:
        response = await _post(body)
    assert response.status_code == 200, response.text
    delay_a.assert_not_called()
    delay_b.assert_not_called()

    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.external_id == external_id))
        ).scalar_one()
        assert application.status == "awaiting_data"
        assert application.goods_price > 0 and application.term_months > 0
        stages = (
            await session.execute(select(ExternalSnapshot.stage).where(ExternalSnapshot.application_id == application.id))
        ).scalars().all()
        assert sorted(stages) == ["A", "B"]
        assert (
            await session.execute(select(func.count()).select_from(OcrResult).where(OcrResult.application_id == application.id))
        ).scalar_one() == 0

    # Повтор того же тела — не дубль.
    response = await _post(body)
    assert response.status_code == 200, response.text
    async with session_factory() as session:
        assert (
            await session.execute(
                select(func.count()).select_from(Application).where(Application.external_id == external_id)
            )
        ).scalar_one() == 1


async def test_new_order_with_null_phone_accepted(session_factory, active_ruleset):
    """CRM присылает phone: null (логи CRM 01.12.2026: на это был 422)."""
    from app.main import app as fastapi_app
    from tests._crm import NEW_ORDER_PATH, new_order_body
    from tests.test_ocr_toggle import _disable_ocr

    await _disable_ocr(session_factory)
    external_id = new_order_id()
    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="https://test") as client:
        response = await client.post(
            NEW_ORDER_PATH, json=new_order_body(external_id, phone=None, photos=[]), headers=crm_headers(),
        )
    assert response.status_code == 200, response.text
    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.external_id == external_id))
        ).scalar_one()
        assert application.status == "awaiting_data"
        assert application.profile["phone"] is None


async def test_new_order_without_photos_accepted_when_ocr_disabled(session_factory, active_ruleset):
    """Распознавание выключено — фото не нужны: /new-order без фото создаёт
    заявку (25.11.2026: CRM получала 422, заявка не создавалась)."""
    from app.main import app as fastapi_app
    from tests._crm import NEW_ORDER_PATH, new_order_body
    from tests.test_ocr_toggle import _disable_ocr

    await _disable_ocr(session_factory)
    external_id = new_order_id()
    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="https://test") as client:
        response = await client.post(
            NEW_ORDER_PATH, json=new_order_body(external_id, photos=[]), headers=crm_headers(),
        )
    assert response.status_code == 200, response.text
    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.external_id == external_id))
        ).scalar_one()
        assert application.status == "awaiting_data"


async def test_panel_order_scoring_in_patched_crm_shape(session_factory, active_ruleset):
    """Тело /scoring исправленной CRM (03.12.2026): заказ из панели менеджера
    (/new-order не было), паспорт и телефон — в applicant, как в анкете CRM
    (дата выдачи дд.мм.гггг, серия и номер раздельно), пустые поля — null."""
    from tests.conftest import unique_valid_passport_series
    from tests.test_ocr_toggle import _disable_ocr

    await _disable_ocr(session_factory)
    external_id = new_order_id()
    body = {
        "orderId": int(external_id),
        "productCategory": None,
        "price": 60000,
        "firstPayment": 6000,
        "period": 12,
        "clientIncome": 90000,
        "otherCreditPayments": 0,
        "bkiConsent": True,
        "guarantors": [],
        "applicant": {
            "lastName": "Панельный", "firstName": "Тест", "fatherName": "Тестович",
            "phone": "+70000000001", "birthDate": "1990-05-04", "birthPlace": None,
            "passportSeries": unique_valid_passport_series(), "passportNumber": "123456",
            "issuedDate": "31.07.2015", "issuedBy": "МВД", "divisionCode": None,
            "registrationAddress": "г. Махачкала, ул. Тестовая, д. 1",
        },
    }

    with patch("app.tasks.stage_a.process_crm_data_task.delay") as delay:
        response = await _post(body)
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.external_id == external_id))
        ).scalar_one()
        assert application.profile["phone"] == "+70000000001"
        assert application.goods_price > 0 and application.term_months == 12
        ocr = (
            await session.execute(select(OcrResult).where(OcrResult.application_id == application.id))
        ).scalar_one()
        fields = ocr.fields["fields"]
        assert fields["issue_date"]["value"] == "2015-07-31"
        assert fields["passport_number"]["value"] == "123456"
    delay.assert_called_once_with(str(application.id))


async def test_scoring_fills_missing_phone_of_waiting_application(session_factory, active_ruleset):
    """Заявка ждёт паспорт и без телефона (/new-order пришёл с phone: null) —
    телефон из applicant дописывается в анкету."""
    from app.main import app as fastapi_app
    from tests._crm import NEW_ORDER_PATH, new_order_body
    from tests.test_ocr_toggle import _disable_ocr

    await _disable_ocr(session_factory)
    external_id = new_order_id()
    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="https://test") as client:
        response = await client.post(
            NEW_ORDER_PATH, json=new_order_body(external_id, phone=None, photos=[]), headers=crm_headers(),
        )
    assert response.status_code == 200, response.text

    body = scoring_body_from_internal(external_id, _DEFAULT_STAGE_B_PAYLOAD, applicant=None)
    body["applicant"] = {"phone": "+70000000002"}
    with patch("app.tasks.stage_a.process_crm_data_task.delay"):
        response = await _post(body)
    assert response.status_code == 200, response.text
    async with session_factory() as session:
        application = (
            await session.execute(select(Application).where(Application.external_id == external_id))
        ).scalar_one()
        assert application.profile["phone"] == "+70000000002"
        assert application.status == "awaiting_data"
