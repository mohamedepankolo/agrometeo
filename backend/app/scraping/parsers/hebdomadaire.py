"""Type "bulletin-hebdomadaire" (meteoburkina.bf/produits/bulletin-hebdomadaire/). Format vérifié
sur 3 échantillons (semaines du 05, 12 et 19 octobre 2026) : une section "1. Situation
météorologique du ... au ..." (semaine écoulée, observé) suivie de "2. Perspectives pour la
période allant du ... au ..." (semaine à venir, prévision). Le PDF a une mise en page à encadrés
("Figure N : ...") qui s'intercale dans le flux de texte ; ces lignes sont filtrées avant de
construire la narration."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text

_OBSERVED_HEADING = re.compile(r"Situation m[ée]t[ée]orologique du[^\n]*(?:\n[^\n]*)?")
_FORECAST_HEADING = re.compile(r"Perspectives pour la p[ée]riode[^\n]*(?:\n[^\n]*)?")
_FIGURE_LINE = re.compile(r"^\s*Figure\s+\d+\s*:.*$|^\s*\d{4}\.\s*$", re.MULTILINE)
_TITLE_DATE = re.compile(r"Du\s+\d{1,2}\s+AU\s+\d{1,2}\s+[A-ZÉÛÔ]+\s+\d{4}", re.IGNORECASE)


def _clean(text: str) -> str:
    text = _FIGURE_LINE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse(pdf_path: Path) -> dict:
    raw_text = extract_text(pdf_path)
    observed_m = _OBSERVED_HEADING.search(raw_text)
    forecast_m = _FORECAST_HEADING.search(raw_text)
    if not observed_m or not forecast_m:
        raise BulletinFormatError(
            "Format inattendu pour un bulletin hebdomadaire : sections « situation météorologique » "
            "et/ou « perspectives » introuvables."
        )
    date_m = _TITLE_DATE.search(raw_text)
    date_text = date_m.group(0).strip() if date_m else None

    observed = _clean(raw_text[observed_m.end():forecast_m.start()])
    forecast = _clean(raw_text[forecast_m.end():])
    if not observed or not forecast:
        raise BulletinFormatError("Sections reconnues mais vides : PDF probablement corrompu ou illisible.")

    narration_fr = (
        "Bulletin météorologique hebdomadaire"
        + (f", {date_text}" if date_text else "")
        + f". Situation de la semaine écoulée : {observed} Perspectives : {forecast}"
    )
    return {"date_text": date_text, "observed": observed, "forecast": forecast, "narration_fr": narration_fr}
