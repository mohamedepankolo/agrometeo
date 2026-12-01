"""Extraction de texte PDF alternative à `pdfplumber.Page.extract_text()`.

Constaté sur les bulletins "quotidien" de meteoburkina.bf (pas sur les bulletins décadaires RECLIM,
cf. `module1/bulletin_parser.py` qui garde `extract_text()` sans problème) : `extract_text()`
remplace les caractères accentués par des `�` sur certains PDF, alors que les caractères sont
correctement encodés au niveau de `page.chars` -- bug d'assemblage de mots propre à cette méthode sur
ces PDF (police/positionnement), pas un problème d'encodage du fichier. Cette fonction reconstruit le
texte directement depuis `page.chars` (regroupés par ligne via leur coordonnée verticale, triés de
gauche à droite), ce qui contourne le problème."""

from __future__ import annotations

from pathlib import Path


def extract_text(pdf_path: str | Path) -> str:
    import pdfplumber

    lines_out: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            chars = page.chars
            if not chars:
                continue
            lines: dict[int, list] = {}
            for c in chars:
                lines.setdefault(round(c["top"]), []).append(c)
            for key in sorted(lines):
                row = sorted(lines[key], key=lambda c: c["x0"])
                lines_out.append("".join(c["text"] for c in row))
    return "\n".join(lines_out)
