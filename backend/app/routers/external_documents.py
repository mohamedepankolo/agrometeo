"""Documents récupérés automatiquement sur meteoburkina.bf (scraper, voir
backend/scripts/auto_scrape_meteoburkina.py). Les 8 types "parlables" (voir app/scraping/types.py)
produisent en plus un vrai `Bulletin` publié automatiquement, avec audio/vidéo en tâche de fond ;
les 6 types "rapport" restent uniquement consultables ici, sans audio/vidéo. Publication automatique
(décision produit) : pas de brouillon, pas de validation humaine -- un garde-fou automatique (voir
`app/scraping/guard.py`) écarte les entrées suspectes (ex. une entrée de test sur le site source)."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import diffusion, media_jobs, storage
from ..content_views import external_document_out
from ..db import get_db, new_session
from ..models import User, utcnow
from ..models_content import Bulletin, ContentStatus, ExternalDocument, ExternalDocumentStatus, MediaStatus, Partner
from ..rbac import require_permission
from ..scraping import guard
from ..scraping import types as bulletin_types
from ..scraping.errors import BulletinFormatError
from ..scraping.pdf_text import extract_text as extract_raw_text
from ..schemas_content import ExternalDocumentList, ExternalDocumentOut
from ..seed import get_setting
from .common import bulletin_display_label, find_duplicate_bulletin, get_or_404, parse_fr_date

router = APIRouter(prefix="/external-documents", tags=["Documents externes (scraper)"])


@router.get("/latest")
def latest_source_url(source_type: str = Query(...), _: User = Depends(require_permission("content:manage")),
                      db: Session = Depends(get_db)) -> str | None:
    """Dernier `source_url` connu pour un type -- pour que le script cron sache où arrêter de
    parcourir l'historique du site externe à chaque exécution (évite de reparcourir des centaines
    de pages à chaque passage)."""
    doc = db.scalar(select(ExternalDocument).where(ExternalDocument.source_type == source_type)
                    .order_by(ExternalDocument.created_at.desc()).limit(1))
    return doc.source_url if doc else None


@router.post("/ingest", response_model=ExternalDocumentOut, status_code=status.HTTP_201_CREATED)
def ingest_external_document(
    background: BackgroundTasks,
    source_type: str = Form(...),
    source_url: str = Form(...),
    title: str = Form(...),
    published_label: str | None = Form(default=None),
    partner_id: str | None = Form(default=None, description="Partenaire associé (voir GET /partners) -- pour un "
                                                             "bulletin \"spécifique\" partenaire (ex. RECLIM) déposé "
                                                             "localement sur le serveur ; absent = bulletin général, "
                                                             "comme pour le scraper web."),
    file: UploadFile = File(...),
    user: User = Depends(require_permission("content:manage")),
    db: Session = Depends(get_db),
):
    """Ingeste un document scrapé : dédoublonnage par `source_url` (409 si déjà connu, même mécanisme
    que `ForecastRun.source_file`), garde-fou anti-parasite, parsing selon `source_type`."""
    if source_type not in bulletin_types.TYPES:
        raise HTTPException(422, f"Type de document inconnu : {source_type!r}.")
    if partner_id and db.get(Partner, partner_id) is None:
        raise HTTPException(422, "Partenaire introuvable.")

    doc = ExternalDocument(source_type=source_type, source_url=source_url, title=title,
                          published_label=published_label, partner_id=partner_id, raw_text="",
                          status=ExternalDocumentStatus.new)
    db.add(doc)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce document a déjà été ingéré.") from None

    pdf_dir = storage.content_dir("external_documents", doc.id)
    pdf = storage.save_upload(file, pdf_dir, "document", "pdf")
    doc.pdf_path = storage.rel(pdf)
    doc.raw_text = extract_raw_text(pdf)

    reason = guard.is_suspect(title, doc.raw_text)
    if reason:
        doc.status, doc.status_detail = ExternalDocumentStatus.failed, reason
        db.commit()
        return external_document_out(doc)

    info = bulletin_types.TYPES[source_type]
    try:
        parsed = bulletin_types.get_parser(source_type).parse(pdf)
    except (BulletinFormatError, NotImplementedError) as exc:
        doc.status, doc.status_detail = ExternalDocumentStatus.failed, str(exc)
        db.commit()
        return external_document_out(doc)

    doc.parsed = parsed
    doc.issued_at = parse_fr_date(parsed.get("date_text")) or parse_fr_date(published_label)

    if info.speakable:
        # Même contenu déjà arrivé par un autre canal (scraper web, dossier local partagé sur
        # CITADEL, upload manuel au back-office) : on garde le bulletin existant plutôt que d'en
        # publier un doublon -- ce document reste tracé (texte/PDF conservés) mais pointe vers le
        # bulletin déjà là au lieu d'en créer un nouveau.
        duplicate = find_duplicate_bulletin(db, source_type, partner_id, doc.issued_at)
        if duplicate is not None:
            doc.promoted_bulletin_id = duplicate.id
            doc.status = ExternalDocumentStatus.promoted
            doc.status_detail = f"Doublon détecté : bulletin déjà existant ({duplicate.id}) conservé."
            db.commit()
            return external_document_out(doc)

        # `title` (texte brut scrapé sur la page) peut être un nom de fichier ou une URL selon le
        # type -- jamais utilisé comme titre affiché : à défaut de `date_text`, on retombe sur le
        # libellé du type + `published_label` (ex. "N°31", déjà lisible, voir ExternalDocument).
        # Pour un bulletin partenaire (ex. RECLIM), le libellé affiché est celui du partenaire, pas
        # le libellé générique du type réutilisé en interne (voir bulletin_display_label).
        label = bulletin_display_label(db, partner_id, info.label_fr)
        date_or_label = parsed.get("date_text") or published_label
        bulletin_title = f"{label} - {date_or_label}" if date_or_label else label
        bulletin = Bulletin(title=bulletin_title, bulletin_type=source_type, partner_id=partner_id,
                            pdf_path=doc.pdf_path, parsed=parsed, date_text=parsed.get("date_text"),
                            issued_at=doc.issued_at, media_status=MediaStatus.processing,
                            status=ContentStatus.published, published_at=utcnow(), created_by=user.id)
        db.add(bulletin)
        db.flush()
        doc.promoted_bulletin_id = bulletin.id
        doc.status = ExternalDocumentStatus.promoted
        db.commit()
        # Même diffusion qu'une publication manuelle au back-office (voir publish_bulletin) : push/
        # email/WhatsApp selon `diffusion.auto_broadcast`/`diffusion.channels` -- pas de SMS pour les
        # bulletins (réservé aux alertes, payant), ni manuellement ni ici. Déclenchée seulement une
        # fois la génération média terminée (voir `on_done` ci-dessous) : `bulletin.texts` (narration
        # en/mos) n'est rempli qu'à ce moment-là -- diffuser avant produirait un e-mail vide pour les
        # destinataires en anglais/mooré (`_bulletin_sections` retombe sur `content.texts[lang]` pour
        # ces langues, `publish_bulletin` l'évite en bloquant tant que `media_status == processing`,
        # mais cette route-ci publie et diffuse en une seule étape, sans ce délai).
        bulletin_id, user_id = bulletin.id, user.id
        on_done = None
        if bool((get_setting(db, "diffusion.auto_broadcast") or {}).get("bulletin")):
            def on_done(bulletin_id=bulletin_id, user_id=user_id) -> None:
                db2 = new_session()
                try:
                    row = diffusion.create_broadcast(db2, "bulletin", bulletin_id, user_id, "auto")
                    diffusion.run_broadcast(row.id)
                finally:
                    db2.close()
        background.add_task(media_jobs.run_bulletin_media, bulletin.id, on_done)
    else:
        db.commit()

    return external_document_out(doc)


@router.get("", response_model=ExternalDocumentList)
def list_external_documents(
    source_type: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """Documents scrapés, du plus récent au plus ancien. Public : seuls les documents `new`/`promoted`
    sont visibles (jamais `failed`, écartés par le garde-fou ou un parsing en échec)."""
    stmt = select(ExternalDocument).where(ExternalDocument.status != ExternalDocumentStatus.failed)
    if source_type:
        stmt = stmt.where(ExternalDocument.source_type == source_type)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(ExternalDocument.created_at.desc()).limit(limit).offset(offset)).all()
    return ExternalDocumentList(total=total, items=[external_document_out(d) for d in rows])


@router.get("/{doc_id}", response_model=ExternalDocumentOut)
def get_external_document(doc_id: str, db: Session = Depends(get_db)):
    doc = get_or_404(db, ExternalDocument, doc_id, "Document")
    if doc.status == ExternalDocumentStatus.failed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document introuvable.")
    return external_document_out(doc)
