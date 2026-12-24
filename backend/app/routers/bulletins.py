"""Bulletins agrométéorologiques (Module IA, F1.1 à F1.4) : import du PDF, audios et vidéos, publication."""

from __future__ import annotations

import shutil
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import diffusion, media_jobs, messages, storage
from ..content_views import bulletin_out
from ..db import get_db
from ..models import User, utcnow
from ..models_content import Bulletin, ContentStatus, MediaStatus, Partner
from ..rbac import get_optional_user, has_permission, require_permission
from ..scraping import types as bulletin_types
from ..scraping.errors import BulletinFormatError
from ..schemas_content import BroadcastOut, BulletinList, BulletinOut, BulletinTypeOut, BulletinUpdate, ShareKit
from ..seed import get_setting
from .common import (bulletin_display_label, day_range, find_duplicate_bulletin, get_or_404, parse_fr_date,
                     require_visible, status_filter)

router = APIRouter(prefix="/bulletins", tags=["Bulletins"])


@router.get("/types", response_model=list[BulletinTypeOut])
def list_bulletin_types():
    """Types utilisables pour `bulletin_type` sur `POST /bulletins` (dropdown "type" du back-office) ;
    défaut : `bulletin-quotidien`. Les autres types de la taxonomie partagée (voir
    `app/scraping/types.py`) existent côté scraper mais ne sont pas encore proposés ici."""
    return [BulletinTypeOut(slug=slug, label_fr=bulletin_types.TYPES[slug].label_fr)
            for slug in bulletin_types.MANUAL_TYPES]


@router.get("", response_model=BulletinList)
def list_bulletins(
    status_: Literal["published", "draft", "archived", "all"] = Query(default="published", alias="status"),
    date: str | None = Query(default=None, description="AAAA-MM-JJ : uniquement le bulletin émis ce jour-là "
                                                        "(retrouver un bulletin d'un jour passé sans parcourir toute la liste)"),
    partner_id: str | None = Query(default=None, description="Uniquement les bulletins \"spécifiques\" de ce "
                                                              "partenaire (voir GET /partners) ; absent = tous "
                                                              "les bulletins, généraux et spécifiques confondus."),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    """Bulletins, du plus récent au plus ancien. Sans droits de gestion : uniquement les bulletins publiés."""
    wanted = status_filter(user, status_)
    stmt = select(Bulletin)
    if wanted:
        stmt = stmt.where(Bulletin.status == wanted)
    if date:
        start, end = day_range(date)
        stmt = stmt.where(Bulletin.issued_at >= start, Bulletin.issued_at < end)
    if partner_id:
        stmt = stmt.where(Bulletin.partner_id == partner_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    # Un bulletin sans date de contenu extraite (`issued_at` NULL, échec du parseur) ne doit jamais
    # dépasser un bulletin correctement daté sous prétexte qu'il a été chargé plus récemment --
    # trié par date de chargement (`created_at`) seulement entre bulletins non datés entre eux.
    rows = db.scalars(stmt.order_by(Bulletin.issued_at.is_(None), Bulletin.issued_at.desc(),
                                    Bulletin.created_at.desc()).limit(limit).offset(offset)).all()
    staff = has_permission(user, "content:manage")
    return BulletinList(total=total, items=[bulletin_out(db, b, staff) for b in rows])


@router.get("/latest", response_model=BulletinOut)
def latest_bulletin(user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)):
    """Dernier bulletin publié (écran d'accueil de l'application)."""
    b = db.scalar(select(Bulletin).where(Bulletin.status == ContentStatus.published)
                  .order_by(Bulletin.issued_at.is_(None), Bulletin.issued_at.desc(),
                            Bulletin.created_at.desc()).limit(1))
    if b is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucun bulletin publié.")
    return bulletin_out(db, b, has_permission(user, "content:manage"))


@router.get("/{bulletin_id}", response_model=BulletinOut)
def get_bulletin(bulletin_id: str, user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)):
    """Détail d'un bulletin : sections du texte, texte lu par langue, PDF, liens des audios et vidéos."""
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    require_visible(user, b.status)
    return bulletin_out(db, b, has_permission(user, "content:manage"))


@router.post("", response_model=BulletinOut, status_code=status.HTTP_201_CREATED)
def import_bulletin(background: BackgroundTasks, file: UploadFile = File(description="Bulletin PDF de l'ANAM"),
                    bulletin_type: str = Form(default=bulletin_types.DEFAULT_TYPE,
                                              description="Type du bulletin (voir GET /bulletins/types) ; "
                                                          "par défaut \"bulletin-quotidien\""),
                    partner_id: str | None = Form(default=None,
                                                  description="Partenaire associé (voir GET /partners) ; "
                                                              "absent = bulletin général, sans partenaire"),
                    user: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Importe un bulletin PDF : vérifie que son contenu correspond au `bulletin_type` choisi (sinon 422),
    extrait le texte, puis génère en arrière-plan les 3 audios et 3 vidéos (1 à 3 minutes : relire le
    bulletin jusqu'à `media.status` = `ready`). Le bulletin reste en brouillon jusqu'à `POST /bulletins/{id}/publish`."""
    if bulletin_type not in bulletin_types.MANUAL_TYPES:
        raise HTTPException(422, f"Type de bulletin inconnu ou pas encore pris en charge ici : {bulletin_type!r} "
                                 f"(voir GET /bulletins/types).")
    if partner_id and db.get(Partner, partner_id) is None:
        raise HTTPException(422, "Partenaire introuvable.")

    bulletin = Bulletin(title="Bulletin agrométéorologique", bulletin_type=bulletin_type,
                        partner_id=partner_id, created_by=user.id)
    db.add(bulletin)
    db.flush()
    pdf_dir = storage.content_dir("bulletins", bulletin.id)
    try:
        pdf = storage.save_upload(file, pdf_dir, "bulletin", "pdf")
        parsed = bulletin_types.get_parser(bulletin_type).parse(pdf)
    except HTTPException:
        db.rollback()
        shutil.rmtree(pdf_dir, ignore_errors=True)
        raise
    except (BulletinFormatError, NotImplementedError) as exc:
        db.rollback()
        shutil.rmtree(pdf_dir, ignore_errors=True)
        raise HTTPException(422, str(exc)) from None
    except Exception:  # noqa: BLE001
        db.rollback()
        shutil.rmtree(pdf_dir, ignore_errors=True)
        raise HTTPException(422, "Ce PDF n'a pas pu être lu.") from None

    bulletin.pdf_path = storage.rel(pdf)
    bulletin.parsed = parsed
    bulletin.date_text = parsed.get("date_text")
    bulletin.issued_at = parse_fr_date(parsed.get("date_text"))

    # Même contenu déjà arrivé par un autre canal (scraper web, dossier local partagé sur CITADEL) :
    # on refuse l'import plutôt que de publier un doublon.
    duplicate = find_duplicate_bulletin(db, bulletin_type, partner_id, bulletin.issued_at, exclude_id=bulletin.id)
    if duplicate is not None:
        db.rollback()
        shutil.rmtree(pdf_dir, ignore_errors=True)
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Un bulletin existe déjà pour ce type et cette date ({bulletin.date_text}) : "
                            f"id={duplicate.id}.")

    # Même convention que external_documents.ingest_external_document : le libellé du type plutôt
    # qu'un intitulé générique toujours "agrométéorologique", faux pour les 7 autres types manuels ;
    # le nom du partenaire plutôt que le libellé du type pour un bulletin "spécifique" (voir
    # bulletin_display_label).
    info = bulletin_types.TYPES[bulletin_type]
    label = bulletin_display_label(db, partner_id, info.label_fr)
    bulletin.title = f"{label} - {parsed['date_text']}" if parsed.get("date_text") else label
    bulletin.media_status = MediaStatus.processing
    db.commit()
    background.add_task(media_jobs.run_bulletin_media, bulletin.id)
    return bulletin_out(db, bulletin, staff=True)


@router.patch("/{bulletin_id}", response_model=BulletinOut)
def update_bulletin(bulletin_id: str, body: BulletinUpdate, _: User = Depends(require_permission("content:manage")),
                    db: Session = Depends(get_db)):
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    fields = body.model_dump(exclude_unset=True)
    if fields.get("bulletin_type") is not None and fields["bulletin_type"] not in bulletin_types.MANUAL_TYPES:
        raise HTTPException(422, f"Type de bulletin inconnu ou pas encore pris en charge ici : "
                                 f"{fields['bulletin_type']!r} (voir GET /bulletins/types).")
    for field, value in fields.items():
        setattr(b, field, value)
    db.commit()
    return bulletin_out(db, b, staff=True)


@router.post("/{bulletin_id}/media", response_model=BulletinOut, status_code=status.HTTP_202_ACCEPTED)
def regenerate_media(bulletin_id: str, background: BackgroundTasks, _: User = Depends(require_permission("content:manage")),
                     db: Session = Depends(get_db)):
    """Relance la génération des audios et vidéos (après un échec, ou si les services de traduction ont évolué)."""
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    if b.media_status == MediaStatus.processing:
        raise HTTPException(status.HTTP_409_CONFLICT, "Une génération est déjà en cours.")
    b.media_status, b.media_error = MediaStatus.processing, None
    db.commit()
    background.add_task(media_jobs.run_bulletin_media, b.id)
    return bulletin_out(db, b, staff=True)


@router.post("/{bulletin_id}/publish", response_model=BulletinOut)
def publish_bulletin(
    bulletin_id: str,
    background: BackgroundTasks,
    broadcast: bool | None = Query(default=None, description="Diffuser tout de suite ; par défaut : paramètre `diffusion.auto_broadcast`"),
    user: User = Depends(require_permission("content:publish")),
    db: Session = Depends(get_db),
):
    """Publie le bulletin (visible dans l'application) et, selon le paramètre, le diffuse."""
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    if b.status == ContentStatus.published:
        raise HTTPException(status.HTTP_409_CONFLICT, "Bulletin déjà publié.")
    if b.media_status == MediaStatus.processing:
        raise HTTPException(status.HTTP_409_CONFLICT, "La génération des audios/vidéos est en cours : attendez qu'elle se termine.")
    b.status, b.published_at = ContentStatus.published, utcnow()
    db.commit()
    if broadcast is None:
        broadcast = bool((get_setting(db, "diffusion.auto_broadcast") or {}).get("bulletin"))
    if broadcast:
        row = diffusion.create_broadcast(db, "bulletin", b.id, user.id, "auto")
        background.add_task(diffusion.run_broadcast, row.id)
    return bulletin_out(db, b, staff=True)


@router.post("/{bulletin_id}/unpublish", response_model=BulletinOut)
def unpublish_bulletin(bulletin_id: str, _: User = Depends(require_permission("content:publish")), db: Session = Depends(get_db)):
    """Retire le bulletin de l'application (archivé)."""
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    if b.status != ContentStatus.published:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce bulletin n'est pas publié.")
    b.status = ContentStatus.archived
    db.commit()
    return bulletin_out(db, b, staff=True)


@router.post("/{bulletin_id}/broadcast", response_model=BroadcastOut, status_code=status.HTTP_202_ACCEPTED)
def broadcast_bulletin(bulletin_id: str, background: BackgroundTasks, user: User = Depends(require_permission("content:publish")),
                       db: Session = Depends(get_db)):
    """(Re)diffuse manuellement un bulletin publié. Suivi : `GET /backoffice/broadcasts/{id}`."""
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    if b.status != ContentStatus.published:
        raise HTTPException(status.HTTP_409_CONFLICT, "Seul un bulletin publié peut être diffusé.")
    row = diffusion.create_broadcast(db, "bulletin", b.id, user.id, "manual")
    background.add_task(diffusion.run_broadcast, row.id)
    return row


@router.get("/{bulletin_id}/share-kit", response_model=ShareKit)
def share_kit(bulletin_id: str, _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Texte formaté pour WhatsApp et liens des médias : bouton de diffusion manuelle du back-office."""
    return messages.share_kit(db, "bulletin", get_or_404(db, Bulletin, bulletin_id, "Bulletin"))


@router.delete("/{bulletin_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_bulletin(bulletin_id: str, _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Supprime un bulletin non publié (et ses fichiers)."""
    b = get_or_404(db, Bulletin, bulletin_id, "Bulletin")
    if b.status == ContentStatus.published:
        raise HTTPException(status.HTTP_409_CONFLICT, "Dépubliez d'abord le bulletin.")
    shutil.rmtree(storage.content_dir("bulletins", b.id), ignore_errors=True)
    db.delete(b)
    db.commit()
