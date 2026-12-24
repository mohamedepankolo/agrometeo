from __future__ import annotations

from datetime import date as _date
from datetime import datetime, timedelta
from pathlib import Path
from typing import TypeVar

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import User
from ..models_content import Bulletin, ContentStatus, Partner
from ..rbac import has_permission
from ..scraping.types import equivalent_types

T = TypeVar("T")

_MONTHS = {"janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7,
           "août": 8, "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12, "decembre": 12}


def safe_filename(name: str) -> str:
    """Isole le nom de fichier (sans répertoire), utilisé pour les noms fournis par l'utilisateur
    (ex. `filename` de `POST /observations/ingest` et `POST /forecasts/ingest`) avant de les
    joindre à un dossier d'arrivée configuré : ces dossiers ne contiennent que des fichiers à
    plat (jamais de sous-dossiers), donc un nom contenant `..`, `/` ou un chemin absolu ne désigne
    jamais un fichier légitime -- `Path(name).name` neutralise ces cas en gardant seulement le nom
    final (ex. `/etc/passwd` -> `passwd`, `../../x` -> `x`), sans rien changer pour les noms plats
    normaux déjà utilisés en pratique."""
    return Path(name).name


def get_or_404(db: Session, model: type[T], obj_id: str, label: str = "Ressource") -> T:
    obj = db.get(model, obj_id)
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{label} introuvable.")
    return obj


def find_duplicate_bulletin(db: Session, bulletin_type: str, partner_id: str | None, issued_at: datetime | None,
                            exclude_id: str | None = None) -> Bulletin | None:
    """Bulletin déjà existant pour le même type (ou type équivalent, voir
    scraping.types.EQUIVALENT_TYPE_GROUPS)/partenaire/date -- même contenu arrivé par un autre canal
    (scraper web, dossier local partagé sur CITADEL, upload manuel au back-office). Comparaison sur
    `issued_at` (date réellement extraite), pas sur `date_text` (texte brut, dont le format diffère
    entre les parseurs d'un même groupe équivalent). `None` si `issued_at` est vide (pas de clé
    fiable pour comparer) ou si aucun doublon trouvé."""
    if not issued_at:
        return None
    stmt = select(Bulletin).where(Bulletin.bulletin_type.in_(equivalent_types(bulletin_type)),
                                  Bulletin.partner_id == partner_id, Bulletin.issued_at == issued_at)
    if exclude_id:
        stmt = stmt.where(Bulletin.id != exclude_id)
    return db.scalar(stmt.order_by(Bulletin.created_at).limit(1))


def bulletin_display_label(db: Session, partner_id: str | None, type_label_fr: str) -> str:
    """Libellé utilisé pour le titre d'un bulletin (et donc pour les notifications push/e-mail/
    WhatsApp, voir messages.py qui affiche `content.title`) : le nom du partenaire pour un bulletin
    "spécifique" (ex. "Bulletin spécifique RECLIM"), sinon le libellé générique du type. Un bulletin
    partenaire réutilise en interne le pipeline/type "bulletin-agrometeologique-decadaire" (voir
    scraping/types.py), mais son libellé générique ("Bulletin agrométéo décadaire") n'a aucun sens
    pour l'utilisateur final, qui doit voir qu'il s'agit d'un bulletin RECLIM."""
    if partner_id:
        partner = db.get(Partner, partner_id)
        if partner is not None:
            return f"Bulletin spécifique {partner.name}"
    return type_label_fr


def status_filter(user: User | None, wanted: str) -> ContentStatus | None:
    """Statut à filtrer pour une liste. Le public ne voit que le publié ; le personnel peut demander
    les brouillons, annulés ou archivés, ou `all` (None = pas de filtre)."""
    if wanted == "published":
        return ContentStatus.published
    if not has_permission(user, "content:manage"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Seuls les contenus publiés sont accessibles sans droits de gestion.")
    return None if wanted == "all" else ContentStatus(wanted)


def require_visible(user: User | None, content_status: ContentStatus) -> None:
    """Un contenu non publié est invisible (404, pas 403) pour qui n'a pas les droits de gestion."""
    if content_status != ContentStatus.published and not has_permission(user, "content:manage"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ressource introuvable.")


def day_range(iso_date: str) -> tuple[datetime, datetime]:
    """'AAAA-MM-JJ' -> bornes [début, fin) du jour (datetime naïfs), pour filtrer une colonne
    DateTime sur une journée entière. Lève 422 si le format est invalide."""
    try:
        day = _date.fromisoformat(iso_date)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Date invalide (attendu AAAA-MM-JJ).") from None
    start = datetime(day.year, day.month, day.day)
    return start, start + timedelta(days=1)


def parse_fr_date(text: str | None) -> datetime | None:
    """'17 Septembre 2026 à 12 h' -> datetime (UTC naïf), ou None si le format n'est pas reconnu."""
    import re

    if not text:
        return None
    # [^\W\d_] (plutôt qu'une liste de lettres accentuées) pour couvrir aussi les mois en
    # MAJUSCULES ("16 AOÛT 2026") : une classe de caractères explicite ne listait que les
    # minuscules accentuées, ratant par ex. le "Û" de "AOÛT" (bug trouvé sur des bulletins
    # hebdomadaires scrapés, dont le date_text est entièrement en capitales).
    m = re.search(r"(\d{1,2})(?:er)?\s+([^\W\d_]+)\s+(\d{4})(?:\s*[àa]\s*(\d{1,2}))?", text)
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    try:
        return datetime(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)), int(m.group(4) or 0))
    except ValueError:
        return None
