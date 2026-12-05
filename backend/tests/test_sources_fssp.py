import base64
from datetime import date
from pathlib import Path

import httpx
import respx
from httpx import Response

from app.engine.fssp import summarize_productions
from app.engine.schema import FsspCategory, FsspClassificationRule
from app.redis import get_redis
from app.sources.base import CheckStatus, Subject
from app.sources.fssp import (
    FakeFsspCaptchaSource,
    FsspCaptchaHttpSource,
    FsspRateLimitedError,
    FsspSearchError,
    FsspValidationError,
    parse_fssp_details,
    parse_fssp_result_html,
)

_SUBJECT = Subject(last_name="Иванов", first_name="Иван", middle_name="Иванович", birth_date=date(1990, 1, 15))
_CLASSIFICATION = [
    FsspClassificationRule(category=FsspCategory.NOISE, match=["гибдд"]),
    FsspClassificationRule(category=FsspCategory.CREDIT_DEBT, match=["кредит", "займ"]),
]

_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _jsonp(data_html: str) -> str:
    import json

    return "(" + json.dumps({"data": data_html, "err": "", "e": ""}) + ");"


def _captcha_html(code_id: str) -> str:
    return (
        f'<div id="captcha-popup"><form action="https://is.fssp.gov.ru" '
        f'url="/ajax_search?code_id={code_id}">'
        f'<img src="data:image/png;base64,{_TINY_PNG_B64}"/></form></div>'
    )


def _not_found_html() -> str:
    return '<div class="iss"><div class="results"><div class="empty">По вашему запросу ничего не найдено</div></div></div>'


def _wrong_code_html() -> str:
    return '<div class="iss"><div class="results"><div class="empty">Количество неверных попыток ввода кода превышено. Попробуйте позже</div></div></div>'


def _found_html(productions: list[tuple[str, str]]) -> str:
    blocks = "".join(
        f'<div class="production"><div class="field" data-name="predmet">{subj}</div>'
        f'<div class="field" data-name="summa">{amount}</div></div>'
        for subj, amount in productions
    )
    return f'<div class="iss"><div class="results">{blocks}</div></div>'


# --- парсер HTML (синтетика — см. оговорку в app/sources/fssp.py) -------------


def test_parse_fssp_result_html_extracts_productions():
    html = _found_html([("Взыскание по кредитному договору", "50000"), ("Штраф ГИБДД", "3000")])
    productions = parse_fssp_result_html(html)
    assert len(productions) == 2
    assert productions[0]["subject"] == "Взыскание по кредитному договору"
    assert productions[0]["amount"] == "50000"


def test_parse_live_results_table_counts_only_open_proceedings():
    """Живой формат is.fssp.gov.ru (сверено по первому реальному ответу с
    найденным производством, 09.11.2026; фикстура обезличена): таблица
    class="list", строка на производство; исполнительский сбор — отдельной
    строкой; оконченное производство — не долг."""
    html = (Path(__file__).parent / "fixtures" / "fssp_live_found.html").read_text(encoding="utf-8")

    productions = parse_fssp_result_html(html)

    assert [(p["subject"], p["amount"]) for p in productions] == [
        ("Задолженность по кредитным платежам (кроме ипотеки)", "3841.59"),
        ("Исполнительский сбор", "3023.56"),
    ]
    assert productions[0]["raw"]["number"] == "111111/25/05030-ИП от 16.07.2025"


def test_parse_unknown_structure_is_none_and_only_ended_is_empty():
    assert parse_fssp_result_html("<div>что-то другое</div>") is None
    html = (Path(__file__).parent / "fixtures" / "fssp_live_found.html").read_text(encoding="utf-8")
    # Первая пустая ячейка — «дата окончания» открытого производства.
    only_ended = html.replace('<td class=""></td>', '<td class="">01.01.2026</td>', 1)
    assert parse_fssp_result_html(only_ended) == []  # таблица есть, открытых нет — не ошибка


# --- FakeFsspCaptchaSource ------------------------------------------------------


async def test_fake_search_returns_captcha_and_code_id():
    source = FakeFsspCaptchaSource()
    challenge = await source.search(_SUBJECT, region_code="05")
    assert challenge.code_id
    assert challenge.captcha_png


async def test_fake_search_missing_required_field_raises_validation_error():
    """T16, живой прогон (ваше явное указание, п.2/3 правок): пустой
    обязательный Subject — своя ошибка, не «сайт недоступен», и фейк должен
    падать так же, как настоящий источник (иначе баг не поймать тестом)."""
    source = FakeFsspCaptchaSource()
    try:
        await source.search(Subject(last_name="Иванов"), region_code="05")
        assert False, "должно было бросить FsspValidationError"
    except FsspValidationError as exc:
        assert "имя" in str(exc) or "дата рождения" in str(exc)


async def test_fake_submit_correct_code_not_found():
    source = FakeFsspCaptchaSource(valid_code="12345")
    challenge = await source.search(_SUBJECT, region_code="05")
    outcome = await source.submit_code(
        code_id=challenge.code_id, code="12345", subject=_SUBJECT, region_code="05",
        
    )
    assert outcome.kind == "ok"
    assert outcome.check_result.status == CheckStatus.OK
    assert outcome.check_result.parsed["productions"] == []


async def test_fake_submit_correct_code_with_hit():
    productions = [{"subject": "Взыскание по кредитному договору", "amount": "50000"}]
    source = FakeFsspCaptchaSource(valid_code="12345", productions=productions)
    challenge = await source.search(_SUBJECT, region_code="05")
    outcome = await source.submit_code(
        code_id=challenge.code_id, code="12345", subject=_SUBJECT, region_code="05",
    )
    assert outcome.check_result.status == CheckStatus.HIT
    # Классификация — не в source (убрала бы циклический импорт sources<->engine),
    # её считает вызывающий код (app/api/fssp.py) поверх сырых productions.
    features = summarize_productions(outcome.check_result.parsed["productions"], _CLASSIFICATION)
    assert features["fssp_credit_debt_amount"] == 50000.0


async def test_fake_submit_wrong_code():
    source = FakeFsspCaptchaSource(valid_code="12345")
    challenge = await source.search(_SUBJECT, region_code="05")
    outcome = await source.submit_code(
        code_id=challenge.code_id, code="00000", subject=_SUBJECT, region_code="05",
        
    )
    assert outcome.kind == "wrong_code"


# --- FsspCaptchaHttpSource (протокол с живой разведки T16) ---------------------


def _http_source() -> FsspCaptchaHttpSource:
    return FsspCaptchaHttpSource(redis=get_redis(), request_timeout_seconds=5, throttle_interval_seconds=0.01)


@respx.mock
async def test_http_search_returns_captcha():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(200, text=_jsonp(_captcha_html("code-id-1")))
    )
    challenge = await _http_source().search(_SUBJECT, region_code="05")
    assert challenge.code_id == "code-id-1"
    assert base64.b64decode(_TINY_PNG_B64) == challenge.captcha_png


@respx.mock
async def test_http_search_missing_required_field_raises_without_network_call():
    """T16, живой прогон: пустой обязательный Subject -> FsspValidationError,
    сайт вообще не запрашивается (respx без зарегистрированного мока — любой
    реальный вызов здесь обвалил бы тест)."""
    incomplete = Subject(last_name="Иванов", first_name="Иван")  # нет даты рождения
    try:
        await _http_source().search(incomplete, region_code="05")
        assert False, "должно было бросить FsspValidationError"
    except FsspValidationError as exc:
        assert "дата рождения" in str(exc)


@respx.mock
async def test_http_search_network_error_raises():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(side_effect=httpx.TimeoutException("timeout"))
    try:
        await _http_source().search(_SUBJECT, region_code="05")
        assert False, "должно было бросить FsspSearchError"
    except FsspSearchError as exc:
        assert exc.raw_response is None  # сети не было вовсе — нет и ответа (п.5 ваших правок)


@respx.mock
async def test_http_search_no_captcha_in_response_raises_with_raw_response():
    """T16, живой прогон — ровно то, что вы увидели: сайт реально ответил
    (200, валидный JSONP), просто без капчи. Сообщение должно отличаться от
    сетевой ошибки (п.5 ваших правок), и сырой ответ должен сохраниться
    (правило 3 CLAUDE.md), чтобы можно было разобраться, что сайт вернул."""
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(200, text=_jsonp("<html>неожиданная страница</html>"))
    )
    try:
        await _http_source().search(_SUBJECT, region_code="05")
        assert False, "должно было бросить FsspSearchError"
    except FsspSearchError as exc:
        assert "без капчи" in str(exc)
        assert "недоступен" not in str(exc)  # не путаем с сетевой ошибкой
        assert exc.raw_response is not None
        assert exc.raw_response["data"] == "<html>неожиданная страница</html>"


@respx.mock
async def test_http_submit_code_not_found():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(200, text=_jsonp(_not_found_html()))
    )
    outcome = await _http_source().submit_code(
        code_id="code-id-1", code="12345", subject=_SUBJECT, region_code="05",
    )
    assert outcome.kind == "ok"
    assert outcome.check_result.status == CheckStatus.OK


@respx.mock
async def test_http_submit_code_wrong_code():
    """Неверный код — сайт сразу показывает новую капчу."""
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(200, text=_jsonp(_captcha_html("code-id-2")))
    )
    outcome = await _http_source().submit_code(
        code_id="code-id-1", code="00000", subject=_SUBJECT, region_code="05",
    )
    assert outcome.kind == "wrong_code"


@respx.mock
async def test_http_submit_attempts_exceeded_is_rate_limited():
    """«Количество неверных попыток превышено. Попробуйте позже» — блокировка,
    не повод сразу просить новую капчу (это её продлевает)."""
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(200, text=_jsonp(_wrong_code_html()))
    )
    outcome = await _http_source().submit_code(
        code_id="code-id-1", code="00000", subject=_SUBJECT, region_code="05",
    )
    assert outcome.kind == "rate_limited"
    assert outcome.check_result.status == CheckStatus.SOURCE_UNAVAILABLE


def _blocked_html() -> str:
    return '<div class="results" style="margin:10px 0;"><div class="empty">Извините, что-то пошло не так. Попробуйте позже</div></div>'


@respx.mock
async def test_http_search_blocked_raises_rate_limited_with_raw():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(return_value=Response(200, text=_jsonp(_blocked_html())))
    try:
        await _http_source().search(_SUBJECT, region_code="05")
        assert False, "должно было бросить FsspRateLimitedError"
    except FsspRateLimitedError as exc:
        assert exc.raw_response["data"] == _blocked_html()


async def test_block_cooldown_and_measured_duration():
    from datetime import timedelta

    from app.sources import fssp_cooldown

    redis = get_redis()
    await redis.delete("fssp:block:since", "fssp:block:last", "fssp:block:durations")
    assert await fssp_cooldown.active_block(redis, 600) is None

    block = await fssp_cooldown.mark_blocked(redis, 600)
    assert block.typical_minutes is None
    active = await fssp_cooldown.active_block(redis, 600)
    assert active is not None and active.retry_at > active.since
    assert await fssp_cooldown.active_block(redis, 0) is None  # пауза прошла — можно пробовать

    # Блокировка началась 12 минут назад, сейчас поиск прошёл — запомнили ~12 мин.
    await redis.set("fssp:block:since", (block.since - timedelta(minutes=12)).isoformat())
    await fssp_cooldown.mark_ok(redis)
    assert await fssp_cooldown.active_block(redis, 600) is None
    again = await fssp_cooldown.mark_blocked(redis, 600)
    assert again.typical_minutes == 12
    await redis.delete("fssp:block:since", "fssp:block:last", "fssp:block:durations")


@respx.mock
async def test_http_submit_code_hit():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(
            200, text=_jsonp(_found_html([("Взыскание по кредитному договору", "50000")]))
        )
    )
    outcome = await _http_source().submit_code(
        code_id="code-id-1", code="12345", subject=_SUBJECT, region_code="05",
    )
    assert outcome.kind == "ok"
    assert outcome.check_result.status == CheckStatus.HIT
    features = summarize_productions(outcome.check_result.parsed["productions"], _CLASSIFICATION)
    assert features["fssp_credit_debt_amount"] == 50000.0


@respx.mock
async def test_http_submit_code_unparseable_is_error_not_autoreject():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(
        return_value=Response(200, text=_jsonp('<div class="iss">что-то неожиданное, не похоже ни на что</div>'))
    )
    outcome = await _http_source().submit_code(
        code_id="code-id-1", code="12345", subject=_SUBJECT, region_code="05",
    )
    assert outcome.kind == "ok"
    assert outcome.check_result.status == CheckStatus.ERROR
    assert outcome.check_result.response_raw is not None  # сырой ответ сохранён — оператор видит его


@respx.mock
async def test_http_submit_code_network_error_is_source_unavailable():
    respx.get("https://is.fssp.gov.ru/ajax_search").mock(side_effect=httpx.TimeoutException("timeout"))
    outcome = await _http_source().submit_code(
        code_id="code-id-1", code="12345", subject=_SUBJECT, region_code="05",
    )
    assert outcome.kind == "source_unavailable"
    assert outcome.check_result.status == CheckStatus.SOURCE_UNAVAILABLE


async def test_dev_fssp_source_shows_readable_captcha_and_accepts_its_code():
    """Режим разработки: картинка — настоящий PNG с кодом, код 000000
    принимается без состояния (источник создаётся заново на каждый запрос)."""
    from datetime import date

    from app.sources.base import Subject
    from app.sources.fssp import DEV_CAPTCHA_CODE, DevFsspCaptchaSource

    subject = Subject(last_name="Тестова", first_name="Анна", birth_date=date(1990, 1, 1))
    challenge = await DevFsspCaptchaSource().search(subject, region_code="05")
    assert challenge.captcha_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(challenge.captcha_png) > 100  # не 1×1 заглушка

    accepted = await DevFsspCaptchaSource().submit_code(
        code_id=challenge.code_id, code=DEV_CAPTCHA_CODE, subject=subject, region_code="05"
    )
    assert accepted.kind == "ok"
    wrong = await DevFsspCaptchaSource().submit_code(
        code_id=challenge.code_id, code="123456", subject=subject, region_code="05"
    )
    assert wrong.kind == "wrong_code"


def test_fssp_source_mode_overrides_external_sources_mode():
    """FSSP_SOURCE_MODE=http — настоящая капча ФССП, хотя остальные источники в fake."""
    from app.config import Settings
    from app.sources.factory import build_fssp_captcha_source
    from app.sources.fssp import DevFsspCaptchaSource, FsspCaptchaHttpSource

    assert isinstance(
        build_fssp_captcha_source(Settings(external_sources_mode="fake", fssp_source_mode="")), DevFsspCaptchaSource
    )
    real = build_fssp_captcha_source(Settings(external_sources_mode="fake", fssp_source_mode="http"))
    assert isinstance(real, FsspCaptchaHttpSource)
    assert isinstance(
        build_fssp_captcha_source(Settings(external_sources_mode="http", fssp_source_mode="fake")), DevFsspCaptchaSource
    )


def test_unwrap_accepts_plain_json_and_jsonp():
    """С 10.2026 is.fssp.gov.ru отвечает обычным JSON, раньше — JSONP."""
    from app.sources.fssp import _unwrap_jsonp

    assert _unwrap_jsonp('{"data": "x"}') == {"data": "x"}
    assert _unwrap_jsonp('({"data": "y"});') == {"data": "y"}


@respx.mock
async def test_new_protocol_session_cookie_and_jpeg_captcha():
    """С 10.2026 (is.fssp.gov.ru): ответ — обычный JSON, капча — JPEG, code_id в
    разметке нет — капча привязана к куке connect.sid. Её и передаём с кодом."""
    jpeg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0fake-jpeg").decode()
    captcha_html = (
        f'<div id="captcha-popup"><form id="ncapcha"><img src="data:image/jpeg;base64,{jpeg_b64}" id="capchaVisual">'
        '<input name="code"></form></div>'
    )
    route = respx.get("https://is.fssp.gov.ru/ajax_search")
    route.side_effect = [
        httpx.Response(200, json={"data": captcha_html}, headers={"set-cookie": "connect.sid=s%3Aabc; Path=/"}),
        httpx.Response(200, json={"data": "<div>По вашему запросу ничего не найдено</div>"}),
    ]
    source = _http_source()
    subject = _SUBJECT

    challenge = await source.search(subject, region_code="05")
    assert challenge.code_id == "sid:s%3Aabc"
    assert challenge.captcha_png.startswith(b"\xff\xd8")

    outcome = await source.submit_code(code_id=challenge.code_id, code="12345", subject=subject, region_code="05")
    assert outcome.kind == "ok"
    second = route.calls[1].request
    assert "connect.sid=s%3Aabc" in second.headers.get("cookie", "")
    assert "code=12345" in str(second.url) and "code_id" not in str(second.url)


def test_parse_fssp_details_lists_active_and_ended_with_reason():
    """Подробности для карточки: и действующие, и оконченные производства —
    с номером, документом, суммами, отделом и основанием окончания."""
    from app.sources.fssp import parse_fssp_details

    html = (Path(__file__).parent / "fixtures" / "fssp_live_found.html").read_text(encoding="utf-8")
    details = parse_fssp_details(html)
    assert [d["status"] for d in details] == ["active", "ended"]
    active, ended = details
    assert active["number"].endswith("-ИП") and active["date"] == "16.07.2025"
    assert active["ended_at"] is None and active["end_reason"] is None
    assert active["items"][0]["amount"] == "3841.59"
    assert active["document"] and active["department"]
    assert ended["ended_at"] == "15.06.2023"
    assert ended["end_reason"] == "ст. 46 ч. 1 п. 3"
    assert ended["items"] == [{"subject": "Штраф ГИБДД", "amount": "500"}]
    # Решение по-прежнему — только по действующим.
    assert len(parse_fssp_result_html(html)) == len([i for i in active["items"]])
    assert parse_fssp_details("<div>ничего</div>") is None


def _live_row(subject_cell: str, pay_cell: str = "", ended: str = "") -> str:
    return (
        '<table class="list border table">'
        "<tr><th>Должник</th></tr>"
        '<tr><td>ТЕСТОВ</td><td>333333/25/05028-ИП от 29.08.2025</td><td>Постановление</td>'
        f"<td>{ended}</td><td>{pay_cell}</td><td>{subject_cell}</td><td>Тестовое РОСП</td><td>ТЕСТОВА</td></tr>"
        "</table>"
    )


def test_amount_without_currency_and_debt_rest_from_pay_button():
    """05.12.2026: сайт пишет «Исполнительский сбор: 265.07» без «руб.» —
    сумма терялась и долг считался нулевым. Остаток долга («Сумма долга» на
    сайте) — атрибут кнопки «Оплатить»."""
    html = _live_row(
        "Исполнительский сбор: 265.07",
        '<div class="pay-wrap"><a debt-rest="265.07" data-ip="333333/25/05028-IP" class="btn-pay"></a></div>',
    )
    assert [(p["subject"], p["amount"]) for p in parse_fssp_result_html(html)] == [("Исполнительский сбор", "265.07")]
    [detail] = parse_fssp_details(html)
    assert detail["items"] == [{"subject": "Исполнительский сбор", "amount": "265.07"}]
    assert detail["debt_rest"] == "265.07"


def test_subject_without_amount_takes_total_line():
    """Формат «предмет / Общая сумма задолженности: N руб.» — один предмет с
    суммой итога; «Сумма долга» — итог, а не отдельный предмет."""
    html = _live_row("Задолженность по кредитным платежам (кроме ипотеки)<br /><br />Общая сумма задолженности: 398193.67 руб.")
    assert [(p["subject"], p["amount"]) for p in parse_fssp_result_html(html)] == [
        ("Задолженность по кредитным платежам (кроме ипотеки)", "398193.67"),
    ]
    [detail] = parse_fssp_details(html)
    assert detail["debt_rest"] == "398193.67"

    html = _live_row("Исполнительский сбор<br />Сумма долга: 760.01 руб.<br /><br />Исполнительский сбор: 760.01 руб.")
    assert [(p["subject"], p["amount"]) for p in parse_fssp_result_html(html)] == [("Исполнительский сбор", "760.01")]


def test_ended_production_has_no_debt_rest():
    html = _live_row("Штраф ГИБДД: 500 руб.", ended="15.06.2023<br>ст. 47 ч. 1 п. 1")
    [detail] = parse_fssp_details(html)
    assert detail["status"] == "ended"
    assert detail["debt_rest"] is None
