"""Fabrique pour les parseurs de types "parlables" pas encore écrits (voir
`app/scraping/types.py`, `NOT_YET_IMPLEMENTED`) : un PDF échantillon n'a pas encore été analysé
pour ce type, donc pas de règles d'extraction fiables. `parse()` échoue explicitement plutôt que de
deviner une structure -- l'appelant (scraper ou `POST /bulletins`) traite ça comme un échec normal
(document stocké en `failed`/422 selon le cas), pas un crash."""

from __future__ import annotations

from pathlib import Path


def pending(label: str):
    def parse(pdf_path: Path) -> dict:
        raise NotImplementedError(
            f"Parseur pour « {label} » pas encore écrit (aucun PDF échantillon de ce type n'a "
            "encore été analysé). À faire : télécharger 2-3 exemples réels et écrire les règles "
            "d'extraction, comme pour bulletin-quotidien."
        )

    return parse
