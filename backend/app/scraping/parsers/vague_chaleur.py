"""Type "bulletin-clima-sante" (meteoburkina.bf/produits/bulletin-clima-sante/) -- le bulletin
vague de chaleur et impact sur la santé (nom de slug trompeur, voir app/scraping/types.py). Format
vérifié sur 3 échantillons (mai 2026, avril 2025 x2) : titre "BULLETIN SUR LES VAGUES DE CHALEUR ET
IMPACT SUR LA SANTE", une date "DU ...", un texte de synthèse (zones de vigilance, risques), puis
un tableau de précautions standard ("NIVEAU DE VIGILANCE ...") identique à chaque bulletin --
exclu de la narration car ce n'est pas un contenu spécifique à ce bulletin."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_TITLE = re.compile(r"BULLETIN SUR LES VAGUES DE CHALEUR ET IMPACT SUR LA SANTE", re.IGNORECASE)
_DATE = re.compile(r"DU\s+[^\n]*?\d{4}")
_TABLE_START = re.compile(r"NIVEAU DE VIGILANCE", re.IGNORECASE)


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    title_m = _TITLE.search(raw_text)
    if not title_m:
        raise BulletinFormatError("Format inattendu pour un bulletin vague de chaleur : titre introuvable.")
    date_m = _DATE.search(raw_text, title_m.end())
    date_text = date_m.group(0).strip() if date_m else None

    tail = raw_text[date_m.end() if date_m else title_m.end():]
    table_m = _TABLE_START.search(tail)
    if not table_m:
        raise BulletinFormatError(
            "Format inattendu pour un bulletin vague de chaleur : tableau de précautions introuvable."
        )
    body = re.sub(r"\s+", " ", tail[:table_m.start()]).strip(" P\t\n")
    if not body:
        raise BulletinFormatError("Section reconnue mais vide : PDF probablement corrompu ou illisible.")

    narration_fr = (
        "Bulletin vague de chaleur et impact sur la santé"
        + (f", {date_text}" if date_text else "")
        + f". {body}"
    )
    return {"date_text": date_text, "body": body, "narration_fr": narration_fr}
