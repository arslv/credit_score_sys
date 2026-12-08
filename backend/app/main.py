from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text

from app.api.applications import router as applications_router
from app.api.audit import router as audit_router
from app.api.auth import router as auth_router
from app.api.clients import router as clients_router
from app.api.compliance import router as compliance_router
from app.api.contracts import router as contracts_router
from app.api.dashboard import router as dashboard_router
from app.api.employees import router as employees_router
from app.api.fedresurs import router as fedresurs_router
from app.api.person_checks import router as person_checks_router
from app.api.fssp import router as fssp_router
from app.api.imports import router as imports_router
from app.api.bki import router as bki_router
from app.api.manual_applications import router as manual_applications_router
from app.api.partner_webhooks import router as partner_webhooks_router
from app.api.references import router as references_router
from app.api.rulesets import router as rulesets_router
from app.api.settings import router as settings_router
from app.api.system import router as system_router
from app.config import get_settings
from app.db import get_engine, get_sessionmaker
from app.engine.schema import load_ruleset_from_yaml
from app.engine.versions import file_new_paths_vs_db, get_active_ruleset_version, load_config, sync_ruleset_from_file
from app.logging import configure_logging
from app.redis import get_redis
from app.registries.sync import is_registry_stale
from app.security.csrf import CsrfHeaderMiddleware
from app.security.body_limit import BodySizeLimitMiddleware
from app.startup_guard import assert_safe_for_environment
from app.storage.local import LocalDirectoryStorage

configure_logging()
assert_safe_for_environment(get_settings())
logger = structlog.get_logger()

_REGISTRIES = ("mvd_invalid_passports", "rosfinmon_sanctions")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    try:
        result = await sync_ruleset_from_file(get_sessionmaker(), settings.ruleset_path)
        logger.info("ruleset_startup_sync", result=result.value)
    except Exception:
        # БД может быть ещё не готова (миграции идут отдельным шагом compose-команды) —
        # не роняем старт приложения из-за этого, /health и pipeline всё равно
        # честно сообщат об отсутствии активного конфига.
        logger.exception("ruleset_startup_sync_failed")
    yield


app = FastAPI(title="DIALOG Scoring", lifespan=lifespan)

_CRM_PREFIX = "/api/v1/crm/"


# Запрос CRM отклонён — в лог причину (25.11.2026: CRM получала 422, а у нас
# в логах был только код). Только путь, код и что не так с полями — без
# значений (правило 7: там ФИО и паспорт).
@app.exception_handler(RequestValidationError)
async def _log_crm_validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith(_CRM_PREFIX):
        logger.warning(
            "partner_webhook_rejected", path=request.url.path, status_code=422,
            errors=[{"loc": ".".join(str(p) for p in e.get("loc", ())), "type": e.get("type")} for e in exc.errors()],
        )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(HTTPException)
async def _log_crm_http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith(_CRM_PREFIX) and exc.status_code >= 400:
        logger.warning(
            "partner_webhook_rejected", path=request.url.path, status_code=exc.status_code,
            detail=str(exc.detail)[:200],
        )
    return await http_exception_handler(request, exc)
# На уровне модуля, не в lifespan: ASGI-транспорт в тестах (httpx.ASGITransport)
# не шлёт lifespan-события вовсе, а само хранилище — дешёвый объект без I/O
# при создании (само чтение/запись — уже с диском, при вызове save/read).
app.state.storage = LocalDirectoryStorage(get_settings().storage_dir)

# Админка и API — один origin (T13, ваше уточнение): в dev Vite проксирует
# /api на этот сервис (frontend/vite.config.ts), в бою nginx отдаёт статику
# фронтенда и проксирует /api сюда же. Браузер никогда не видит два origin'а
# одновременно — CORS не нужен и намеренно не настроен (см. docs/deployment.md).
app.add_middleware(CsrfHeaderMiddleware)
# T21: лимит тела запроса — понятный 413 (то же значение, что в nginx).
app.add_middleware(BodySizeLimitMiddleware)

app.include_router(auth_router)
app.include_router(applications_router)
app.include_router(clients_router)
app.include_router(contracts_router)
app.include_router(references_router)
app.include_router(employees_router)
app.include_router(audit_router)
app.include_router(system_router)
app.include_router(compliance_router)
app.include_router(dashboard_router)
app.include_router(rulesets_router)
app.include_router(settings_router)
app.include_router(imports_router)
app.include_router(fssp_router)
app.include_router(fedresurs_router)
app.include_router(person_checks_router)
app.include_router(bki_router)
app.include_router(manual_applications_router)
app.include_router(partner_webhooks_router)


@app.get("/health")
async def health(response: Response) -> dict:
    """Помимо БД/Redis — свежесть локальных реестров и совпадение активного
    конфига правил с файлом на диске (T08). Ни то, ни другое не роняет сервис
    само по себе (устаревший реестр — не автоотказ, расхождение конфига — не
    повод падать, раз в БД уже есть рабочая версия), но должно быть видно
    снаружи без захода в базу: реальный алерт (почта/чат/пейджинг) настраивается
    мониторингом, который опрашивает этот эндпоинт и реагирует на status != "ok" —
    самих учётных данных для такого канала в проекте пока нет."""
    checks = {"database": "error", "redis": "error"}
    healthy = True

    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        healthy = False
        logger.error("health_check_failed", component="database")

    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception:
        healthy = False
        logger.error("health_check_failed", component="redis")

    registries: dict[str, str] = {r: "unknown" for r in _REGISTRIES}
    ruleset_info: dict = {"active_version": None, "matches_file": None}
    degraded = False

    if healthy:  # без БД ни то, ни другое всё равно не проверить
        try:
            settings = get_settings()
            session_factory = get_sessionmaker()
            async with session_factory() as session:
                ruleset_row = await get_active_ruleset_version(session)
                if ruleset_row is not None:
                    try:
                        file_config = load_ruleset_from_yaml(settings.ruleset_path)
                        ruleset_info["matches_file"] = not await file_new_paths_vs_db(session, file_config)
                    except Exception:
                        ruleset_info["matches_file"] = False

            if ruleset_row is not None:
                ruleset_info["active_version"] = ruleset_row.version
                if not ruleset_info["matches_file"]:
                    degraded = True
                    logger.warning("ruleset_mismatch", active_version=ruleset_row.version)

                max_staleness_days = load_config(ruleset_row).sources.registries.max_staleness_days
                for registry in _REGISTRIES:
                    stale = await is_registry_stale(
                        session_factory, registry=registry, max_staleness_days=max_staleness_days
                    )
                    registries[registry] = "stale" if stale else "ok"
                    if stale:
                        degraded = True
                        logger.warning("registry_stale", registry=registry)
            else:
                degraded = True
        except Exception:
            logger.error("health_check_failed", component="ruleset_or_registries")

    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        overall = "unavailable"
    elif degraded:
        overall = "degraded"
    else:
        overall = "ok"

    return {"status": overall, "checks": checks, "registries": registries, "ruleset": ruleset_info}
