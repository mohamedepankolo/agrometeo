"""Construction des réponses API à partir des lignes de base (URLs de médias, zones, prévention)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .models import User, utcnow
from .models_content import (
    Alert,
    AlertType,
    AlertZone,
    Bulletin,
    ContentStatus,
    ExternalDocument,
    Partner,
    PreventionMessage,
    Report,
    Zone,
)
from .schemas_content import (
    AlertOut,
    AlertTypeOut,
    AuthorOut,
    BulletinOut,
    ExternalDocumentOut,
    MediaFiles,
    MediaInfo,
    PreventionOut,
    ReportOut,
    ZoneOut,
)
from .seed import get_setting


def author_out(db: Session, user_id: str | None) -> AuthorOut | None:
    if not user_id:
        return None
    user = db.get(User, user_id)
    return AuthorOut.model_validate(user) if user else None


def source_citation(db: Session) -> str:
    return get_setting(db, "platform.source_citation")


def media_info(row) -> MediaInfo:
    files = {}
    for lang, f in (row.media or {}).items():
        files[lang] = MediaFiles(audio=storage.media_url(f.get("audio")), video=storage.media_url(f.get("video")))
    return MediaInfo(status=row.media_status, error=row.media_error, files=files)


def alert_is_active(alert: Alert, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return alert.status == ContentStatus.published and (alert.valid_until is None or alert.valid_until > now)


def alert_zones(db: Session, alert_id: str) -> list[Zone]:
    return list(db.scalars(select(Zone).join(AlertZone, AlertZone.zone_id == Zone.id)
                           .where(AlertZone.alert_id == alert_id).order_by(Zone.name)))


def prevention_for(db: Session, alert_type_id: str) -> list[PreventionMessage]:
    return list(db.scalars(select(PreventionMessage).where(PreventionMessage.alert_type_id == alert_type_id,
                                                           PreventionMessage.active.is_(True))))


def alert_out(db: Session, alert: Alert, staff: bool = False) -> AlertOut:
    return AlertOut(
        id=alert.id,
        type=AlertTypeOut.model_validate(db.get(AlertType, alert.alert_type_id)),
        level=alert.level,
        title=alert.title,
        status=alert.status,
        is_active=alert_is_active(alert),
        zones=[ZoneOut.model_validate(z) for z in alert_zones(db, alert.id)],
        parsed=alert.parsed,
        texts=alert.texts,
        prevention=[PreventionOut.model_validate(p) for p in prevention_for(db, alert.alert_type_id)],
        image_url=storage.media_url(alert.image_path),
        media=media_info(alert),
        valid_until=alert.valid_until,
        created_at=alert.created_at,
        published_at=alert.published_at,
        source=source_citation(db),
        raw_text=alert.raw_text if staff else None,
        created_by=author_out(db, alert.created_by),
    )


def report_out(db: Session, r: Report) -> ReportOut:
    return ReportOut(
        id=r.id,
        event_type=AlertTypeOut.model_validate(db.get(AlertType, r.event_type_id)) if r.event_type_id else None,
        event_label=r.event_label,
        description=r.description,
        zone=ZoneOut.model_validate(db.get(Zone, r.zone_id)) if r.zone_id else None,
        location_text=r.location_text,
        latitude=r.latitude,
        longitude=r.longitude,
        observed_at=r.observed_at,
        photo_url=storage.media_url(r.photo_path),
        status=r.status,
        review_note=r.review_note,
        alert_id=r.alert_id,
        created_by=author_out(db, r.created_by_id),
        created_at=r.created_at,
    )


def bulletin_out(db: Session, b: Bulletin) -> BulletinOut:
    partner_name = db.get(Partner, b.partner_id).name if b.partner_id else None
    return BulletinOut(
        id=b.id, title=b.title, bulletin_type=b.bulletin_type, partner_id=b.partner_id, partner_name=partner_name,
        date_text=b.date_text, issued_at=b.issued_at, status=b.status, parsed=b.parsed,
        texts=b.texts, pdf_url=storage.media_url(b.pdf_path), media=media_info(b), created_at=b.created_at,
        published_at=b.published_at, source=source_citation(db),
    )


def external_document_out(doc: ExternalDocument) -> ExternalDocumentOut:
    return ExternalDocumentOut(
        id=doc.id, source_type=doc.source_type, source_url=doc.source_url, title=doc.title,
        published_label=doc.published_label, issued_at=doc.issued_at,
        pdf_url=storage.media_url(doc.pdf_path), parsed=doc.parsed, partner_id=doc.partner_id,
        status=doc.status.value, promoted_bulletin_id=doc.promoted_bulletin_id, created_at=doc.created_at,
    )
