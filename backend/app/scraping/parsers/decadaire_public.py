"""Type "bulletin-agrometeologique-decadaire" côté SCRAPER (site public meteoburkina.bf), distinct du
format RECLIM interne (`module1/bulletin_parser.py`, toujours utilisé pour l'upload manuel au
back-office -- voir `decadaire.py`, qui essaie d'abord le format RECLIM puis retombe ici).

Constaté en explorant 89 bulletins publics (2024-2026) marqués en échec de parsing : le site héberge
en réalité AU MOINS DEUX gabarits différents selon l'époque de publication, pas un seul :

  - Gabarit "propre" (~45/89, échantillons 2023-2024) : "SOMMAIRE" (puces) puis une section en chiffre
    romain "I. Situation climatologique" (saison sèche) ou "I. Situation pluviométrique" (saison des
    pluies, l'intitulé varie), sous-sections numérotées, puis "Perspectives pour la période du ..."
    (parfois juste "Perspectives" seul, sans "pour la période du"), puis une section conseils
    ("Conseils-applications", "Avis et conseils agrométéorologiques" ou "conseils pratiques" selon
    les bulletins). Texte extrait proprement par pdfplumber, une seule colonne.

  - Gabarit "récent" (~44/89, échantillons fin 2025-2026, ex. N°31) : "Sommaire" puis "Conditions
    climatique(s) de la décade" (équivalent de "Situation ..." ci-dessus), puis "Perspectives
    agrométéorologiques" (ETP seulement, pas la prévision court terme), puis "Conditions
    météorologiques du DD au DD <mois> <année>" (la vraie synthèse court terme, équivalent du
    "Perspectives pour la période du ..." ci-dessus), puis "Avis et conseils agrométéorologiques".
    Mise en page sur 2 colonnes : l'extraction simple (pdfplumber, lecture page par page sans tenir
    compte des colonnes) lit en travers des deux colonnes et entrelace les phrases. `parse()` retente
    automatiquement avec `pdf_text.extract_text_columns` (détection du "gutter" entre les 2 colonnes
    par histogramme des positions horizontales des caractères) si la lecture simple ne trouve pas
    les repères attendus.

  - Un dernier noyau dur (~quelques documents) reste non reconnu même après ce repli : mise en page
    encore plus irrégulière (texte qui contourne des figures sans grille de colonnes constante sur
    toute la hauteur de la page) -- `BulletinFormatError`, document conservé mais `status=failed`.

En-tête bilingue FR/EN (logo "AGENCE NATIONALE DE LA METEOROLOGIE" / "NATIONAL METEOROLOGICAL AGENCY")
souvent entrelacé caractère par caractère même sur le gabarit "propre" -- sans conséquence ici car
ce parseur ne lit jamais cette zone (tout est ancré sur "SOMMAIRE" et les sections qui suivent)."""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import BulletinFormatError
from ..pdf_text import extract_text, extract_text_columns

_SOMMAIRE = re.compile(r"\bSOMMAIRE\b", re.IGNORECASE)
# "Situation climatologique/pluviométrique" (gabarit 2023-2024) ou "Conditions climatique(s) de la
# décade" (gabarit 2025-2026, mise en page à 2 colonnes) : même rôle, section "temps observé".
_SITUATION_HEADING = re.compile(
    r"\bSituation\s+\w+|Conditions\s+climatiques?\s+de\s+la\s+d[ée]cade", re.IGNORECASE
)
_SUBSECTION_HEADING = re.compile(r"\bI\.1\b|\d\.\d\.\d|\n\s*I{1,2}\.\s*[A-ZÉ]")
# Titre de la synthèse météo à court terme : "Perspectives [pour la période du ...]" (gabarit
# 2023-2024) ou "Conditions météorologiques du DD au DD <mois> <année>" (gabarit 2025-2026, où
# "Perspectives agrométéorologiques" existe aussi mais n'introduit qu'une prévision d'ETP, pas le
# texte de prévision recherché) -- les deux motifs sont cherchés, la dernière occurrence retenue.
_PERSPECTIVES_HEADING = re.compile(
    r"(?:^|\n)\s*(?:[IVX]{1,3}\.?\s*|\d\.\d\.\d\s*)?Perspectives\b[^\n]*"
    r"|Conditions\s+m[ée]t[ée]orologiques\s+du\s+\d[^\n]*",
    re.MULTILINE | re.IGNORECASE,
)
_CONSEILS_HEADING = re.compile(
    r"Conseils-applications\s*:|Avis et conseils agrom[ée]t[ée]orologiques|conseils pratiques",
    re.IGNORECASE,
)
_NUMERO = re.compile(r"N\s*°?\s*0?(\d{1,3})\b")
_PERIODE = re.compile(r"P[ée]riode du ([^\n]+?20\d{2})", re.IGNORECASE)
_FOOTER = re.compile(r"Bulletin Agrom[ée]t[ée]orologique d[ée]cadaire[^\n]*Agence Nationale de la M[ée]t[ée]orologie", re.IGNORECASE)
_PAGE_NUMBER_LINE = re.compile(r"^\s*\d{1,2}\s*$")
_LONE_ROMAN_NUMERAL_LINE = re.compile(r"^\s*[IVX]{1,4}\.?\s*$")
_FIGURE_CAPTION_LINE = re.compile(r"^\s*Fig(?:ure)?\.?\s*[a-zA-Z0-9]*\s*:?", re.IGNORECASE)
_BULLET_SPLIT = re.compile(r"[••]")


def _clean_block(raw: str) -> str:
    """Joint les lignes utiles d'un passage en un paragraphe, en écartant le bruit récurrent
    (pied de page répété sur chaque page, numéros de page isolés, légendes de figure)."""
    lines = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if (_FOOTER.search(stripped) or _PAGE_NUMBER_LINE.match(stripped)
                or _FIGURE_CAPTION_LINE.match(stripped) or _LONE_ROMAN_NUMERAL_LINE.match(stripped)):
            continue
        lines.append(stripped)
    joined = " ".join(lines)
    return re.sub(r"\s{2,}", " ", joined).strip()


def _bullets(raw: str) -> list[str]:
    parts = _BULLET_SPLIT.split(raw)
    return [_clean_block(p).rstrip(" ;.") for p in parts[1:] if _clean_block(p).rstrip(" ;.")]


def _truncate_to_sentences(text: str, max_words: int) -> str:
    """Coupe à la dernière fin de phrase avant `max_words` mots -- filet de sécurité car les repères
    de sous-section ("I.1", "II.", ...) ne bornent pas toujours fiablement un paragraphe sur les
    gabarits plus anciens (numérotation incohérente d'un bulletin à l'autre), ce qui peut sinon
    entraîner une narration de plusieurs minutes au lieu des 1 à 3 minutes visées."""
    words = text.split()
    if len(words) <= max_words:
        return text
    truncated = " ".join(words[:max_words])
    last_sentence_end = max(truncated.rfind("."), truncated.rfind("!"), truncated.rfind("?"))
    return truncated[:last_sentence_end + 1] if last_sentence_end > 0 else truncated + "."


def _pick_situation_match(raw_text: str, end_limit: int):
    """Le titre "Situation .../Conditions climatique(s) de la décade" peut apparaître plusieurs fois :
    une première fois tronqué et mélangé à d'autres entrées dans le sommaire/table des matières de la
    page de garde (gabarit à 2 colonnes), ou une seconde fois loin dans une sous-section profonde
    (ex. "I.3.2 Situation climatologique de l'évapotranspiration...", gabarit 2023-2024) -- dans les
    deux cas ni "premier" ni "dernier" n'est fiable à tous les coups. On retient la première occurrence
    dont le texte qui suit (jusqu'à l'occurrence suivante, ou jusqu'aux prévisions) est un paragraphe
    plausible : assez long et sans trace d'une autre section (un bloc "sommaire" contaminé enchaîne
    souvent directement sur la section conseils)."""
    matches = list(_SITUATION_HEADING.finditer(raw_text))
    if not matches:
        return None
    for i, m in enumerate(matches):
        next_start = matches[i + 1].start() if i + 1 < len(matches) else end_limit
        cleaned = _clean_block(raw_text[m.end():next_start])
        if len(cleaned.split()) >= 15 and not _CONSEILS_HEADING.search(cleaned):
            return m
    return matches[-1]


def _find_markers(raw_text: str):
    sommaire_m = _SOMMAIRE.search(raw_text)
    # Le dernier titre "Perspectives"/"Conditions météorologiques du ..." du document est la
    # synthèse météo à court terme qu'on veut (ex. "1.5.2 Perspectives pour la période du 23 au 29
    # février 2024") ; un premier titre plus large ("Perspectives pour la troisième décade...",
    # "Perspectives agrométéorologiques" seul) ouvre la section mais n'est jamais suivi directement
    # de texte de prévision -- on l'ignore en prenant la dernière occurrence.
    perspectives_matches = list(_PERSPECTIVES_HEADING.finditer(raw_text))
    perspectives_m = perspectives_matches[-1] if perspectives_matches else None
    situation_m = _pick_situation_match(raw_text, perspectives_m.start() if perspectives_m else len(raw_text))
    return sommaire_m, situation_m, perspectives_m


def parse(pdf_path: Path) -> dict:
    # `extract_text_columns` scinde une page en 2 colonnes seulement si un "gutter" net est détecté
    # (voir `pdf_text._find_column_gutter`) ; sur un document réellement à une seule colonne, aucune
    # page n'a de gutter et son résultat est identique à `extract_text` -- donc toujours l'essayer en
    # premier, plutôt que de se fier à la présence des repères dans une lecture simple qui peut les
    # trouver par coïncidence au milieu d'un texte par ailleurs entrelacé et incohérent.
    raw_text = extract_text_columns(pdf_path)
    sommaire_m, situation_m, perspectives_m = _find_markers(raw_text)
    if not sommaire_m or not situation_m or not perspectives_m:
        raw_text_plain = extract_text(pdf_path)
        sommaire_m, situation_m, perspectives_m = _find_markers(raw_text_plain)
        if sommaire_m and situation_m and perspectives_m:
            raw_text = raw_text_plain

    if not sommaire_m or not situation_m or not perspectives_m:
        raise BulletinFormatError(
            "Format de bulletin décadaire non reconnu (ni le format RECLIM, ni le gabarit public "
            "« SOMMAIRE / Situation / Perspectives », même avec une lecture consciente des "
            "colonnes) : le document est conservé mais pas publié."
        )

    numero_m = _NUMERO.search(raw_text)
    periode_m = _PERIODE.search(raw_text)
    date_text = None
    if numero_m and periode_m:
        date_text = f"N°{numero_m.group(1)} — Période du {periode_m.group(1).strip()}"
    elif periode_m:
        date_text = f"Période du {periode_m.group(1).strip()}"

    # Résumé (puces de la section SOMMAIRE), utilisé comme accroche de la narration.
    summary_block = raw_text[sommaire_m.end():situation_m.start()]
    summary_bullets = _bullets(summary_block)
    if not summary_bullets:
        # Certains bulletins n'utilisent pas de puce visible après extraction : fallback au bloc entier.
        summary_text = _clean_block(summary_block)
    else:
        summary_text = " ; ".join(summary_bullets)

    # Paragraphe de synthèse de la section "I. Situation ..." : jusqu'à la première sous-section
    # (I.1, 1.1, etc.) si elle existe, sinon jusqu'à "Perspectives".
    section_body = raw_text[situation_m.end():]
    sub_m = _SUBSECTION_HEADING.search(section_body)
    observed_raw = section_body[:sub_m.start()] if sub_m else section_body[:perspectives_m.start() - situation_m.end()]
    observed = _truncate_to_sentences(_clean_block(observed_raw), max_words=120)

    # Prévisions : texte qui suit directement le titre "Perspectives pour la période du ...".
    tail = raw_text[perspectives_m.end():]
    conseils_m = _CONSEILS_HEADING.search(tail)
    forecast_raw = tail[:conseils_m.start()] if conseils_m else tail[:2000]
    forecast = _truncate_to_sentences(_clean_block(forecast_raw), max_words=120)

    # Conseils : puces du premier bloc "conseils" rencontré après les perspectives.
    advice: list[str] = []
    if conseils_m:
        advice_block = tail[conseils_m.end():conseils_m.end() + 3000]
        next_footer = _FOOTER.search(advice_block)
        if next_footer:
            advice_block = advice_block[:next_footer.start()]
        advice = _bullets(advice_block)[:10]

    if not observed or not forecast:
        raise BulletinFormatError("Sections reconnues mais vides après nettoyage : PDF probablement illisible.")

    narration_parts = [p for p in (
        (f"Bulletin agrométéorologique décadaire, {date_text}." if date_text else "Bulletin agrométéorologique décadaire."),
        (f"En résumé : {summary_text}" if summary_text else None),
        observed,
        f"Perspectives : {forecast}",
    ) if p]
    narration_fr = " ".join(narration_parts)

    return {
        "date_text": date_text,
        "observed": observed,
        "forecast": forecast,
        "advice_intro": "Conseils aux producteurs :" if advice else None,
        "advice": advice,
        "narration_fr": narration_fr,
        "format": "public",  # lu par media_jobs.run_bulletin_media pour choisir le pipeline générique
    }
