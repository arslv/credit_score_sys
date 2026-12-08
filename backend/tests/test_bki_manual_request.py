"""Запрос в БКИ по кнопке сотрудника (решение владельца): стадия Б после
дешёвых проверок ждёт в awaiting_bki, CRM ничего не получает; сотрудник
выбирает «обычный» или «подробный» отчёт; бюро вызывается только после
заказа и с кодом выбранного вида."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
import yaml
from sqlalchemy import select

from app.config import get_settings
from app.engine.schema import parse_ruleset
from app.engine.stage_b_pipeline import finalize_stage_b, run_stage_b
from app.engine.versions import save_ruleset_version
from app.models import AuditLog, BkiReport, BkiRequestOrder, Decision, StatusHistory
from app.models import Application
from app.sources.bki import FakeBkiProvider, good_history_report
from tests._admin_helpers import create_employee, login
from tests.conftest import unique_valid_passport_series
from tests.test_engine_pipeline import _all_decisions, active_ruleset  # noqa: F401
from tests.test_engine_stage_b import (
    _bki_reports_for_applicant,
    _link_applicant_to_client,
    _mark_fssp_checked,
    _prepare_application_at_stage_b,
)


@pytest.fixture
def manual_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "bki_request_mode", "manual")


@pytest.fixture
def queued(monkeypatch):
    import app.tasks.stage_b as stage_b_tasks

    calls: list[str] = []
    monkeypatch.setattr(stage_b_tasks.request_bki_report_task, "delay", lambda app_id: calls.append(app_id))
    return calls


async def _ready_application(partner_admin, partner_client, storage, session_factory):
    external_id, application_id = await _prepare_application_at_stage_b(
        partner_admin, partner_client, storage, session_factory,
    )
    await _link_applicant_to_client(
        session_factory, application_id, series=unique_valid_passport_series(),
        number=f"{uuid.uuid4().int % 1000000:06d}",
    )
    await _mark_fssp_checked(session_factory, application_id)
    return external_id, application_id


async def _order(admin_client, session_factory, application_id, report_type: str, *, email: str):
    await create_employee(session_factory, email=email, role="operator")
    await login(admin_client, email)
    return await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": report_type})


async def test_stage_b_waits_for_order_and_sends_nothing_to_crm(
    manual_mode, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))

    status = await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)

    assert status == "awaiting_bki"
    assert provider.requested_subjects == []  # бюро не трогали
    assert await _all_decisions(partner_admin, external_id) == []  # CRM ничего не получила
    # Повторный подбор без заказа — по-прежнему ждём, бюро не трогаем.
    assert await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=provider,
    ) == "awaiting_bki"
    assert provider.requested_subjects == []
    async with session_factory() as session:
        assert (await session.execute(select(Decision).where(Decision.application_id == application_id))).first() is None


async def test_detailed_order_requests_full_report_and_approves(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))
    assert await run_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=provider,
    ) == "awaiting_bki"

    response = await _order(admin_client, session_factory, application_id, "detailed", email="bki-operator@example.com")
    assert response.status_code == 202, response.text
    assert queued == [str(application_id)]
    again = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "basic"})
    assert again.status_code == 409  # уже заказан — второго платного запроса нет

    status = await finalize_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)

    assert status == "approved"
    assert provider.requested_codes == ["report_check_applicant_premium@ip_aliev_b_a"]  # пакет из правил
    async with session_factory() as session:
        report = (await session.execute(select(BkiReport).where(BkiReport.application_id == application_id))).scalar_one()
        assert report.report_type == "detailed"
        order = (
            await session.execute(select(BkiRequestOrder).where(BkiRequestOrder.application_id == application_id))
        ).scalar_one()
        resumed = (
            await session.execute(
                select(StatusHistory).where(
                    StatusHistory.application_id == application_id,
                    StatusHistory.from_status == "awaiting_bki", StatusHistory.to_status == "stage_b",
                )
            )
        ).scalar_one()
        assert resumed.actor_type == "employee" and resumed.employee_id == order.employee_id
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "request_bki_report", AuditLog.object_id == application_id)
            )
        ).scalar_one()
        assert audit.details == {"report_type": "detailed"}
    sent = await _all_decisions(partner_admin, external_id)
    assert [d["status"] for d in sent] == ["approved"]

    # Карточка: ожидания больше нет, итог запроса — одной строкой.
    detail = (await admin_client.get(f"/api/applications/{application_id}")).json()
    assert detail["bki_order"]["pending"] is False
    assert detail["bki_result"]["status"] == "ok" and detail["bki_result"]["label"] == "Подробный"


async def test_order_stays_pending_while_stage_b_waits_for_bureau(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """После заказа заявка сразу уходит awaiting_bki -> stage_b и ждёт бюро
    секунды — карточка всё это время показывает «ждём ответа» и опрашивает."""
    _external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)
    assert (await _order(admin_client, session_factory, application_id, "basic", email="bki-wait@example.com")).status_code == 202

    async with session_factory() as session:
        application = await session.get(Application, application_id)
        application.status = "stage_b"
        session.add(StatusHistory(
            application_id=application_id, from_status="awaiting_bki", to_status="stage_b", actor_type="system",
        ))
        await session.commit()

    detail = (await admin_client.get(f"/api/applications/{application_id}")).json()
    assert detail["status"] == "stage_b"
    assert detail["bki_order"]["pending"] is True
    assert detail["bki_result"] is None


@pytest_asyncio.fixture
async def basic_without_approval(active_ruleset, session_factory):
    """Версия правил, где по «обычному» отчёту одобрять нельзя
    (allows_approval: false) и заданы пакеты бюро."""
    raw = yaml.safe_load(Path(get_settings().ruleset_path).read_text(encoding="utf-8"))
    raw["effective_from"] = (date.today() - timedelta(days=1)).isoformat()
    raw["bki"]["report_types"]["basic"].update(allows_approval=False, provider_code="BASIC@test")
    raw["bki"]["report_types"]["detailed"]["provider_code"] = "PREMIUM@test"
    async with session_factory() as session:
        row = await save_ruleset_version(session, parse_ruleset(raw))
        await session.commit()
    return row


async def test_report_type_without_approval_never_approves(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, basic_without_approval,
):
    """allows_approval: false — по такому отчёту одобряет только человек."""
    external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)

    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-basic@example.com")
    assert response.status_code == 202, response.text
    status = await finalize_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)

    assert status == "gray_zone"
    assert provider.requested_codes == ["BASIC@test"]
    async with session_factory() as session:
        decision = (await session.execute(select(Decision).where(Decision.application_id == application_id))).scalar_one()
        assert decision.outcome == "manual_review"
        assert decision.reason_code == "BKI_REPORT_TYPE_NO_APPROVAL"
        assert decision.score == Decimal("780.00")
    sent = await _all_decisions(partner_admin, external_id)
    assert "решение за оператором" in sent[-1]["reason"]

    # По обычному отчёту одобрять нельзя — можно сразу заказать подробный.
    detail = await admin_client.get(f"/api/applications/{application_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["bki_request_state"] == "retry"
    again = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "detailed"})
    assert again.status_code == 202, again.text


async def test_order_rules(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    _external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)

    # До решения по БКИ отчёт заказывается «только посмотреть» — см.
    # test_report_only_for_application_without_bki_decision.
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=FakeBkiProvider())
    await create_employee(session_factory, email="bki-early@example.com", role="operator")
    await login(admin_client, "bki-early@example.com")
    unknown = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "gold"})
    assert unknown.status_code == 422

    await create_employee(session_factory, email="bki-viewer@example.com", role="viewer")
    await login(admin_client, "bki-viewer@example.com")
    forbidden = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "basic"})
    assert forbidden.status_code == 403
    assert queued == []

    detail = await admin_client.get(f"/api/applications/{application_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "awaiting_bki"
    assert [(t["code"], t["label"], t["allows_approval"]) for t in body["bki_report_types"]] == [
        ("basic", "Обычный", True), ("detailed", "Подробный", True),
    ]
    assert body["bki_order"] is None
    async with session_factory() as session:
        assert (await session.get(Application, application_id)).status == "awaiting_bki"


async def test_report_not_received_can_be_requested_again(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """Отчёт не получен (бюро не подключено / недоступно) — серая зона, но
    кнопки остаются: запрос можно повторить, и тогда решение по отчёту."""
    from app.sources.bki import NotConfiguredBkiProvider

    external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=FakeBkiProvider())
    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-retry@example.com")
    assert response.status_code == 202, response.text
    assert await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=NotConfiguredBkiProvider(),
    ) == "gray_zone"

    detail = await admin_client.get(f"/api/applications/{application_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["bki_request_state"] == "retry"

    again = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "detailed"})
    assert again.status_code == 202, again.text
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))
    assert await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=provider,
    ) == "approved"
    assert len(provider.requested_subjects) == 1

    async with session_factory() as session:
        reasons = (
            await session.execute(
                select(Decision.reason_code).where(Decision.application_id == application_id).order_by(Decision.created_at)
            )
        ).scalars().all()
    assert reasons[0] == "BKI_NOT_CONFIGURED"
    assert [d["status"] for d in await _all_decisions(partner_admin, external_id)][-1] == "approved"

    # Одобрено по отчёту — заказать заново всё равно можно (решение владельца 16.11.2026).
    after = await admin_client.get(f"/api/applications/{application_id}")
    assert after.json()["bki_request_state"] == "retry"


async def test_crm_application_without_consent_can_request_report(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """CRM не прислала согласие на КИ — серая зона, но отчёт запросить можно
    (решение владельца 05.12.2026): сотрудник подтверждает согласие, это в аудите."""
    _external_id, application_id = await _prepare_application_at_stage_b(
        partner_admin, partner_client, storage, session_factory, consent_bki=False,
    )
    assert await run_stage_b(session_factory, application_id, partner_client=partner_client) == "gray_zone"
    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-noconsent@example.com")
    assert response.status_code == 202, response.text
    assert queued == [str(application_id)]
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application.status == "awaiting_bki"
        assert application.consent_bki_at is not None
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.object_id == application_id, AuditLog.action == "request_bki_report")
            )
        ).scalar_one()
        assert audit.details["consent_confirmed_by_employee"] is True


async def test_report_without_score_can_be_requested_again(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """Отчёт получен, но балла в нём нет (SCORE_MISSING) — серая зона, и
    запрос можно повторить (решение владельца 16.11.2026)."""
    from app.sources.bki import BkiReport

    _external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=FakeBkiProvider())
    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-noscore@example.com")
    assert response.status_code == 202, response.text
    empty = FakeBkiProvider(reports=_bki_reports_for_applicant(BkiReport(contracts=[], inquiries=[], score=None)))
    assert await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=empty,
    ) == "gray_zone"
    async with session_factory() as session:
        reasons = (
            await session.execute(select(Decision.reason_code).where(Decision.application_id == application_id))
        ).scalars().all()
    assert reasons[-1] == "SCORE_MISSING"

    detail = await admin_client.get(f"/api/applications/{application_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["bki_request_state"] == "retry"
    again = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "detailed"})
    assert again.status_code == 202, again.text


async def test_rejected_by_report_can_be_requested_again(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """Отказ по отчёту БКИ — отчёт можно заказать заново (решение владельца
    16.11.2026): заявка снова ждёт БКИ, переход пишется в историю статусов."""
    from app.sources.bki import overdue_history_report

    _external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=FakeBkiProvider())
    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-rejected@example.com")
    assert response.status_code == 202, response.text
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(overdue_history_report()))
    assert await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=provider,
    ) == "rejected_b"

    detail = await admin_client.get(f"/api/applications/{application_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["bki_request_state"] == "retry"
    again = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "detailed"})
    assert again.status_code == 202, again.text

    async with session_factory() as session:
        assert (await session.get(Application, application_id)).status == "awaiting_bki"
        history = (
            await session.execute(
                select(StatusHistory.from_status, StatusHistory.to_status)
                .where(StatusHistory.application_id == application_id)
                .order_by(StatusHistory.created_at.desc())
                .limit(1)
            )
        ).one()
    assert tuple(history) == ("rejected_b", "awaiting_bki")


async def test_manual_application_without_consent_can_request_report(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """Ручная заявка ушла в «нет согласия на КИ» (старая форма без галочки,
    сервер 17.11.2026) — запрос отчёта доступен, согласие проставляется при
    заказе."""
    _external_id, application_id = await _prepare_application_at_stage_b(
        partner_admin, partner_client, storage, session_factory, consent_bki=False,
    )
    assert await run_stage_b(session_factory, application_id, partner_client=partner_client) == "gray_zone"
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        application.source = "manual"
        await session.commit()

    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-manual-consent@example.com")
    assert response.status_code == 202, response.text
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        assert application.status == "awaiting_bki"
        assert application.consent_bki_at is not None


@pytest.fixture
def queued_report_only(monkeypatch):
    import app.tasks.stage_b as stage_b_tasks

    calls: list[str] = []
    monkeypatch.setattr(stage_b_tasks.fetch_bki_report_only_task, "delay", lambda app_id: calls.append(app_id))
    return calls


async def test_report_only_for_application_without_bki_decision(
    manual_mode, queued, queued_report_only, admin_client, partner_admin, partner_client, storage,
    session_factory, active_ruleset,
):
    """Отчёт можно получить у любой заявки с известным клиентом (решение
    владельца 05.12.2026): заявка ещё не дошла до решения по БКИ — отчёт
    сохраняется и виден в карточке, а статус и решение не меняются, CRM
    ничего не получает."""
    from app.engine.bki_report_only import fetch_report_only

    external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    async with session_factory() as session:
        status_before = (await session.get(Application, application_id)).status
    assert status_before == "to_operator"
    decisions_before = await _all_decisions(partner_admin, external_id)

    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-report-only@example.com")
    assert response.status_code == 202, response.text
    assert queued_report_only == [str(application_id)] and queued == []

    detail = await admin_client.get(f"/api/applications/{application_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["bki_order"]["pending"] is True
    again = await admin_client.post(f"/api/applications/{application_id}/bki-request", json={"report_type": "basic"})
    assert again.status_code == 409, again.text

    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))
    assert await fetch_report_only(session_factory, application_id, bki_provider=provider) == "ok"
    assert len(provider.requested_subjects) == 1

    async with session_factory() as session:
        assert (await session.get(Application, application_id)).status == status_before
        reports = (
            await session.execute(select(BkiReport).where(BkiReport.application_id == application_id))
        ).scalars().all()
    assert [r.report_type for r in reports] == ["basic"]
    assert await _all_decisions(partner_admin, external_id) == decisions_before

    after = await admin_client.get(f"/api/applications/{application_id}")
    assert after.status_code == 200, after.text
    body = after.json()
    assert body["bki_result"]["status"] == "ok"
    assert body["bki_result"]["score_band"] in ("low", "mid", "high")
    assert body["bki_order"]["pending"] is False
    assert body["bki_request_state"] == "report_only"  # можно запросить ещё раз


async def test_no_bki_request_without_client(
    manual_mode, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """Нет паспортных данных (клиент не определён) — запросить отчёт не по кому."""
    _external_id, application_id = await _prepare_application_at_stage_b(
        partner_admin, partner_client, storage, session_factory,
    )
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        if application.client_id is not None:
            pytest.skip("клиент привязан уже при подаче — сценарий без клиента тут не воспроизвести")
    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-no-client@example.com")
    assert response.status_code == 409


@pytest.mark.parametrize(
    ("score", "band"),
    [("383", "low"), ("449.99", "low"), ("450", "mid"), ("699", "mid"), ("700", "high"), ("845", "high")],
)
def test_score_band_by_rule_thresholds(score, band):
    """Цвет плитки кредитной истории — по порогам из правил (06.12.2026)."""
    from app.api.applications import score_band
    from app.engine.schema import ScoreThresholdsConfig

    thresholds = ScoreThresholdsConfig(enabled=True, auto_approve_above=700, auto_reject_below=450)
    assert score_band(Decimal(score), thresholds) == band
    off = ScoreThresholdsConfig(enabled=False, auto_approve_above=700, auto_reject_below=450)
    assert score_band(Decimal(score), off) is None


async def test_crm_update_after_decision_recalculates_on_same_report(
    manual_mode, queued, admin_client, partner_admin, partner_client, storage, session_factory, active_ruleset,
):
    """Решение владельца 08.12.2026: CRM прислала изменённую анкету по уже
    одобренной заявке — решение пересчитывается. Отчёт КИ по заявке уже
    заказывали и он в кэше — по нему же, без нового платного запроса и без
    кнопки сотрудника."""
    from app.engine.state_machine import reopen_on_crm_update
    from app.integrations.adapter import content_hash
    from app.models import ExternalSnapshot

    external_id, application_id = await _ready_application(partner_admin, partner_client, storage, session_factory)
    provider = FakeBkiProvider(reports=_bki_reports_for_applicant(good_history_report()))
    await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)
    response = await _order(admin_client, session_factory, application_id, "basic", email="bki-crm-update@example.com")
    assert response.status_code == 202, response.text
    assert await finalize_stage_b(
        session_factory, application_id, partner_client=partner_client, bki_provider=provider,
    ) == "approved"
    assert len(provider.requested_codes) == 1

    # Новая анкета от CRM (поменяли условия сделки) — заявка снова на проверке.
    async with session_factory() as session:
        application = await session.get(Application, application_id)
        last = (
            await session.execute(
                select(ExternalSnapshot)
                .where(ExternalSnapshot.application_id == application_id, ExternalSnapshot.stage == "B")
                .order_by(ExternalSnapshot.received_at.desc())
            )
        ).scalars().first()
        payload = {**last.payload_raw, "edited": "crm"}
        session.add(ExternalSnapshot(
            application_id=application_id, stage="B", payload_raw=payload, content_hash=content_hash(payload),
        ))
        assert reopen_on_crm_update(session, application) is True
        await session.commit()

    status = await run_stage_b(session_factory, application_id, partner_client=partner_client, bki_provider=provider)

    assert status == "approved"
    assert len(provider.requested_codes) == 1  # бюро второй раз не вызывали
    sent = await _all_decisions(partner_admin, external_id)
    assert [d["status"] for d in sent] == ["approved", "approved"]
    async with session_factory() as session:
        reopened = (
            await session.execute(
                select(StatusHistory).where(
                    StatusHistory.application_id == application_id,
                    StatusHistory.from_status == "approved", StatusHistory.to_status == "to_operator",
                )
            )
        ).scalar_one()
        assert reopened.actor_type == "system"
