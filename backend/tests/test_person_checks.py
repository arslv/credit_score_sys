"""Проверки человека из прошлых заявок (решение владельца 03.12.2026):
app/engine/person_checks.py, app/api/person_checks.py."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import select

from app.config import get_settings
from app.engine.person_checks import is_stale, latest_person_checks, stale_after_days
from app.engine.schema import parse_ruleset
from app.engine.stage_b_pipeline import _fssp_checked_for_decision
from app.models import Application, AuditLog, Check, Client, Guarantor
from tests._admin_helpers import create_employee, login
from tests.test_engine_pipeline import active_ruleset  # noqa: F401


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _client(session, *, number: str) -> Client:
    client = Client(
        last_name="Тестов", first_name="Тест", middle_name="Тестович", birth_date=date(1990, 1, 1),
        passport_series="8200", passport_number=number, phone="+79990000000",
    )
    session.add(client)
    await session.flush()
    return client


async def _application(session, *, client_id=None, status: str = "to_operator") -> Application:
    now = _now()
    application = Application(
        client_id=client_id, external_id=f"EXT-{uuid.uuid4().hex[:10]}", status=status,
        goods_name="Холодильник", goods_price=Decimal("50000.00"), down_payment=Decimal("5000.00"),
        term_months=12, tariff="standard", requested_amount=Decimal("45000.00"),
        profile={}, consent_pd_at=now, submitted_at=now,
    )
    session.add(application)
    await session.flush()
    return application


async def _check(
    session, application_id, *, source: str, status: str = "ok", days_ago: int = 0,
    subject_type: str = "applicant", subject_id=None, parsed: dict | None = None,
) -> Check:
    at = _now() - timedelta(days=days_ago)
    check = Check(
        application_id=application_id, subject_type=subject_type, subject_id=subject_id, source=source,
        status=status, parsed=parsed, response_raw=parsed, started_at=at, finished_at=at, duration_ms=0,
    )
    session.add(check)
    await session.flush()
    return check


async def _person_with_two_applications(session_factory, *, fssp_days_ago: int, fed_days_ago: int):
    async with session_factory() as session:
        client = await _client(session, number=f"{uuid.uuid4().int % 1_000_000:06d}")
        old = await _application(session, client_id=client.id, status="gray_zone")
        new = await _application(session, client_id=client.id)
        await _check(session, old.id, source="fssp", days_ago=fssp_days_ago, parsed={"productions": []})
        await _check(session, old.id, source="fedresurs", status="hit", days_ago=fed_days_ago,
                     parsed={"manual": True, "result": "found", "comment": "дело А15-1/2026"})
        # Сайт был недоступен — это не результат, переносить нечего.
        await _check(session, old.id, source="fssp", status="source_unavailable", days_ago=0)
        # Автоматические проверки не переносятся — в новой заявке они свои.
        await _check(session, old.id, source="rosfinmon", days_ago=1)
        await session.commit()
        return client.id, old, new


async def test_new_application_shows_prior_manual_checks_with_staleness(
    admin_client, session_factory, active_ruleset,
):
    client_id, old, new = await _person_with_two_applications(session_factory, fssp_days_ago=40, fed_days_ago=40)
    await create_employee(session_factory, email="op-pc@example.com", role="operator")
    await login(admin_client, "op-pc@example.com")

    response = await admin_client.get(f"/api/applications/{new.id}/person-checks")
    assert response.status_code == 200, response.text
    items = {i["source"]: i for i in response.json()["items"]}
    assert set(items) == {"fssp", "fedresurs"}

    fssp = items["fssp"]
    assert fssp["status"] == "ok"  # не «сайт недоступен», хоть та строка и новее
    assert fssp["subject_type"] == "applicant" and fssp["subject_id"] is None
    assert fssp["from_application_id"] == str(old.id)
    assert fssp["from_application_number"] == old.number
    assert fssp["stale"] is True and fssp["stale_after_days"] == 30  # 40 дней > 30

    fed = items["fedresurs"]
    assert fed["status"] == "hit" and fed["parsed"]["comment"] == "дело А15-1/2026"
    assert fed["stale"] is False and fed["stale_after_days"] == 90  # 40 дней < 90

    async with session_factory() as session:
        audit = (await session.execute(
            select(AuditLog).where(AuditLog.action == "view_client", AuditLog.object_id == client_id)
        )).scalars().all()
    assert len(audit) == 1 and audit[0].details["application_id"] == str(new.id)


async def test_application_own_checks_are_not_returned_as_prior(admin_client, session_factory, active_ruleset):
    _client_id, old, _new = await _person_with_two_applications(session_factory, fssp_days_ago=1, fed_days_ago=1)
    await create_employee(session_factory, email="adm-pc@example.com", role="admin")
    await login(admin_client, "adm-pc@example.com")

    # У старой заявки других заявок с проверками нет — прошлых проверок нет.
    response = await admin_client.get(f"/api/applications/{old.id}/person-checks")
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


async def test_prior_fssp_never_counts_for_approval(session_factory, active_ruleset):
    """Решение владельца: перенесённая ФССП в решении не учитывается — ни
    свежая, ни старая. Для одобрения нужна проверка в самой заявке."""
    _client_id, _old, new = await _person_with_two_applications(session_factory, fssp_days_ago=0, fed_days_ago=0)
    async with session_factory() as session:
        application = await session.get(Application, new.id)
        assert await _fssp_checked_for_decision(session, application) is False


async def test_guarantor_gets_checks_from_when_he_was_applicant(admin_client, session_factory, active_ruleset):
    async with session_factory() as session:
        person = await _client(session, number=f"{uuid.uuid4().int % 1_000_000:06d}")
        borrower = await _client(session, number=f"{uuid.uuid4().int % 1_000_000:06d}")
        earlier = await _application(session, client_id=person.id, status="approved")
        await _check(session, earlier.id, source="fssp", days_ago=3, parsed={"productions": []})
        current = await _application(session, client_id=borrower.id)
        guarantor = Guarantor(application_id=current.id, client_id=person.id, profile={}, status="used")
        session.add(guarantor)
        await session.commit()
        current_id, guarantor_id, earlier_number = current.id, guarantor.id, earlier.number

    await create_employee(session_factory, email="viewer-pc@example.com", role="viewer")
    await login(admin_client, "viewer-pc@example.com")
    response = await admin_client.get(f"/api/applications/{current_id}/person-checks")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["subject_type"] == "guarantor" and item["subject_id"] == str(guarantor_id)
    assert item["from_subject_type"] == "applicant"
    assert item["from_application_number"] == earlier_number
    assert item["stale"] is False


async def test_applicant_gets_checks_from_when_he_was_guarantor(session_factory):
    async with session_factory() as session:
        person = await _client(session, number=f"{uuid.uuid4().int % 1_000_000:06d}")
        other = await _client(session, number=f"{uuid.uuid4().int % 1_000_000:06d}")
        earlier = await _application(session, client_id=other.id)
        guarantor = Guarantor(application_id=earlier.id, client_id=person.id, profile={}, status="used")
        session.add(guarantor)
        await session.flush()
        await _check(session, earlier.id, source="fedresurs", subject_type="guarantor", subject_id=guarantor.id)
        # Проверка самого заёмщика той заявки — не про этого человека.
        await _check(session, earlier.id, source="fssp")
        await session.commit()

        latest = await latest_person_checks(session, client_id=person.id)
    assert set(latest) == {"fedresurs"}
    assert latest["fedresurs"].check.subject_type == "guarantor"


async def test_client_profile_lists_latest_check_per_source(admin_client, session_factory, active_ruleset):
    client_id, old, new = await _person_with_two_applications(session_factory, fssp_days_ago=40, fed_days_ago=5)
    async with session_factory() as session:
        await _check(session, new.id, source="fns_inn", status="no_data")
        await _check(session, new.id, source="mvd")
        await session.commit()
    await create_employee(session_factory, email="adm-pc2@example.com", role="admin")
    await login(admin_client, "adm-pc2@example.com")

    response = await admin_client.get(f"/api/clients/{client_id}/checks")
    assert response.status_code == 200, response.text
    items = {i["source"]: i for i in response.json()["items"]}
    assert set(items) == {"fssp", "fedresurs", "rosfinmon", "fns_inn"}  # МВД не показываем
    assert items["fssp"]["stale"] is True and items["fedresurs"]["stale"] is False
    assert items["rosfinmon"]["stale"] is None  # автоматическая — срока нет
    assert items["fns_inn"]["application_number"] == new.number

    missing = await admin_client.get(f"/api/clients/{uuid.uuid4()}/checks")
    assert missing.status_code == 404


def test_staleness_without_config_counts_as_stale():
    assert stale_after_days(None, "fssp") is None
    assert is_stale(_now(), None) is True
    assert is_stale(_now() - timedelta(days=29), 30) is False
    assert is_stale(_now() - timedelta(days=31), 30) is True


def test_person_checks_config_rejects_unknown_source_and_negative_days():
    raw = yaml.safe_load(Path(get_settings().ruleset_path).read_text(encoding="utf-8"))
    assert parse_ruleset(raw).person_checks.stale_after_days == {"fssp": 30, "fedresurs": 90}

    raw.pop("person_checks")
    assert parse_ruleset(raw).person_checks is None  # старые версии правил без ключа — валидны

    raw["person_checks"] = {"stale_after_days": {"rosfinmon": 10}}
    with pytest.raises(ValidationError):
        parse_ruleset(raw)
    raw["person_checks"] = {"stale_after_days": {"fssp": -1}}
    with pytest.raises(ValidationError):
        parse_ruleset(raw)
