"""Type "bulletin-de-previsions-saisonnieres" (meteoburkina.bf/produits/bulletin-de-previsions-saisonnieres/).
Le site publie sous ce type DEUX formats bien différents : (1) le bulletin général "PREVISIONS
SAISONNIERES DES PARAMETRES AGROCLIMATIQUES", découpé en sections numérotées en chiffres romains
("I. Prévision des cumuls pluviométriques", "II. ...", etc.) -- celui que ce parseur gère ; et (2)
des "communiqués" régionaux courts (une page de couverture par région, ex. SIRBA, TANNOUNYAN,
quasiment sans texte, probablement une infographie/carte) qui n'ont pas cette structure et sont
rejetés (BulletinFormatError) plutôt que mal interprétés."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_TITLE = re.compile(r"PR[EÉ]VISIONS SAISONNI[EÈ]RES", re.IGNORECASE)
_PAGE_HEADER = re.compile(r"R[ée]f\s*:\s*ANAM/PAM/PR_11/BN_01/V\d+.*?\(Mise\s+[àa]\s+jour[^)]*\)\s*", re.DOTALL)
_FIGURE_LINE = re.compile(r"^\s*Figure\s+\d+\s*:?.*$", re.MULTILINE)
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
        raise BulletinFormatError(
            "Format inattendu pour un bulletin de prévisions saisonnières : titre introuvable."
        )
    # Remplacement par un saut de ligne (pas un espace) : l'en-tête répété précède parfois
    # immédiatement un titre de section "I.", "II.", ... sur la ligne suivante -- un simple
    # espace fusionnerait les deux lignes et empêcherait _SECTION (ancré en début de ligne) de
    # reconnaître ce titre.
    cleaned = _FIGURE_LINE.sub(" ", _PAGE_HEADER.sub("\n", raw_text))
    sections = _sections(cleaned)
    if len(sections) < 2:
        raise BulletinFormatError(
            "Format inattendu pour un bulletin de prévisions saisonnières : sections numérotées (I., II., ...) "
            "introuvables (probablement un communiqué régional sans cette structure, pas encore géré)."
        )

    narration_fr = "Prévisions saisonnières des caractéristiques agroclimatiques. " + " ".join(
        f"{title}. {body}" for _, title, body in sections if body
    )
    return {
        "sections": [{"heading": title, "body": body} for _, title, body in sections],
        "narration_fr": narration_fr,
    }
