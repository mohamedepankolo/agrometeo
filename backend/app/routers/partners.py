"""Partenaires associés aux bulletins (ex. Reclim) -- gérés par la collègue au back-office, qui
choisit ensuite un partenaire (ou "Général", aucun) à l'import d'un bulletin (`POST /bulletins`).

Un partenaire peut aussi se voir attribuer des zones (parmi celles existantes, `GET /zones`) --
plusieurs partenaires peuvent couvrir la même zone, aucune contrainte d'exclusivité (voir
`PartnerZone`)."""

from __future__ import annotations

import shutil

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import storage
from ..db import get_db
from ..models import User
from ..models_content import Partner, PartnerZone, Zone
from ..rbac import require_permission
from ..schemas_content import PartnerOut, PartnerUpdate, ZoneOut
from .common import get_or_404

router = APIRouter(prefix="/partners", tags=["Partenaires"])


def _zones_of(db: Session, partner_id: str) -> list[ZoneOut]:
    zone_ids = db.scalars(select(PartnerZone.zone_id).where(PartnerZone.partner_id == partner_id)).all()
    if not zone_ids:
        return []
    zones = db.scalars(select(Zone).where(Zone.id.in_(zone_ids)).order_by(Zone.name)).all()
    return [ZoneOut.model_validate(z) for z in zones]


def _out(db: Session, p: Partner) -> PartnerOut:
    return PartnerOut(id=p.id, name=p.name, logo_url=storage.media_url(p.logo_path),
                      description=p.description, zones=_zones_of(db, p.id), created_at=p.created_at)


def _check_zone_ids_exist(db: Session, zone_ids: list[str]) -> None:
    found = set(db.scalars(select(Zone.id).where(Zone.id.in_(zone_ids))).all())
    missing = set(zone_ids) - found
    if missing:
        raise HTTPException(422, f"Zone(s) introuvable(s) : {', '.join(sorted(missing))}.")


@router.get("", response_model=list[PartnerOut])
def list_partners(db: Session = Depends(get_db)):
    """Partenaires existants (public : affiché dans le dropdown "partenaire" à l'import d'un bulletin,
    et potentiellement dans l'application pour filtrer les bulletins par partenaire)."""
    return [_out(db, p) for p in db.scalars(select(Partner).order_by(Partner.name)).all()]


@router.post("", response_model=PartnerOut, status_code=status.HTTP_201_CREATED)
def create_partner(name: str = Form(min_length=1, max_length=120),
                   description: str | None = Form(default=None),
                   zone_ids: list[str] = Form(default=[]),
                   logo: UploadFile | None = File(default=None),
                   _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Crée un partenaire. Seul `name` est obligatoire ; `logo`, `description` et `zone_ids`
    (zones attribuées, parmi celles de `GET /zones`) sont facultatifs."""
    if db.scalar(select(Partner).where(Partner.name == name)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Un partenaire avec ce nom existe déjà.")
    zone_ids = [z for z in zone_ids if z]
    if zone_ids:
        _check_zone_ids_exist(db, zone_ids)
    partner = Partner(name=name, description=description)
    db.add(partner)
    db.flush()
    if logo is not None:
        path = storage.save_upload(logo, storage.content_dir("partners", partner.id), "logo", "image")
        partner.logo_path = storage.rel(path)
    for zone_id in zone_ids:
        db.add(PartnerZone(partner_id=partner.id, zone_id=zone_id))
    db.commit()
    return _out(db, partner)


@router.patch("/{partner_id}", response_model=PartnerOut)
def update_partner(partner_id: str, body: PartnerUpdate, _: User = Depends(require_permission("content:manage")),
                   db: Session = Depends(get_db)):
    p = get_or_404(db, Partner, partner_id, "Partenaire")
    fields = body.model_dump(exclude_unset=True, exclude={"zone_ids"})
    for field, value in fields.items():
        setattr(p, field, value)
    if body.zone_ids is not None:
        if body.zone_ids:
            _check_zone_ids_exist(db, body.zone_ids)
        db.execute(delete(PartnerZone).where(PartnerZone.partner_id == partner_id))
        for zone_id in body.zone_ids:
            db.add(PartnerZone(partner_id=partner_id, zone_id=zone_id))
    db.commit()
    return _out(db, p)


@router.put("/{partner_id}/logo", response_model=PartnerOut)
def update_partner_logo(partner_id: str, logo: UploadFile = File(description="Logo du partenaire (JPEG ou PNG)"),
                        _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Envoie (ou remplace) le logo d'un partenaire existant. Route dédiée, multipart : `PATCH /partners/{id}`
    reste en JSON (name, description, zone_ids) et ne peut pas porter de fichier."""
    p = get_or_404(db, Partner, partner_id, "Partenaire")
    path = storage.save_upload(logo, storage.content_dir("partners", p.id), "logo", "image")
    p.logo_path = storage.rel(path)
    db.commit()
    return _out(db, p)


@router.delete("/{partner_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_partner(partner_id: str, _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Supprime un partenaire ; les bulletins déjà associés repassent à "Général" (partner_id -> null)."""
    p = get_or_404(db, Partner, partner_id, "Partenaire")
    shutil.rmtree(storage.content_dir("partners", p.id), ignore_errors=True)
    db.delete(p)
    db.commit()
