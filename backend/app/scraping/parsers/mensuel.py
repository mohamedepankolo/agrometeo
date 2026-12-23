"""Type "bulletin-mensuel" (meteoburkina.bf/produits/bulletin-mensuel/) -- le bulletin météo mensuel
(catégorie Météo, à ne pas confondre avec "bulletin-agrometeorologique-mensuel", voir
app/scraping/types.py). Format vérifié sur 2 échantillons (30 septembre et 18 août 2026) : titre
"BULLETIN METEOROLOGIQUE MENSUEL", une date "DU ... 20XX", un court texte de synthèse suivi d'une
liste à puces "Informations clés :", avant le pied de page ANAM."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_TITLE = re.compile(r"BULLETIN M[EÉ]T[EÉ]OROLOGIQUE MENSUEL", re.IGNORECASE)
_DATE = re.compile(r"DU\s+\d{1,2}(?:er)?\s+[A-Za-zéûôÉ]+\s+\d{4}")
_FOOTER = re.compile(r"Agence Nationale de la M[ée]t[ée]orologie,\s*01\s*BP.*", re.DOTALL)


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    title_m = _TITLE.search(raw_text)
    if not title_m:
        raise BulletinFormatError("Format inattendu pour un bulletin mensuel : titre introuvable.")
    date_m = _DATE.search(raw_text, title_m.end())
    date_text = date_m.group(0).strip() if date_m else None

    tail = raw_text[date_m.end() if date_m else title_m.end():]
    footer_m = _FOOTER.search(tail)
    body = re.sub(r"\s+", " ", tail[:footer_m.start()] if footer_m else tail).strip()
    if not body:
        raise BulletinFormatError("Section reconnue mais vide : PDF probablement corrompu ou illisible.")

    narration_fr = "Bulletin météorologique mensuel" + (f", {date_text}" if date_text else "") + f". {body}"
    return {"date_text": date_text, "body": body, "narration_fr": narration_fr}
