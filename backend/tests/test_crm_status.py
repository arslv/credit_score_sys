"""Смена статуса заказа в CRM -> POST /api/v1/crm/status (решение владельца
03.12.2026): решение оператора CRM пишется в manual_overrides, наш статус не
меняется; серая зона, по которой CRM решила, больше не ждёт решения.
И «Новые»: заявка с только что пришедшим итогом ещё полчаса видна там."""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.engine.versions import get_active_ruleset_version
from app.integrations.status_mapping import get_crm_decision
from app.models import Application, Decision, IntegrationEvent, ManualOverride, PartnerInboundEvent, StatusHistory
from tests._admin_helpers import create_employee, login
from tests._crm import crm_headers, new_order_id
from tests.test_engine_pipeline import active_ruleset  # noqa: F401

STATUS_PATH = "/api/v1/crm/status"


async def _post(body: dict, headers: dict | None = None):
    from app.main import app as fastapi_app

    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="https://test") as client:
        return await client.post(STATUS_PATH, json=body, headers=crm_headers() if headers is None else headers)


def _status_body(external_id: str, status: str, label: str, changed_at: str = "2026-12-03T17:30:00Z") -> dict:
    return {"orderId": int(external_id), "status": status, "statusLabel": label, "changedAt": changed_at}


async def _application(
    session_factory, *, status: str, outcome: str | None, status_age: timedelta = timedelta(minutes=1),
) -> tuple[str, uuid.UUID]:
    """Заявка из CRM в статусе status, вошла в него status_age назад; outcome —
    исход последнего решения нашего сервиса (None — решений нет)."""
    external_id = new_order_id()
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        application = Application(
            external_id=external_id, status=status,
            goods_name="Холодильник", goods_price=Decimal("60000.00"), down_payment=Decimal("6000.00"),
            term_months=12, tariff="standard", requested_amount=Decimal("54000.00"),
            profile={}, consent_pd_at=now - timedelta(hours=1), submitted_at=now - timedelta(hours=1),
        )
        session.add(application)
        await session.flush()
        session.add(
            StatusHistory(
                application_id=application.id, from_status=None, to_status=status, actor_type="system",
                created_at=now - status_age,
            )
        )
        if outcome is not None:
            ruleset = await get_active_ruleset_version(session)
            session.add(
                Decision(
                    application_id=application.id, stage="B", outcome=outcome, reason_code=None, freeze=False,
                    triggered_rules=[], ruleset_version_id=ruleset.id, created_at=now - status_age,
                )
            )
        await session.commit()
        return external_id, application.id


async def _overrides(session_factory, application_id) -> list[ManualOverride]:
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(ManualOverride)
                    .where(ManualOverride.application_id == application_id)
                    .order_by(ManualOverride.created_at)
                )
            ).scalars()
        )


async def _admin(admin_client, session_factory):
    email = f"crm_status_{uuid.uuid4().hex[:8]}@example.com"
    await create_employee(session_factory, email=email, role="admin")
    await login(admin_client, email)


async def _list(admin_client, view: str, external_id: str) -> list[dict]:
    response = await admin_client.get("/api/applications", params={"view": view, "q": external_id})
    response.raise_for_status()
    return response.json()["items"]


def test_crm_decisions_config_maps_reject_and_approve_only():
    assert get_crm_decision("denied") == "reject"
    assert get_crm_decision("allow") == "approve"
    assert get_crm_decision("to_offer") == "approve"
    # На доработку / проверка — не решение.
    assert get_crm_decision("returned") is None
    assert get_crm_decision("on_review") is None


async def test_status_requires_token(session_factory):
    response = await _post(_status_body(new_order_id(), "denied", "Отказ"), headers={})
    assert response.status_code == 401


async def test_status_for_unknown_order_is_logged_and_ignored(session_factory):
    external_id = new_order_id()
    body = _status_body(external_id, "denied", "Отказ")
    response = await _post(body)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "accepted"}
    async with session_factory() as session:
        events = (
            await session.execute(
                select(IntegrationEvent).where(
                    IntegrationEvent.operation == "crm_status",
                    IntegrationEvent.request["orderId"].astext == external_id,
                )
            )
        ).scalars().all()
        assert len(events) == 1 and events[0].application_id is None
        assert events[0].request == body  # сырое тело — до разбора (правило 3)
        assert (
            await session.execute(
                select(func.count()).select_from(PartnerInboundEvent)
                .where(PartnerInboundEvent.external_id == external_id, PartnerInboundEvent.endpoint == "status")
            )
        ).scalar_one() == 1


async def test_crm_reject_on_gray_zone_is_recorded_and_gray_zone_closed(
    admin_client, session_factory, active_ruleset
):
    external_id, application_id = await _application(session_factory, status="gray_zone", outcome="manual_review")
    await _admin(admin_client, session_factory)
    assert [i["id"] for i in await _list(admin_client, "gray", external_id)] == [str(application_id)]

    body = _status_body(external_id, "denied", "Отказ")
    response = await _post(body)
    assert response.status_code == 200, response.text
    # Повтор того же запроса — ничего нового (правило 11).
    assert (await _post(body)).status_code == 200

    overrides = await _overrides(session_factory, application_id)
    assert len(overrides) == 1
    override = overrides[0]
    assert (override.from_outcome, override.to_outcome) == ("manual_review", "reject")
    assert override.reason_code == "PARTNER_OPERATOR_OVERRIDE_REJECT"
    assert override.comment == "Отказ"
    assert override.employee_id is None

    async with session_factory() as session:
        # Наш статус не меняем (решение владельца 03.12.2026).
        assert (await session.get(Application, application_id)).status == "gray_zone"

    # Серая зона больше не ждёт решения: ни во вкладке, ни в очереди админа.
    assert await _list(admin_client, "gray", external_id) == []
    assert await _list(admin_client, "action", external_id) == []
    (item,) = await _list(admin_client, "all", external_id)
    assert item["crm_decision"] == "reject"
    assert item["action_text"] is None


async def test_crm_approval_chain_is_one_decision(admin_client, session_factory, active_ruleset):
    """Одобрение в CRM — несколько статусов подряд (одобрено -> к сделке ->
    к договору): одна строка решения, а не три."""
    external_id, application_id = await _application(session_factory, status="gray_zone", outcome="manual_review")
    for status, label in (("allow", "Одобрено"), ("to_offer", "К сделке"), ("to_contract", "К договору")):
        response = await _post(_status_body(external_id, status, label))
        assert response.status_code == 200, response.text

    overrides = await _overrides(session_factory, application_id)
    assert [o.to_outcome for o in overrides] == ["approve"]
    assert overrides[0].reason_code == "PARTNER_OPERATOR_OVERRIDE_APPROVE"

    await _admin(admin_client, session_factory)
    (item,) = await _list(admin_client, "all", external_id)
    assert item["crm_decision"] == "approve"


async def test_crm_non_decision_status_is_only_logged(admin_client, session_factory, active_ruleset):
    external_id, application_id = await _application(session_factory, status="gray_zone", outcome="manual_review")
    response = await _post(_status_body(external_id, "returned", "На доработке"))
    assert response.status_code == 200, response.text

    assert await _overrides(session_factory, application_id) == []
    async with session_factory() as session:
        assert (
            await session.execute(
                select(func.count()).select_from(IntegrationEvent).where(
                    IntegrationEvent.application_id == application_id, IntegrationEvent.operation == "crm_status",
                )
            )
        ).scalar_one() == 1
    await _admin(admin_client, session_factory)
    assert [i["id"] for i in await _list(admin_client, "gray", external_id)] == [str(application_id)]


async def test_crm_decision_before_new_review_is_not_shown(admin_client, session_factory, active_ruleset):
    """CRM отказала, потом заявку пересмотрели («Рассмотреть» -> новое решение
    системы): старый отказ CRM к новому решению не относится."""
    external_id, application_id = await _application(session_factory, status="gray_zone", outcome="manual_review")
    assert (await _post(_status_body(external_id, "denied", "Отказ"))).status_code == 200
    async with session_factory() as session:
        ruleset = await get_active_ruleset_version(session)
        session.add(
            Decision(
                application_id=application_id, stage="B", outcome="manual_review", reason_code=None, freeze=False,
                triggered_rules=[], ruleset_version_id=ruleset.id,
                created_at=datetime.now(timezone.utc) + timedelta(seconds=1),
            )
        )
        await session.commit()

    await _admin(admin_client, session_factory)
    (item,) = await _list(admin_client, "gray", external_id)
    assert item["crm_decision"] is None


async def _crm_decided(session_factory, application_id, *, outcome: str, age: timedelta) -> None:
    """Решение оператора CRM, пришедшее age назад."""
    async with session_factory() as session:
        session.add(
            ManualOverride(
                application_id=application_id, decision_id=None, employee_id=None, from_outcome="manual_review",
                to_outcome=outcome, reason_code=f"PARTNER_OPERATOR_OVERRIDE_{outcome.upper()}", comment="Отказ",
                created_at=datetime.now(timezone.utc) - age,
            )
        )
        await session.commit()


async def test_new_and_decided_tabs_split_by_crm_decision(admin_client, session_factory, active_ruleset):
    """«Новые» — CRM ещё не решила (наш отказ сам по себе заявку не убирает);
    «Решённые в CRM» — решила. Только что решённая ещё полчаса видна в
    «Новых» (с отметкой «уходит»), но не в счётчике."""
    await _admin(admin_client, session_factory)
    counts_before = (await admin_client.get("/api/applications/quick-counts")).json()

    ours_only, _ = await _application(
        session_factory, status="rejected_b", outcome="reject", status_age=timedelta(hours=1),
    )
    fresh_id, fresh_app = await _application(
        session_factory, status="gray_zone", outcome="manual_review", status_age=timedelta(hours=1),
    )
    await _crm_decided(session_factory, fresh_app, outcome="reject", age=timedelta(minutes=5))
    old_id, old_app = await _application(
        session_factory, status="gray_zone", outcome="manual_review", status_age=timedelta(hours=1),
    )
    await _crm_decided(session_factory, old_app, outcome="approve", age=timedelta(minutes=31))

    # Наш отказ без решения CRM — в «Новых», не уходит.
    (item,) = await _list(admin_client, "new", ours_only)
    assert item["new_linger_until"] is None
    assert await _list(admin_client, "decided", ours_only) == []

    # CRM решила 5 минут назад — ещё в «Новых», уходит; и уже в «Решённых».
    (fresh,) = await _list(admin_client, "new", fresh_id)
    since = datetime.fromisoformat(fresh["new_linger_since"])
    until = datetime.fromisoformat(fresh["new_linger_until"])
    assert until - since == timedelta(minutes=30)
    assert until > datetime.now(timezone.utc)
    assert [i["id"] for i in await _list(admin_client, "decided", fresh_id)] == [str(fresh_app)]

    # CRM решила полчаса назад — только в «Решённых».
    assert await _list(admin_client, "new", old_id) == []
    (old,) = await _list(admin_client, "decided", old_id)
    assert old["crm_decision"] == "approve"

    counts = (await admin_client.get("/api/applications/quick-counts")).json()
    assert counts["new"] == counts_before["new"] + 1  # только ours_only
    assert counts["decided"] == counts_before["decided"] + 2
