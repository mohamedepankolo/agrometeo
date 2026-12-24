"""Signalements : un utilisateur CONNECTÉ décrit un événement vu sur le terrain (≠ `Alert`, message
officiel émis par Météo Burkina, voir `routers/alerts.py`). Jamais public -- visible seulement par son
auteur et par le personnel (`content:manage`), qui peut le vérifier et, le cas échéant, en tirer une
alerte officielle (`POST /alerts` avec `source_report_id`).

Le format (champs, fichiers) suit exactement ce qu'envoie l'app mobile -- voir
lib/services/report_service.dart et lib/models/report.dart dans le dépôt mobile."""

from __future__ import annotations

import shutil
from datetime import timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import services, storage
from ..content_views import report_out
from ..db import get_db
from ..models import User, utcnow
from ..models_content import Alert, Report, ReportEventType, ReportSeverity, ReportStatus
from ..rbac import has_permission, require_permission
from ..schemas_content import ReportList, ReportOut, ReportReview
from .common import get_or_404

router = APIRouter(prefix="/reports", tags=["Signalements"])

_ALLOWED_TRANSITIONS = {
    ReportStatus.nouveau: {ReportStatus.en_cours, ReportStatus.valide, ReportStatus.rejete},
    ReportStatus.en_cours: {ReportStatus.valide, ReportStatus.rejete},
}
_MAX_PER_HOUR = 10
_MAX_PHOTOS = 3


@router.get("", response_model=ReportList)
def list_reports(
    status_: ReportStatus | None = Query(default=None, alias="status"),
    mine: bool = Query(default=False, description="Ignoré si vous n'avez pas les droits de gestion "
                                                   "(vous ne voyez de toute façon que les vôtres)"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("reports:create")),
    db: Session = Depends(get_db),
):
    """Signalements, les plus récents d'abord. Sans `content:manage` : uniquement les vôtres, quel
    que soit `mine`."""
    stmt = select(Report)
    if mine or not has_permission(user, "content:manage"):
        stmt = stmt.where(Report.created_by_id == user.id)
    if status_:
        stmt = stmt.where(Report.status == status_)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(Report.created_at.desc()).limit(limit).offset(offset)).all()
    return ReportList(total=total, items=[report_out(db, r) for r in rows])


@router.get("/{report_id}", response_model=ReportOut)
def get_report(report_id: str, user: User = Depends(require_permission("reports:create")), db: Session = Depends(get_db)):
    r = get_or_404(db, Report, report_id, "Signalement")
    if r.created_by_id != user.id and not has_permission(user, "content:manage"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Signalement introuvable.")
    return report_out(db, r)


@router.post("", response_model=ReportOut, status_code=status.HTTP_201_CREATED)
def create_report(
    type: ReportEventType = Form(),
    severity: ReportSeverity = Form(),
    commune: str = Form(min_length=1, max_length=100),
    description: str = Form(default="", max_length=500),
    latitude: float | None = Form(default=None, ge=-90, le=90),
    longitude: float | None = Form(default=None, ge=-180, le=180),
    photos: list[UploadFile] = File(default=[], alias="photos[]", description="0 à 3 photos (JPEG/PNG, 5 Mo max chacune)"),
    voice_note: UploadFile | None = File(default=None, description="Message vocal (M4A/AAC/MP3, 2 Mo max)"),
    user: User = Depends(require_permission("reports:create")),
    db: Session = Depends(get_db),
):
    """Crée un signalement en un seul envoi (multipart), comme l'app mobile. `photos` et `voice_note`
    sont facultatifs ; `PUT /reports/{id}/photo` permet d'ajouter une photo supplémentaire après coup
    (jusqu'à 3 au total)."""
    if (latitude is None) != (longitude is None):
        raise HTTPException(422, "latitude et longitude doivent être fournies ensemble.")
    photos = [p for p in photos if p.filename]
    if len(photos) > _MAX_PHOTOS:
        raise HTTPException(422, f"Maximum {_MAX_PHOTOS} photos par signalement.")

    one_hour_ago = utcnow() - timedelta(hours=1)
    recent = db.scalar(select(func.count()).select_from(Report)
                       .where(Report.created_by_id == user.id, Report.created_at > one_hour_ago))
    if recent >= _MAX_PER_HOUR:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            "Trop de signalements envoyés récemment, réessayez dans un instant.")

    r = Report(type=type, severity=severity, commune=commune.strip(), description=description.strip(),
              latitude=latitude, longitude=longitude, created_by_id=user.id, status=ReportStatus.nouveau)
    db.add(r)
    db.flush()
    report_dir = storage.content_dir("reports", r.id)
    try:
        photo_paths = [storage.rel(storage.save_upload(p, report_dir, f"photo{i}", "image", max_mb=5, strip_exif=True))
                       for i, p in enumerate(photos)]
        voice_path = (storage.rel(storage.save_upload(voice_note, report_dir, "voice_note", "audio", max_mb=2))
                     if voice_note is not None and voice_note.filename else None)
    except HTTPException:
        db.rollback()
        shutil.rmtree(report_dir, ignore_errors=True)
        raise
    r.photos, r.voice_note_path = photo_paths, voice_path
    db.commit()
    services.notify_staff_new_report(db, r)
    return report_out(db, r)


@router.put("/{report_id}/photo", response_model=ReportOut)
def upload_photo(report_id: str, file: UploadFile = File(description="Photo du terrain (JPEG ou PNG, 5 Mo max)"),
                 user: User = Depends(require_permission("reports:create")), db: Session = Depends(get_db)):
    """Ajoute une photo supplémentaire (jusqu'à 3 au total pour le signalement)."""
    r = get_or_404(db, Report, report_id, "Signalement")
    is_author, is_staff = r.created_by_id == user.id, has_permission(user, "content:manage")
    if not is_author and not is_staff:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Signalement introuvable.")
    if is_author and not is_staff and r.status != ReportStatus.nouveau:
        raise HTTPException(status.HTTP_409_CONFLICT, "La photo ne peut être ajoutée que tant que le "
                                                       "signalement est « nouveau ».")
    existing = r.photos or []
    if len(existing) >= _MAX_PHOTOS:
        raise HTTPException(422, f"Maximum {_MAX_PHOTOS} photos par signalement.")
    dest = storage.save_upload(file, storage.content_dir("reports", r.id), f"photo{len(existing)}", "image",
                               max_mb=5, strip_exif=True)
    r.photos = [*existing, storage.rel(dest)]
    db.commit()
    return report_out(db, r)


@router.post("/{report_id}/review", response_model=ReportOut)
def review_report(report_id: str, body: ReportReview, user: User = Depends(require_permission("content:manage")),
                  db: Session = Depends(get_db)):
    """Prise en charge (`en_cours`), vérifié (`valide`) ou non retenu (`rejete`). `alert_id` (facultatif) lie
    le signalement à l'alerte émise à partir de lui (voir `POST /alerts` avec `source_report_id`)."""
    r = get_or_404(db, Report, report_id, "Signalement")
    new_status = ReportStatus(body.status)
    if new_status not in _ALLOWED_TRANSITIONS.get(r.status, set()):
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce signalement a déjà été traité.")
    if body.alert_id:
        get_or_404(db, Alert, body.alert_id, "Alerte")
        r.alert_id = body.alert_id
    r.status, r.review_note = new_status, body.review_note
    r.reviewed_by_id, r.reviewed_at = user.id, utcnow()
    db.commit()

    if new_status in (ReportStatus.valide, ReportStatus.rejete):
        author = db.get(User, r.created_by_id)
        if author:
            if new_status == ReportStatus.valide and r.alert_id:
                message = "Merci, votre signalement a été vérifié par Météo Burkina. Une alerte a été émise."
            elif new_status == ReportStatus.valide:
                message = "Merci, votre signalement a été vérifié par Météo Burkina."
            else:
                note = f" Motif : {body.review_note}" if body.review_note else ""
                message = f"Votre signalement n'a pas été retenu.{note}"
            services.notify_report_author(author, message)
    return report_out(db, r)


@router.delete("/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report(report_id: str, user: User = Depends(require_permission("reports:create")), db: Session = Depends(get_db)):
    r = get_or_404(db, Report, report_id, "Signalement")
    is_author, is_staff = r.created_by_id == user.id, has_permission(user, "content:manage")
    if not is_author and not is_staff:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Signalement introuvable.")
    if is_author and not is_staff and r.status != ReportStatus.nouveau:
        raise HTTPException(status.HTTP_409_CONFLICT, "Seul un signalement « nouveau » peut être "
                                                       "supprimé par son auteur.")
    shutil.rmtree(storage.content_dir("reports", r.id), ignore_errors=True)
    db.delete(r)
    db.commit()
