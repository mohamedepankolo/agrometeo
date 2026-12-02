"""Signalements : un utilisateur CONNECTÉ décrit un événement vu sur le terrain (≠ `Alert`, message
officiel émis par Météo Burkina, voir `routers/alerts.py`). Jamais public -- visible seulement par son
auteur et par le personnel (`content:manage`), qui peut le vérifier et, le cas échéant, en tirer une
alerte officielle (`POST /alerts` avec `source_report_id`)."""

from __future__ import annotations

import shutil
from datetime import timedelta

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import services, storage
from ..content_views import report_out
from ..db import get_db
from ..models import User, utcnow
from ..models_content import Alert, AlertType, Report, ReportStatus, Zone
from ..rbac import has_permission, require_permission
from ..schemas_content import ReportCreate, ReportList, ReportOut, ReportReview
from .common import get_or_404

router = APIRouter(prefix="/reports", tags=["Signalements"])

_ALLOWED_TRANSITIONS = {
    ReportStatus.nouveau: {ReportStatus.en_cours, ReportStatus.valide, ReportStatus.rejete},
    ReportStatus.en_cours: {ReportStatus.valide, ReportStatus.rejete},
}
_MAX_PER_HOUR = 10


def _naive_utc(dt):
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def _validate_report(db: Session, body: ReportCreate) -> None:
    if not body.event_type_id and not (body.event_label and len(body.event_label.strip()) >= 3):
        raise HTTPException(422, "Indiquez un type d'événement, ou une description d'au moins 3 "
                                 "caractères si « Autre ».")
    if body.event_type_id:
        t = get_or_404(db, AlertType, body.event_type_id, "Type d'événement")
        if not t.active:
            raise HTTPException(422, "Ce type d'événement est désactivé.")
    if body.zone_id:
        get_or_404(db, Zone, body.zone_id, "Zone")
    if not (body.zone_id or body.location_text or (body.latitude is not None and body.longitude is not None)):
        raise HTTPException(422, "Indiquez un lieu : zone, texte libre, ou latitude + longitude.")
    observed_at = _naive_utc(body.observed_at)
    now = utcnow()
    if observed_at > now + timedelta(minutes=5):
        raise HTTPException(422, "La date d'observation ne peut pas être dans le futur.")
    if observed_at < now - timedelta(days=7):
        raise HTTPException(422, "La date d'observation est trop ancienne (maximum 7 jours).")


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
def create_report(body: ReportCreate, user: User = Depends(require_permission("reports:create")), db: Session = Depends(get_db)):
    """Crée un signalement (`status = nouveau`). La photo éventuelle s'ajoute ensuite via
    `PUT /reports/{id}/photo`."""
    _validate_report(db, body)
    one_hour_ago = utcnow() - timedelta(hours=1)
    recent = db.scalar(select(func.count()).select_from(Report)
                       .where(Report.created_by_id == user.id, Report.created_at > one_hour_ago))
    if recent >= _MAX_PER_HOUR:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            "Trop de signalements envoyés récemment, réessayez dans un instant.")
    r = Report(event_type_id=body.event_type_id, event_label=body.event_label,
              description=body.description.strip(), zone_id=body.zone_id, location_text=body.location_text,
              latitude=body.latitude, longitude=body.longitude, observed_at=_naive_utc(body.observed_at),
              created_by_id=user.id, status=ReportStatus.nouveau)
    db.add(r)
    db.commit()
    return report_out(db, r)


@router.put("/{report_id}/photo", response_model=ReportOut)
def upload_photo(report_id: str, file: UploadFile = File(description="Photo du terrain (JPEG ou PNG, 5 Mo max)"),
                 user: User = Depends(require_permission("reports:create")), db: Session = Depends(get_db)):
    r = get_or_404(db, Report, report_id, "Signalement")
    is_author, is_staff = r.created_by_id == user.id, has_permission(user, "content:manage")
    if not is_author and not is_staff:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Signalement introuvable.")
    if is_author and not is_staff and r.status != ReportStatus.nouveau:
        raise HTTPException(status.HTTP_409_CONFLICT, "La photo ne peut être changée que tant que le "
                                                       "signalement est « nouveau ».")
    dest = storage.save_upload(file, storage.content_dir("reports", r.id), "photo", "image", max_mb=5, strip_exif=True)
    r.photo_path = storage.rel(dest)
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
