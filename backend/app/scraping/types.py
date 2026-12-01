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

# Types exposés au dropdown back-office pour l'upload manuel (sous-ensemble des 14 ci-dessus).
# NB : "mensuel" ici = bulletin-mensuel (Météo), pas bulletin-agrometeorologique-mensuel (Agrométéo)
# -- à confirmer avec l'ANAM si l'autre était visé, simple à changer (une seule ligne).
MANUAL_TYPES = ("bulletin-quotidien", "bulletin-hebdomadaire",
                "bulletin-agrometeologique-decadaire", "bulletin-mensuel")

DEFAULT_TYPE = "bulletin-quotidien"
DECADAIRE_TYPE = "bulletin-agrometeologique-decadaire"  # seul type qui garde le pipeline riche existant

# Parseurs "parlables" pas encore écrits (pas de PDF échantillon analysé) : la ligne existe dans
# TYPES pour que le scraper puisse déjà découvrir et stocker le PDF + texte brut, mais `parse()`
# lève NotImplementedError tant que la structure réelle n'a pas été vérifiée sur plusieurs exemples
# (voir le plan d'implémentation -- chaque parseur sera ajouté type par type). Les 6 types "rapport"
# ne sont PAS dans cette liste : `rapport_generique` est un parseur générique déjà fonctionnel
# (stocke le texte structuré sans narration, puisqu'ils ne sont pas destinés à être lus à voix haute).
NOT_YET_IMPLEMENTED = {"hebdomadaire", "mensuel", "vague_chaleur", "previsions_saisonnieres",
                       "agro_mensuel", "agro_medias"}


def get_parser(slug: str) -> ModuleType:
    info = TYPES.get(slug)
    if info is None:
        raise KeyError(f"Type de bulletin inconnu : {slug!r}")
    return import_module(f".parsers.{info.parser_module}", package=__package__)
