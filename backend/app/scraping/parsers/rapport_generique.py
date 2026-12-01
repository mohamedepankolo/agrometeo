"""Parseur générique pour les 6 types "rapport" (climat du Burkina Faso, état annuel du climat,
climat-santé, eau-énergie, climatique mensuel, suivi de la sécheresse) : ces documents sont longs et
statistiques, pas destinés à être lus à voix haute (pas de `narration_fr`, pas d'audio/vidéo -- voir
`app/scraping/types.py`, `speakable=False`). Pas de découpage en sections : juste le texte brut,
nettoyé, derrière un garde-fou minimal (document non vide)."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    body = re.sub(r"[ \t]+", " ", raw_text).strip()
    if len(body) < 50:
        raise BulletinFormatError("Texte extrait trop court : PDF probablement scanné/image, illisible.")
    return {"body": body}
