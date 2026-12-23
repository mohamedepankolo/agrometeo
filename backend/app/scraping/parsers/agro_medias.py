"""Type "bulletin-agrometeo-pour-les-medias" (meteoburkina.bf/produits/bulletin-agrometeo-pour-les-medias/)
-- bulletin agrométéo décadaire "Médias-Agriculteurs". Format vérifié sur 3 échantillons (N°29,
N°31, N°32) : page 1 présente les perspectives agrométéorologiques de la décade en texte qui
s'enroule autour d'un encadré (figure d'évapotranspiration), ce qui rend l'ordre de lecture du
texte extrait peu fiable (colonnes mélangées) -- ce parseur n'essaie donc PAS de reconstruire cette
partie. La page 2, "Avis et Conseils agrométéorologiques", est en revanche en texte simple sur une
seule colonne : c'est elle qui sert de narration, avec la période de validité (extraite de l'en-tête
"N° XX, valable du ... / période du ...") en préambule."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_HEADER = re.compile(r"N\s*°?\s*\d+[,.]?\s*(?:[Vv]alable du|p[ée]riode du)\s+([^\n]+)")
_CONSEILS_HEADING = re.compile(r"Avis et Conseils agrom[ée]t[ée]orologiques", re.IGNORECASE)
_FOOTER = re.compile(r"https?://|Bulletin Agrom[ée]t[ée]orologique D[ée]cadaire", re.IGNORECASE)


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    header_m = _HEADER.search(raw_text)
    periode = re.sub(r"\s+", " ", header_m.group(1)).strip(" .") if header_m else None
    # `periode` ("01 au 10 décembre 2026") sert aussi de `date_text` : pas de date unique par nature
    # (voir docstring), mais `routers.common.parse_fr_date` y retrouve quand même la date de fin de
    # décade ("10 décembre 2026") -- sans ça `issued_at` resterait NULL et ce bulletin se classerait
    # par date de chargement plutôt que de contenu (voir GET /bulletins et /bulletins/latest).
    date_text = periode

    conseils_m = _CONSEILS_HEADING.search(raw_text)
    if not conseils_m:
        raise BulletinFormatError(
            "Format inattendu pour un bulletin agrométéo médias : section « avis et conseils » introuvable."
        )
    tail = raw_text[conseils_m.end():]
    footer_m = _FOOTER.search(tail)
    conseils = re.sub(r"\s+", " ", (tail[:footer_m.start()] if footer_m else tail)).strip()
    conseils = re.sub(r"\s*•\s*", " ; ", conseils).strip(" ;")
    if not conseils:
        raise BulletinFormatError("Section reconnue mais vide : PDF probablement corrompu ou illisible.")

    narration_fr = (
        "Bulletin agrométéorologique décadaire pour les médias et agriculteurs"
        + (f", {periode}" if periode else "")
        + f". Avis et conseils : {conseils}"
    )
    return {"periode": periode, "date_text": date_text, "conseils": conseils, "narration_fr": narration_fr}
