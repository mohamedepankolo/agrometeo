"""Type "bulletin-agrometeorologique-mensuel" (meteoburkina.bf/produits/bulletin-agrometeorologique-mensuel/)
-- "Situation pluviométrique", publié sous ce nom plutôt que celui du slug. Format vérifié sur 3
échantillons (situations au 31 octobre, 30 septembre et 31 août 2026) : titre "SITUATION
PLUVIOMETRIQUE", découpé en sections numérotées en chiffres romains ("I. Synthèse ...", "II.
Analyse comparative ...", etc., 3 ou 4 selon le mois), avec un bloc d'en-tête/pied de page
("Réf : ANAM/PAM/PR_11/BN_01/V00 ... (D3CA)") répété sur chaque page, filtré avant extraction."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_TITLE = re.compile(r"SITUATION PLUVIOM[EÉ]TRIQUE", re.IGNORECASE)
_PAGE_HEADER = re.compile(r"R[ée]f\s*:\s*ANAM/PAM/PR_11/BN_01/V\d+.*?l[’']Adaptation\s*\(D3CA\)\s*", re.DOTALL)
_SECTION = re.compile(r"^(I{1,4}V?)\.\s+(.+)$", re.MULTILINE)


def _sections(text: str) -> list[tuple[str, str, str]]:
    matches = list(_SECTION.finditer(text))
    out = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = re.sub(r"\s+", " ", text[m.end():end]).strip()
        out.append((m.group(1), m.group(2).strip(), body))
    return out


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    if not _TITLE.search(raw_text):
        raise BulletinFormatError("Format inattendu pour un bulletin agrométéo mensuel : titre introuvable.")
    # Remplacement par un saut de ligne (pas un espace) : voir le même choix dans
    # previsions_saisonnieres.py -- un en-tête collé à la ligne suivante empêcherait _SECTION
    # (ancré en début de ligne) de reconnaître un titre "I.", "II.", ... juste après.
    cleaned = _PAGE_HEADER.sub("\n", raw_text)
    sections = _sections(cleaned)
    if len(sections) < 2:
        raise BulletinFormatError(
            "Format inattendu pour un bulletin agrométéo mensuel : sections numérotées (I., II., ...) introuvables."
        )

    narration_fr = "Situation pluviométrique mensuelle. " + " ".join(
        f"{title}. {body}" for _, title, body in sections if body
    )
    return {
        "sections": [{"heading": title, "body": body} for _, title, body in sections],
        "narration_fr": narration_fr,
    }
