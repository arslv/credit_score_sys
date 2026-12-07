"""Рейтинг клиента по данным заявки из БД: дата рождения и прописка — из
последнего распознавания паспорта (или анкеты CRM), анкета — из последнего
снимка «Рассмотреть». Один расчёт для карточки (app/api/applications.py) и
для решения (нужен ли поручитель, app/engine/stage_b_pipeline.py) — чтобы они
не разошлись. Сам расчёт — чистая функция app/engine/client_rating.py."""

from datetime import date

from sqlalchemy import select

from app.engine.client_rating import ClientRating, compute_client_rating
from app.engine.pipeline import unwrap_ocr_fields
from app.engine.schema import ClientRatingConfig
from app.models import Application, ExternalSnapshot, OcrResult


async def rating_for_application(session, application: Application, config: ClientRatingConfig) -> ClientRating:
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

    return compute_client_rating(
        config, birth_date=birth_date, as_of=as_of, registration_address=address, stage_b=stage_b,
        financed_amount=application.requested_amount if stage_b else None,
    )
