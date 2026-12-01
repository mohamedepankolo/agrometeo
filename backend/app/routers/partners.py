"""Partenaires associés aux bulletins (ex. Reclim) -- gérés par la collègue au back-office, qui
choisit ensuite un partenaire (ou "Général", aucun) à l'import d'un bulletin (`POST /bulletins`)."""

from __future__ import annotations

import shutil

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage
from ..db import get_db
from ..models import User
from ..models_content import Partner
from ..rbac import require_permission
from ..schemas_content import PartnerOut, PartnerUpdate
from .common import get_or_404

router = APIRouter(prefix="/partners", tags=["Partenaires"])


def _out(p: Partner) -> PartnerOut:
    return PartnerOut(id=p.id, name=p.name, logo_url=storage.media_url(p.logo_path),
                      description=p.description, created_at=p.created_at)


@router.get("", response_model=list[PartnerOut])
def list_partners(db: Session = Depends(get_db)):
    """Partenaires existants (public : affiché dans le dropdown "partenaire" à l'import d'un bulletin,
    et potentiellement dans l'application pour filtrer les bulletins par partenaire)."""
    return [_out(p) for p in db.scalars(select(Partner).order_by(Partner.name)).all()]


@router.post("", response_model=PartnerOut, status_code=status.HTTP_201_CREATED)
def create_partner(name: str = Form(min_length=1, max_length=120),
                   description: str | None = Form(default=None),
                   logo: UploadFile | None = File(default=None),
                   _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Crée un partenaire. Seul `name` est obligatoire ; `logo` et `description` sont facultatifs."""
    if db.scalar(select(Partner).where(Partner.name == name)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Un partenaire avec ce nom existe déjà.")
    partner = Partner(name=name, description=description)
    db.add(partner)
    db.flush()
    if logo is not None:
        path = storage.save_upload(logo, storage.content_dir("partners", partner.id), "logo", "image")
        partner.logo_path = storage.rel(path)
    db.commit()
    return _out(partner)


@router.patch("/{partner_id}", response_model=PartnerOut)
def update_partner(partner_id: str, body: PartnerUpdate, _: User = Depends(require_permission("content:manage")),
                   db: Session = Depends(get_db)):
    p = get_or_404(db, Partner, partner_id, "Partenaire")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(p, field, value)
    db.commit()
    return _out(p)


@router.delete("/{partner_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_partner(partner_id: str, _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Supprime un partenaire ; les bulletins déjà associés repassent à "Général" (partner_id -> null)."""
    p = get_or_404(db, Partner, partner_id, "Partenaire")
    shutil.rmtree(storage.content_dir("partners", p.id), ignore_errors=True)
    db.delete(p)
    db.commit()
