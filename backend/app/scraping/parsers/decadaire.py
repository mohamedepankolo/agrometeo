"""Type "bulletin-agrometeologique-decadaire" : deux formats coexistent sous ce même type.

1. Format RECLIM interne (`module1/bulletin_parser.py` via `app.module1_bridge`), utilisé pour
   l'upload manuel au back-office -- essayé EN PREMIER ici, inchangé depuis l'origine du projet.
2. Format public de meteoburkina.bf (voir `decadaire_public.py`), utilisé par le scraper -- structure
   complètement différente (pas de sections "1. Le temps observé / 2. Prévisions valables"), essayé
   en repli si le format RECLIM n'est pas reconnu.

Le champ `parsed["format"]` ("reclim" ou "public") indique à `media_jobs.run_bulletin_media` quel
pipeline de génération média utiliser : le format RECLIM garde le pipeline riche existant qui extrait
les cartes directement du PDF (`module1_bridge.generate_bulletin_media`) ; le format public, qui n'a
pas la même disposition de cartes (bien plus de figures, mise en page différente), passe par le
pipeline générique (image fixe + narration texte), comme les 7 autres types parlables hors décadaire."""

from __future__ import annotations

from pathlib import Path

from ... import module1_bridge as bridge
from ..errors import BulletinFormatError
from . import decadaire_public


def parse(pdf_path: Path) -> dict:
    try:
        parsed = bridge.parse_bulletin_pdf(pdf_path)
        if not parsed["observed"] and not parsed["forecast"]:
            raise ValueError("sections vides")
    except Exception:  # noqa: BLE001 -- format RECLIM non reconnu, on tente le format public
        return decadaire_public.parse(pdf_path)

    # narration_fr gardé pour la cohérence de l'interface commune à tous les parseurs, mais pas
    # utilisé en pratique : ce format passe par le pipeline riche existant (voir docstring).
    parts = [parsed.get("observed") or "", parsed.get("forecast") or ""]
    return {**parsed, "narration_fr": " ".join(p for p in parts if p).strip(), "format": "reclim"}
