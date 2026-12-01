"""Type "bulletin-agrometeologique-decadaire" : réutilise tel quel le parseur déjà en production
pour ce format (`module1/bulletin_parser.py`, via `app.module1_bridge`) -- aucune nouvelle logique
de parsing ici, juste le branchement à la taxonomie partagée (voir `app/scraping/types.py`).

Rappel : ce type ne passe PAS par la génération audio/vidéo générique (voir
`module1/generate_generic_bulletin.py`) -- il garde le pipeline riche existant qui extrait les
cartes directement du PDF (`module1_bridge.generate_bulletin_media`), piloté par
`bulletin.bulletin_type` dans `media_jobs.run_bulletin_media`, pas par ce module."""

from __future__ import annotations

from pathlib import Path

from ... import module1_bridge as bridge
from ..errors import BulletinFormatError


def parse(pdf_path: Path) -> dict:
    try:
        parsed = bridge.parse_bulletin_pdf(pdf_path)
    except Exception as exc:  # noqa: BLE001 -- PDF illisible comme bulletin décadaire
        raise BulletinFormatError("Ce PDF n'a pas pu être lu comme un bulletin décadaire.") from exc
    if not parsed["observed"] and not parsed["forecast"]:
        raise BulletinFormatError("Aucune section « temps observé » ni « prévisions » reconnue dans ce PDF.")
    # narration_fr gardé pour la cohérence de l'interface commune à tous les parseurs, mais pas
    # utilisé en pratique : ce type passe par le pipeline riche existant (voir docstring).
    parts = [parsed.get("observed") or "", parsed.get("forecast") or ""]
    return {**parsed, "narration_fr": " ".join(p for p in parts if p).strip()}
