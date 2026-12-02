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
            lines_out.extend(_lines_from_chars(chars))
    return "\n".join(lines_out)


def _lines_from_chars(chars: list[dict]) -> list[str]:
    lines: dict[int, list] = {}
    for c in chars:
        lines.setdefault(round(c["top"]), []).append(c)
    out = []
    for key in sorted(lines):
        row = sorted(lines[key], key=lambda c: c["x0"])
        out.append("".join(c["text"] for c in row))
    return out


def extract_text_columns(pdf_path: str | Path, bucket: float = 10.0, band_height: float = 250.0) -> str:
    """Comme `extract_text()`, mais détecte une mise en page sur 2 colonnes et lit la colonne de
    gauche en entier avant la colonne de droite (au lieu de lire en travers des deux, qui entrelace
    les phrases). Constaté sur certains bulletins décadaires récents de meteoburkina.bf : une mise
    en page à 2 colonnes que `extract_text()` (lecture page par page sans tenir compte des colonnes)
    rend illisible sur la quasi-totalité du document.

    Détection par BANDE HORIZONTALE (pas par page entière) : une page peut combiner une zone de titre
    pleine largeur en haut et un corps à 2 colonnes en dessous (constaté sur la page de garde des
    bulletins décadaires récents) -- une détection unique pour toute la page dilue le "gutter" et ne
    le trouve plus. Chaque bande (`band_height` points de haut) a son propre histogramme des positions
    horizontales des caractères (`x0`) ; la plus large plage quasi-vide dans sa moitié centrale donne
    son "gutter" -- si trouvée et que chaque côté contient un volume de texte significatif, la bande
    est scindée en 2 colonnes ; sinon elle est lue normalement (1 seul flux, ex. un titre pleine
    largeur)."""
    import pdfplumber

    lines_out: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            chars = page.chars
            if not chars:
                continue
            max_top = max(c["top"] for c in chars)
            band_start = 0.0
            while band_start <= max_top:
                band_end = band_start + band_height
                band_chars = [c for c in chars if band_start <= c["top"] < band_end]
                band_start = band_end
                if not band_chars:
                    continue
                split_x = _find_column_gutter(band_chars, page.width, bucket)
                if split_x is None:
                    lines_out.extend(_lines_from_chars(band_chars))
                    continue
                left = [c for c in band_chars if c["x0"] < split_x]
                right = [c for c in band_chars if c["x0"] >= split_x]
                lines_out.extend(_lines_from_chars(left))
                lines_out.extend(_lines_from_chars(right))
    return "\n".join(lines_out)


def _find_column_gutter(chars: list[dict], page_width: float, bucket: float) -> float | None:
    n_buckets = int(page_width // bucket) + 2
    counts = [0] * n_buckets
    for c in chars:
        idx = int(c["x0"] // bucket)
        if 0 <= idx < n_buckets:
            counts[idx] += 1

    # Le "gutter" entre 2 colonnes n'est pas forcément totalement vide (légendes de figures,
    # numéros de page qui débordent un peu) -- un seuil relatif à la densité habituelle du texte
    # repère un creux net sans exiger une bande strictement vierge.
    lo, hi = int(n_buckets * 0.25), int(n_buckets * 0.75)
    nonzero = [c for c in counts[lo:hi] if c > 0]
    if not nonzero:
        return None
    threshold = 0.3 * (sum(nonzero) / len(nonzero))

    best_len, best_mid, run_start = 0, None, None
    for i in range(lo, hi):
        if counts[i] <= threshold:
            run_start = i if run_start is None else run_start
        elif run_start is not None:
            if i - run_start > best_len:
                best_len, best_mid = i - run_start, (run_start + i) / 2
            run_start = None
    if run_start is not None and hi - run_start > best_len:
        best_len, best_mid = hi - run_start, (run_start + hi) / 2

    if best_mid is None or best_len < 1:
        return None
    split_x = best_mid * bucket
    left_n = sum(1 for c in chars if c["x0"] < split_x)
    right_n = len(chars) - left_n
    if left_n < 20 or right_n < 20:
        return None  # pas vraiment 2 colonnes (ex. une grande image d'un côté)
    return split_x
