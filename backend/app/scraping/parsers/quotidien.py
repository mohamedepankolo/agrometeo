"""Type "bulletin-quotidien" (meteoburkina.bf/produits/bulletin-quotidien/). Format vérifié sur
l'échantillon du 23 novembre 2026 : une section "Le temps des dernières 24 heures" (observé) suivie
de "Prévisions valables jusqu'à ... heures" (prévision), pas de section conseils, se termine par le
bloc de coordonnées de l'ANAM. À reconfirmer sur d'autres dates avant de le considérer définitif.

Ne pas élargir _OBSERVED_HEADING pour accepter la formulation RECLIM ("Le temps observé au cours des
dernières 24 heures") : ce intitulé est aussi celui du format RECLIM "Bulletin Spécifique" (même
échantillon que DECADAIRE_PDF dans les tests), qui lui a en plus une section 3 "Avis et conseils" --
les deux formats partagent ce libellé de section, donc le distinguer dessus casserait le garde-fou
qui rejette un PDF décadaire envoyé comme quotidien (voir test_bulletin_wrong_type_for_content_is_rejected).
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
_FOOTER = re.compile(r"Agence Nationale de la M[eé]t[eé]orologie.*", re.DOTALL)
_DATE = re.compile(r"\d{1,2}\s+[A-Za-zéûô]+\s+\d{4}\s*(?:[àa]\s*\d{1,2}\s*heures?)?")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    observed_m = _OBSERVED_HEADING.search(raw_text)
    forecast_m = _FORECAST_HEADING.search(raw_text)
    if not observed_m or not forecast_m:
        raise BulletinFormatError(
            "Format inattendu pour un bulletin quotidien : sections « temps des dernières 24 "
            "heures » et/ou « prévisions » introuvables."
        )
    date_m = _DATE.search(raw_text)
    date_text = date_m.group(0).strip() if date_m else None

    observed = _clean(raw_text[observed_m.end():forecast_m.start()])
    tail = raw_text[forecast_m.end():]
    footer_m = _FOOTER.search(tail)
    forecast = _clean(tail[:footer_m.start()] if footer_m else tail)
    if not observed or not forecast:
        raise BulletinFormatError("Sections reconnues mais vides : PDF probablement corrompu ou illisible.")

    narration_fr = (
        "Bulletin météorologique du Burkina Faso"
        + (f", {date_text}" if date_text else "")
        + f". Temps des dernières 24 heures : {observed} Prévisions : {forecast}"
    )
    return {"date_text": date_text, "observed": observed, "forecast": forecast, "narration_fr": narration_fr}
