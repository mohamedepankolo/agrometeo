"""Type "bulletin-quotidien" (meteoburkina.bf/produits/bulletin-quotidien/, + dépôt local CITADEL
/home/data/bulletin/ANAM/bulletin_quotidien/). Deux variantes vérifiées, déposées par l'ANAM à deux
horaires le même jour (réf. ANAM/PAM/PR_02/... -- voir _REF_CODE) :
- édition de 12h (BN_01) : section "Le temps des dernières 24 heures" (observé) PUIS "Prévisions
  valables jusqu'à ... heures" (prévision).
- édition de 18h (BN_02) : PAS de section observé, uniquement "Prévisions valables jusqu'à ...
  heures" -- un vrai bulletin différent (prévision du soir), pas un doublon du 12h ; traité comme un
  2e bulletin du jour, décision produit confirmée le 2026-12-23 (l'accueil de l'app bascule
  simplement sur le plus récent des deux, cf. `GET /bulletins/latest`).
Pas de section conseils dans les deux cas, se termine par le bloc de coordonnées de l'ANAM.

Ne pas élargir _OBSERVED_HEADING pour accepter la formulation RECLIM ("Le temps observé au cours des
dernières 24 heures") : ce intitulé est aussi celui du format RECLIM "Bulletin Spécifique" (même
échantillon que DECADAIRE_PDF dans les tests), qui lui a en plus une section 3 "Avis et conseils".
Comme l'observé est maintenant optionnel (édition 18h), c'est le code de référence ANAM
(_REF_CODE, "PR_02" pour le quotidien, "PR_12" pour le "Bulletin Spécifique" RECLIM/décadaire) qui
garde le garde-fou contre un PDF décadaire envoyé comme quotidien
(voir test_bulletin_wrong_type_for_content_is_rejected) -- sans lui, le RECLIM_PDF de test serait
accepté à tort puisqu'il contient aussi un "Prévisions valables...".
Un bulletin "Bulletin Spécifique RECLIM" (réf. ANAM/PAM/PR_12/BN_01) doit être chargé avec
`bulletin_type=bulletin-agrometeologique-decadaire` (pipeline riche, module1/bulletin_parser.py, déjà
conçu pour ce format), pas `bulletin-quotidien`."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_OBSERVED_HEADING = re.compile(r"Le temps des derni[eè]res 24 heures", re.IGNORECASE)
_FORECAST_HEADING = re.compile(r"Pr[eé]visions valables[^\n]*", re.IGNORECASE)
_REF_CODE = re.compile(r"PR_02/BN_0\d")
_FOOTER = re.compile(r"Agence Nationale de la M[eé]t[eé]orologie.*", re.DOTALL)
_DATE = re.compile(r"\d{1,2}(?:er)?\s+[A-Za-zéûô]+\s+\d{4}\s*(?:[àa]\s*\d{1,2}\s*heures?)?")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    forecast_m = _FORECAST_HEADING.search(raw_text)
    if not forecast_m or not _REF_CODE.search(raw_text):
        raise BulletinFormatError(
            "Format inattendu pour un bulletin quotidien : section « prévisions » et/ou code de "
            "référence ANAM (PR_02) introuvables."
        )
    date_m = _DATE.search(raw_text)
    date_text = date_m.group(0).strip() if date_m else None

    observed_m = _OBSERVED_HEADING.search(raw_text)
    observed = _clean(raw_text[observed_m.end():forecast_m.start()]) if observed_m else ""

    tail = raw_text[forecast_m.end():]
    footer_m = _FOOTER.search(tail)
    forecast = _clean(tail[:footer_m.start()] if footer_m else tail)
    if not forecast:
        raise BulletinFormatError("Section « prévisions » reconnue mais vide : PDF probablement corrompu ou illisible.")

    narration_fr = (
        "Bulletin météorologique du Burkina Faso"
        + (f", {date_text}" if date_text else "")
        + (f". Temps des dernières 24 heures : {observed}" if observed else "")
        + f" Prévisions : {forecast}"
    )
    return {"date_text": date_text, "observed": observed, "forecast": forecast, "narration_fr": narration_fr}
