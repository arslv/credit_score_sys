"""T23: рейтинг клиента — скоркарта заказчика («Рейтинг клиента.docx»).

Правила берутся из настоящего config/rulesets/dev.yaml: тест проверяет и сам
расчёт, и что конфиг описывает документ заказчика (возраст, контакты, работа,
прописка, автозапрос поручителя). Плюс сквозное: контакты из /review доходят
до снимка анкеты, рейтинг — до карточки (с ПД только ролям с доступом)."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from app.config import get_settings
from app.engine.client_rating import compute_client_rating
from app.engine.schema import RatingGuarantorProductRule, load_ruleset_from_yaml, parse_ruleset
from app.engine.versions import save_ruleset_version
from app.models import Application, ExternalSnapshot, OcrResult
from tests._crm import SCORING_PATH, crm_headers, new_order_id, scoring_body

AS_OF = date(2026, 10, 1)
MAKHACHKALA = "Республика Дагестан, г. Махачкала, ул. Учебная, д. 1, кв. 2"


@pytest.fixture(scope="module")
def config():
    rating = load_ruleset_from_yaml(get_settings().ruleset_path).client_rating
    assert rating is not None, "в dev.yaml нет раздела client_rating"
    return rating


def _born(age: int) -> date:
    return date(AS_OF.year - age, 3, 1)


def _rate(config, *, age=45, address=MAKHACHKALA, stage_b=None, financed=Decimal("40000")):
    return compute_client_rating(
        config, birth_date=_born(age) if age is not None else None, as_of=AS_OF,
        registration_address=address, stage_b=stage_b, financed_amount=financed,
    )


def _other_reasons(rating):
    """Причины «нужен поручитель», кроме низкого рейтинга (его — отдельные тесты)."""
    return [r for r in rating.guarantor_reasons if not r.reason.startswith("Рейтинг ")]


def _points(rating, criterion):
    return next(i for i in rating.items if i.criterion == criterion).points


def _stage_b(*, relations=(), employer="", position="", employment_type="employed", guarantor=None, category=None):
    return {
        "employment": {"type": employment_type, "employer": employer, "position": position},
        "contacts": [{"relation": r} for r in relations],
        "guarantor": guarantor,
        "deal": {"goods_category_code": category},
    }


@pytest.mark.parametrize(
    ("age", "points"),
    [(21, -500), (23, -20), (26, 0), (29, 30), (33, 60), (37, 90), (45, 100), (60, 60), (68, 0)],
)
def test_age_bands_from_customer_document(config, age, points):
    assert _points(_rate(config, age=age), "age") == points


def test_under_21_zero_with_guarantor_and_guarantor_reason(config):
    alone = _rate(config, age=21, stage_b=_stage_b())
    assert _points(alone, "age") == -500
    assert [r.reason for r in _other_reasons(alone)] == ["Возраст 21 год"]
    assert not _other_reasons(alone)[0].satisfied

    with_guarantor = _rate(config, age=21, stage_b=_stage_b(guarantor={"last_name": "Х"}))
    assert _points(with_guarantor, "age") == 0
    assert all(r.satisfied for r in with_guarantor.guarantor_reasons)


def test_66_plus_requires_guarantor(config):
    assert [r.reason for r in _other_reasons(_rate(config, age=67))] == ["Возраст 67 лет"]


@pytest.mark.parametrize(
    ("age", "relations", "points"),
    [
        (25, ("parent", "sibling"), 100),
        (45, ("relative",), 100),
        (35, ("friend", "colleague"), -150),
        (25, ("sibling",), -150),
        (35, ("sibling",), 0),
    ],
)
def test_contacts_rules_first_match(config, age, relations, points):
    assert _points(_rate(config, age=age, stage_b=_stage_b(relations=relations)), "contacts") == points


def test_contacts_missing_is_not_counted(config):
    rating = _rate(config, stage_b=_stage_b(relations=()))
    assert _points(rating, "contacts") is None


@pytest.mark.parametrize(
    ("employer", "position", "employment_type", "points"),
    [
        ("Школа № 12", "учительница", "employed", 300),
        ("ШКОЛА", "  Учитель-Логопед ", "employed", 300),
        ("ОМВД по району", "инспектор", "employed", 300),
        ("Сбербанк", "менеджер", "employed", 230),
        ("05.ру", "продавец", "employed", 150),
        ("Супермаркет", "кассир", "employed", 120),
        ("", "", "pensioner", 120),
        ("Кафе", "официант", "employed", 50),
        ("Такси", "таксист", "self_employed", 20),
        ("ЧОП", "охранник", "employed", 0),
        ("ООО «Ромашка»", "менеджер", "employed", 0),
    ],
)
def test_work_categories(config, employer, position, employment_type, points):
    stage_b = _stage_b(employer=employer, position=position, employment_type=employment_type)
    assert _points(_rate(config, stage_b=stage_b), "work") == points


def _item(rating, criterion):
    return next(i for i in rating.items if i.criterion == criterion)


def test_missing_in_rules_marks_unknown_work_and_place_only(config):
    """Место работы / район есть, а в правилах нет — карточка предложит
    дописать правила (09.12.2026). Нет данных или правило нашлось — нет."""
    unknown = _rate(
        config, address="г. Москва, ул. Макетная, д. 5",
        stage_b=_stage_b(employer="ПЕД. колледж", position="педагог"),
    )
    assert _item(unknown, "work").points == 0
    assert _item(unknown, "work").missing_in_rules is True
    assert _item(unknown, "registration").missing_in_rules is True

    known = _rate(config, stage_b=_stage_b(employer="Школа", position="учитель"))
    assert _item(known, "work").missing_in_rules is False
    assert _item(known, "registration").missing_in_rules is False

    empty = _rate(config, address=None, stage_b=_stage_b())
    assert _item(empty, "work").missing_in_rules is False
    assert _item(empty, "registration").missing_in_rules is False


def test_work_unknown_without_text_is_not_counted(config):
    assert _points(_rate(config, stage_b=_stage_b()), "work") is None


@pytest.mark.parametrize(
    ("address", "points"),
    [
        (MAKHACHKALA, 100),
        ("Республика Дагестан, г. Кизляр, ул. Примерная, 3", 80),
        ("Республика Дагестан, Кизлярский р-н, с. Новое", 80),
        ("Республика Дагестан, Дахадаевский р-н", 60),
        ("Республика Дагестан, Сулейман-Стальский р-н", 50),
        ("Республика Дагестан, Ахтынский р-н", -50),
        ("Республика Дагестан, Гунибский р-н", -100),
        ("Республика Дагестан, Хунзахский р-н", -200),
    ],
)
def test_registration_groups(config, address, points):
    assert _points(_rate(config, address=address), "registration") == points


def test_mountain_district_and_refused_village_request_guarantor(config):
    mountain = _rate(config, address="Республика Дагестан, Цумадинский р-н, с. Агвали")
    assert any("Цумадинский" in r.reason for r in mountain.guarantor_reasons)

    refused = _rate(config, address="Республика Дагестан, г. Махачкала, пос. Ташкапур")
    assert _points(refused, "registration") is None  # отказная прописка — без баллов
    assert any("Отказная прописка" in r.reason for r in refused.guarantor_reasons)


def test_other_region_not_counted(config):
    rating = _rate(config, address="г. Москва, ул. Макетная, д. 5")
    assert _points(rating, "registration") is None


def test_young_client_expensive_phone_requests_guarantor(config):
    phone = _stage_b(relations=("parent",), category="phones")
    # В dev.yaml правило снято (решение владельца 02.11.2026).
    assert not _other_reasons(_rate(config, age=23, stage_b=phone, financed=Decimal("55000")))

    # Механизм остался — правило можно вернуть в конфиге.
    with_rule = config.model_copy(update={"guarantor_product_rules": [RatingGuarantorProductRule(
        label="телефон от 50 000 ₽ в рассрочку, клиенту 24 года или меньше",
        goods_category_codes=["phones"], financed_amount_min=Decimal("50000"), age_max=24,
    )]})
    assert any("телефон" in r.reason for r in _rate(with_rule, age=23, stage_b=phone, financed=Decimal("55000")).guarantor_reasons)
    assert not _other_reasons(_rate(with_rule, age=23, stage_b=phone, financed=Decimal("30000")))
    assert not any("телефон" in r.reason for r in _rate(with_rule, age=30, stage_b=phone, financed=Decimal("55000")).guarantor_reasons)


def test_low_rating_requires_guarantor(config):
    """Решение владельца 07.12.2026: рейтинг ниже порога — нужен поручитель;
    с поручителем в анкете причина выполнена. Рейтинг — сама сумма баллов
    (08.12.2026), без пересчёта в другую шкалу."""
    assert config.guarantor_required_below == 120
    assert config.guarantor_required_for_approval is True
    # 45 лет, Махачкала, госработа, родители и брат: 600 из 600.
    good = _rate(config, age=45, stage_b=_stage_b(relations=("parent", "sibling"), employer="Школа", position="учитель"))
    assert (good.total, good.max_total) == (600, 600)
    assert not good.guarantor_reasons
    # 25 лет, Махачкала, курьер, только друзья: 0 + 100 + 0 − 150 = −50.
    weak_stage_b = _stage_b(relations=("friend",), employer="Доставка", position="курьер")
    weak = _rate(config, age=25, stage_b=weak_stage_b)
    assert weak.total == -50
    assert [r.reason for r in weak.guarantor_reasons] == ["Рейтинг -50 из 600 (порог 120)"]
    assert not weak.guarantor_reasons[0].satisfied
    with_guarantor = _rate(config, age=25, stage_b={**weak_stage_b, "guarantor": {"last_name": "Х"}})
    assert with_guarantor.guarantor_reasons[0].satisfied


def test_rating_threshold_boundary_and_off(config):
    # Порог — в баллах скоркарты: ровно на пороге поручитель не нужен, на балл ниже — нужен.
    stage_b = _stage_b(relations=("parent", "sibling"), employer="Школа", position="учитель")
    total = _rate(config, age=45, stage_b=stage_b).total
    at = config.model_copy(update={"guarantor_required_below": total})
    above = config.model_copy(update={"guarantor_required_below": total + 1})
    assert not _other_reasons(_rate(at, age=45, stage_b=stage_b)) and not _rate(at, age=45, stage_b=stage_b).guarantor_reasons
    assert [r.reason for r in _rate(above, age=45, stage_b=stage_b).guarantor_reasons] == [f"Рейтинг {total} из 600 (порог {total + 1})"]
    off = config.model_copy(update={"guarantor_required_below": None})
    assert not _other_reasons(_rate(off, age=25)) and not _rate(off, age=25).guarantor_reasons


def test_points_sum_and_missing_do_not_count(config):
    stage_b = _stage_b(relations=("parent", "sibling"), employer="Школа", position="учитель")
    rating = _rate(config, age=45, stage_b=stage_b)
    assert rating.total == 100 + 100 + 300 + 100
    assert rating.affects_decision is False
    assert rating.not_yet_counted  # платёжеспособность и т.п. — честно названы

    before_review = _rate(config, age=45, stage_b=None)
    assert before_review.total == 100 + 100  # возраст + прописка; контакты/работа — нет данных
    assert [i.points for i in before_review.items if i.criterion in ("contacts", "work")] == [None, None]


# --- сквозное: /review -> снимок анкеты -> карточка --------------------------------


async def _active_ruleset(session_factory):
    raw = yaml.safe_load(Path(get_settings().ruleset_path).read_text(encoding="utf-8"))
    raw["effective_from"] = (date.today() - timedelta(days=1)).isoformat()
    async with session_factory() as session:
        await save_ruleset_version(session, parse_ruleset(raw))
        await session.commit()


async def _application(session_factory, *, external_id: str, stage_b: dict | None) -> uuid.UUID:
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        application = Application(
            external_id=external_id, status="to_operator", goods_name="Смартфон", goods_price=Decimal("60000"),
            down_payment=Decimal("0"), term_months=12, tariff="standard", requested_amount=Decimal("60000"),
            profile={}, consent_pd_at=now, submitted_at=now,
        )
        session.add(application)
        await session.flush()
        fields = {
            "birth_date": {"value": (date.today() - timedelta(days=45 * 366)).isoformat(), "confidence": 0.98},
            "registration_address": {"value": MAKHACHKALA, "confidence": 0.98},
        }
        session.add(OcrResult(
            application_id=application.id, provider="fake", response_raw={}, fields={"fields": fields, "flags": {}},
        ))
        if stage_b is not None:
            session.add(ExternalSnapshot(
                application_id=application.id, stage="B", payload_raw={"stage_b": stage_b}, content_hash="x" * 64,
            ))
        await session.commit()
        return application.id


async def test_review_webhook_keeps_contacts_and_employer(partner_webhook_client, session_factory, monkeypatch):
    from sqlalchemy import select

    import app.tasks.stage_b as stage_b_tasks

    monkeypatch.setattr(stage_b_tasks.process_single_application_task, "delay", lambda *a: None)
    external_id = new_order_id()
    await _application(session_factory, external_id=external_id, stage_b=None)
    body = scoring_body(
        external_id, price=60000, down=0, term=12, income=80000, tariff="standard",
        employment={"type": "employed", "employer": "Школа № 12", "position": "учитель"},
        contacts=[{"name": "Мама", "phone": "+79990001122", "relation": "parent"}],
    )
    response = await partner_webhook_client.post(SCORING_PATH, json=body, headers=crm_headers())
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        snapshot = (await session.execute(
            select(ExternalSnapshot).where(ExternalSnapshot.stage == "B")
        )).scalars().one()
    stage_b = snapshot.payload_raw["stage_b"]
    assert stage_b["contacts"] == [{"name": "Мама", "phone": "+79990001122", "relation": "parent"}]
    assert stage_b["employment"]["employer"] == "Школа № 12"


async def test_card_shows_rating_with_values_to_every_role(admin_client, session_factory):
    from tests._admin_helpers import create_employee, login

    await _active_ruleset(session_factory)
    stage_b = _stage_b(relations=("parent", "sibling"), employer="Школа", position="учитель")
    application_id = await _application(session_factory, external_id="RATING-2", stage_b=stage_b)

    await create_employee(session_factory, email="rating-risk@example.com", role="admin")
    await login(admin_client, "rating-risk@example.com")
    response = await admin_client.get(f"/api/applications/{application_id}")
    assert response.status_code == 200, response.text
    rating = response.json()["client_rating"]
    assert rating["total"] == 600
    assert rating["affects_decision"] is False
    assert {i["criterion"]: i["value"] for i in rating["items"]}["registration"] == "Махачкала"
    assert not any(i["missing_in_rules"] for i in rating["items"])

    await create_employee(session_factory, email="rating-viewer@example.com", role="viewer")
    await login(admin_client, "rating-viewer@example.com")
    response = await admin_client.get(f"/api/applications/{application_id}")
    assert response.status_code == 200, response.text
    rating = response.json()["client_rating"]
    assert rating["total"] == 600
    # T23: персданные не скрываются ни у одной роли — значения видны и наблюдателю.
    assert {i["criterion"]: i["value"] for i in rating["items"]}["registration"] == "Махачкала"


def test_rating_bounds_come_from_config(config):
    """T23: границы рейтинга — из правил: у суммы и у каждого критерия
    (лучший и худший возможный балл, «без баллов» = 0 тоже входит)."""
    from app.engine.client_rating import criterion_bounds

    bounds = criterion_bounds(config)
    assert bounds["age"] == (-500, 100)
    assert bounds["contacts"] == (-150, 100)
    assert bounds["work"] == (0, 300)
    assert bounds["registration"][1] == 100
    rating = compute_client_rating(
        config, birth_date=date(1985, 1, 1), as_of=date(2026, 10, 12),
        registration_address="г. Махачкала", stage_b=None, financed_amount=None,
    )
    assert rating.max_total == sum(high for _, high in bounds.values()) == 600
    assert rating.min_total == sum(low for low, _ in bounds.values())
    age_item = next(i for i in rating.items if i.criterion == "age")
    assert (age_item.min_points, age_item.max_points) == (-500, 100)

