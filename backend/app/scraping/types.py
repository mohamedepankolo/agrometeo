"""Taxonomie partagée des types de bulletins -- utilisée à la fois par le scraper
(backend/scripts/auto_scrape_meteoburkina.py + POST /external-documents/ingest) et par l'upload
manuel au back-office (POST /bulletins), pour que les deux parlent du même type avec le même
parseur de validation (voir parsers/). Les slugs reprennent tels quels ceux observés sur
meteoburkina.bf/produits/ (y compris une incohérence du site : "bulletin-clima-sante" désigne le
bulletin vague de chaleur, à ne pas confondre avec "bulletin-climat-sante", le rapport climat-santé)."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from types import ModuleType


@dataclass(frozen=True)
class BulletinTypeInfo:
    slug: str
    label_fr: str
    speakable: bool  # audio/vidéo générées si True ; juste consultable (document) sinon
    parser_module: str  # sous-module de backend.app.scraping.parsers


TYPES: dict[str, BulletinTypeInfo] = {}


def _register(slug: str, label_fr: str, speakable: bool, parser_module: str) -> None:
    TYPES[slug] = BulletinTypeInfo(slug=slug, label_fr=label_fr, speakable=speakable, parser_module=parser_module)


# ---- Météo et Alertes ----
_register("bulletin-quotidien", "Bulletin quotidien", True, "quotidien")
_register("bulletin-mensuel", "Bulletin mensuel", True, "mensuel")
_register("bulletin-hebdomadaire", "Bulletin hebdomadaire", True, "hebdomadaire")
_register("bulletin-clima-sante", "Bulletin vague de chaleur", True, "vague_chaleur")

# ---- Climat ----
_register("climat-du-burkina-faso", "Climat du Burkina Faso", False, "rapport_generique")
_register("bulletin-de-previsions-saisonnieres", "Prévisions saisonnières", True, "previsions_saisonnieres")
_register("etat-annuel-du-climat", "État annuel du climat", False, "rapport_generique")
_register("bulletin-climat-sante", "Climat-santé", False, "rapport_generique")
_register("bulletin-eau-energie", "Eau-énergie", False, "rapport_generique")
_register("bulletin-climatique-mensuel", "Climatique mensuel", False, "rapport_generique")
_register("bulletin-de-suivi-de-la-sécheresse", "Suivi de la sécheresse", False, "rapport_generique")

# ---- Agrométéo ----
_register("bulletin-agrometeologique-decadaire", "Bulletin agrométéo décadaire", True, "decadaire")
_register("bulletin-agrometeorologique-mensuel", "Agrométéo mensuel", True, "agro_mensuel")
_register("bulletin-agrometeo-pour-les-medias", "Agrométéo médias", True, "agro_medias")

# Types exposés au dropdown back-office pour l'upload manuel (sous-ensemble des 14 ci-dessus) --
# ce sont les 5 types "bulletins généraux (ANAM)" confirmés lors de l'entretien ANAM du 2026-12-22
# (quotidien, décadaire = BAD, synthétique = hebdomadaire, mensuel, vague de chaleur). Un bulletin
# "spécifique" (partenaire) n'a pas de type ici : on choisit plutôt un partenaire (voir GET /partners).
# NB : "mensuel" ici = bulletin-mensuel (Météo), pas bulletin-agrometeorologique-mensuel (Agrométéo)
# -- à confirmer avec l'ANAM si l'autre était visé, simple à changer (une seule ligne).
MANUAL_TYPES = ("bulletin-quotidien", "bulletin-agrometeologique-decadaire",
                "bulletin-hebdomadaire", "bulletin-mensuel", "bulletin-clima-sante")

DEFAULT_TYPE = "bulletin-quotidien"
DECADAIRE_TYPE = "bulletin-agrometeologique-decadaire"  # pipeline riche existant (cartes du PDF)
QUOTIDIEN_TYPE = "bulletin-quotidien"  # pipeline riche aussi (cartes du PDF), voir module1_bridge

# Groupes de types qui désignent en réalité le même document ANAM, simplement étiqueté différemment
# selon le canal de dépôt -- ex. le bulletin décadaire déposé dans le dossier local partagé CITADEL
# (bulletin_agrometeorologique_decadaire_BAD) a un format réel qui correspond au parseur médias
# (agro_medias), pas au parseur décadaire du site web, donc ne peut pas porter le même slug -- mais
# c'est bien la même publication. Utilisé par le garde-fou anti-doublon (voir
# backend/app/routers/common.py find_duplicate_bulletin) pour les reconnaître comme équivalents
# malgré l'étiquette différente.
EQUIVALENT_TYPE_GROUPS: list[frozenset[str]] = [
    frozenset({"bulletin-agrometeologique-decadaire", "bulletin-agrometeo-pour-les-medias"}),
]


def equivalent_types(slug: str) -> frozenset[str]:
    for group in EQUIVALENT_TYPE_GROUPS:
        if slug in group:
            return group
    return frozenset({slug})

# Parseurs "parlables" pas encore écrits (pas de PDF échantillon analysé) : la ligne existe dans
# TYPES pour que le scraper puisse déjà découvrir et stocker le PDF + texte brut, mais `parse()`
# lève NotImplementedError tant que la structure réelle n'a pas été vérifiée sur plusieurs exemples.
# Les 14 types ont maintenant chacun un vrai parseur (vérifié sur 2-3 échantillons réels pour les 8
# types parlables ; `rapport_generique` pour les 6 types "rapport") -- cet ensemble est donc vide,
# gardé pour que le mécanisme (NotImplementedError -> 422 clair) serve si un futur type est ajouté
# avant que son parseur soit prêt.
NOT_YET_IMPLEMENTED: set[str] = set()


def get_parser(slug: str) -> ModuleType:
    info = TYPES.get(slug)
    if info is None:
        raise KeyError(f"Type de bulletin inconnu : {slug!r}")
    return import_module(f".parsers.{info.parser_module}", package=__package__)
