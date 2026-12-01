"""Garde-fou automatique appliqué par le scraper avant publication (pas de validation humaine,
voir le plan) -- répond au cas observé sur meteoburkina.bf d'une entrée de test parasite
("test bug") dans la liste des bulletins décadaires."""

from __future__ import annotations

_MIN_RAW_TEXT_LEN = 50


def is_suspect(title: str, raw_text: str) -> str | None:
    """Renvoie la raison si le document doit être écarté (`status=failed`, jamais publié), None sinon."""
    if "test" in title.lower():
        return "titre contenant « test » -- probablement une entrée de test, pas un vrai bulletin"
    if len(raw_text.strip()) < _MIN_RAW_TEXT_LEN:
        return "texte extrait trop court -- PDF probablement scanné/image, illisible"
    return None
