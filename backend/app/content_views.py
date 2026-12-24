"""Construction des réponses API à partir des lignes de base (URLs de médias, zones, prévention)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .models import User, utcnow
from .scraping import types as bulletin_types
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


def media_info(row, is_public: bool, staff: bool = False) -> MediaInfo:
    # Tant que le contenu n'est pas publié, GET /media/{path} exige une signature (ou le personnel
    # connecté) -- un lien signé se suffit à lui-même dans une balise <audio>/<video> sans exposer de
    # jeton d'accès dans l'URL (contrairement à l'ancien `?token=`, voir platform.get_media).
    url = storage.media_url if is_public else storage.signed_media_url
    files = {}
    for lang, f in (row.media or {}).items():
        files[lang] = MediaFiles(audio=url(f.get("audio")), video=url(f.get("video")))
    # `media_error` peut contenir un détail d'exception technique (ex. l'URL interne d'une API de
    # traduction) -- jamais sur une route publique, voir `status` (suffisant pour savoir où ça en est).
    return MediaInfo(status=row.media_status, error=row.media_error if staff else None, files=files)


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
    is_public = alert.status == ContentStatus.published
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
        # Exception : toujours publique même en brouillon (aperçu back-office sans auth, voir get_media).
        image_url=storage.media_url(alert.image_path),
        media=media_info(alert, is_public, staff),
        valid_until=alert.valid_until,
        created_at=alert.created_at,
        published_at=alert.published_at,
        source=source_citation(db),
        raw_text=alert.raw_text if staff else None,
        # Jamais sur une route publique : nom, identifiant et rôle de l'agent permettraient de le cibler.
        created_by=author_out(db, alert.created_by) if staff else None,
    )


def report_out(db: Session, r: Report) -> ReportOut:
    return ReportOut(
        id=r.id,
        type=r.type,
        severity=r.severity,
        commune=r.commune,
        latitude=r.latitude,
        longitude=r.longitude,
        description=r.description,
        # Jamais publics (voir get_media) : lien signé qui expire, lisible sans en-tête Authorization.
        photo_urls=[storage.signed_media_url(p) for p in (r.photos or [])],
        voice_note_url=storage.signed_media_url(r.voice_note_path),
        status=r.status,
        review_note=r.review_note,
        alert_id=r.alert_id,
        created_by=author_out(db, r.created_by_id),
        created_at=r.created_at,
    )


# Durée pendant laquelle un bulletin doit encore être présenté comme le bulletin "courant" après son
# émission -- seul le quotidien a une cadence assez régulière (deux éditions, 12h et 18h) pour que
# "valide jusqu'à la prochaine édition" se traduise simplement en 24h ; les autres types (décadaire,
# hebdomadaire, mensuel...) n'ont pas encore cette notion (valid_until reste null pour eux).
BULLETIN_VALIDITY: dict[str, timedelta] = {
    bulletin_types.DEFAULT_TYPE: timedelta(hours=24),  # bulletin-quotidien : 12h->12h prochain, 18h->18h prochain
}


def bulletin_out(db: Session, b: Bulletin, staff: bool = False) -> BulletinOut:
    partner_name = db.get(Partner, b.partner_id).name if b.partner_id else None
    is_public = b.status == ContentStatus.published
    pdf_url = storage.media_url(b.pdf_path) if is_public else storage.signed_media_url(b.pdf_path)
    validity = BULLETIN_VALIDITY.get(b.bulletin_type)
    valid_until = b.issued_at + validity if b.issued_at and validity else None
    return BulletinOut(
        id=b.id, title=b.title, bulletin_type=b.bulletin_type, partner_id=b.partner_id, partner_name=partner_name,
        date_text=b.date_text, issued_at=b.issued_at, status=b.status, parsed=b.parsed,
        texts=b.texts, pdf_url=pdf_url, media=media_info(b, is_public, staff), created_at=b.created_at,
        published_at=b.published_at, source=source_citation(db), valid_until=valid_until,
    )


def external_document_out(doc: ExternalDocument) -> ExternalDocumentOut:
    return ExternalDocumentOut(
        id=doc.id, source_type=doc.source_type, source_url=doc.source_url, title=doc.title,
        published_label=doc.published_label, issued_at=doc.issued_at,
        pdf_url=storage.media_url(doc.pdf_path), parsed=doc.parsed, partner_id=doc.partner_id,
        status=doc.status.value, promoted_bulletin_id=doc.promoted_bulletin_id, created_at=doc.created_at,
    )
