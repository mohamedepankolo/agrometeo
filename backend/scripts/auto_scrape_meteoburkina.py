"""Automatisation du scraping des bulletins publics de meteoburkina.bf (14 types, voir
backend/app/scraping/types.py). Ce script ne dépend que de `requests`/`beautifulsoup4`/`pyotp`, pas
du code applicatif (même philosophie que auto_ingest_wrf.py : aucun accès direct à la base ou au
code, seulement l'API HTTP déployée) -- la liste des 14 (slug, page de liste) est donc dupliquée ici
à la main ; si la taxonomie change côté backend, la reporter ici aussi.

Pour chaque type : récupère le dernier `source_url` connu (`GET /external-documents/latest`, la
page de DÉTAIL du dernier bulletin déjà ingéré -- pas l'URL du PDF, pour pouvoir s'arrêter en
parcourant la liste SANS avoir à ouvrir chaque page de détail), parcourt la page de liste du site
(pagination `?page=N`) jusqu'à retomber dessus (ou liste vide), puis pour chaque nouvelle entrée
ouvre sa page de détail pour trouver le PDF, le télécharge et l'envoie à
`POST /external-documents/ingest`.

Filtre supplémentaire (état local persisté, voir STATE_PATH) : `GET /external-documents/latest`
pointe vers la ligne la plus RÉCEMMENT INSÉRÉE (created_at), pas vers la plus récente au sens du
site -- un gros rattrapage (backfill) peut donc insérer des entrées dans un ordre différent de
celui du site, et laisser le curseur "coincé" derrière des entrées déjà connues. Sans filtre, le
script re-parcourt alors les mêmes dizaines d'entrées à chaque passage, retélécharge leurs PDF pour
se les voir refuser (409, déjà connues) -- ou, pire, reste bloqué sur une entrée du site sans aucun
PDF (ex. une page de test publiée par erreur) qu'il ne peut ni ingérer ni jamais marquer comme vue.
On mémorise donc, par type, chaque `detail_url` déjà traité (ingéré, déjà connu, ou sans PDF) : un
passage ultérieur les saute sans requête réseau, qu'il ait ou non retrouvé le curseur.

Pensé pour tourner périodiquement via une tâche cron (toutes les 2 heures, utilisateur `citadelle`,
pas root -- n'installe ni ne modifie rien au niveau système) :

    0 */2 * * * /home/citadelle/anam-data/auto_scrape/venv/bin/python3 \\
        /home/citadelle/anam-data/auto_scrape/auto_scrape_meteoburkina.py \\
        >> /home/citadelle/anam-data/auto_scrape.log 2>&1

Variables d'environnement (mêmes conventions que auto_ingest_wrf.py -- mot de passe et secret 2FA
volontairement sans défaut, jamais d'identifiant en dur dans un script versionné) :
  ANAM_API_BASE_URL      (défaut: http://127.0.0.1:8000)
  ANAM_ADMIN_EMAIL       (défaut: admin@anam-demo.bf)
  ANAM_ADMIN_PASSWORD    (obligatoire)
  ANAM_ADMIN_TOTP_SECRET (obligatoire)
  AUTO_SCRAPE_STATE      (défaut: <dossier du script>/state.json)

Dépendances de ce script (venv dédié, PAS celui du backend) : requests, beautifulsoup4, pyotp.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin

import pyotp
import requests
from bs4 import BeautifulSoup

BASE_URL = os.environ.get("ANAM_API_BASE_URL", "http://127.0.0.1:8000")
ADMIN_EMAIL = os.environ.get("ANAM_ADMIN_EMAIL", "admin@anam-demo.bf")
ADMIN_PASSWORD = os.environ["ANAM_ADMIN_PASSWORD"]
ADMIN_TOTP_SECRET = os.environ["ANAM_ADMIN_TOTP_SECRET"]

STATE_PATH = Path(os.environ.get("AUTO_SCRAPE_STATE", str(Path(__file__).resolve().parent / "state.json")))

SITE_BASE = "https://meteoburkina.bf"

# (slug, chemin de la page de liste) -- doit rester synchronisé avec backend/app/scraping/types.py
# Recentré le 2026-12-24 sur les 5 types "bulletins généraux (ANAM)" prioritaires (entretien ANAM du
# 2026-12-22) -- les 9 autres types restent dans la taxonomie (back-office, local watcher) mais sont
# mis en pause ici : à réactiver plus tard, simple decommenter.
TYPES = [
    ("bulletin-quotidien", "/produits/bulletin-quotidien/"),
    ("bulletin-mensuel", "/produits/bulletin-mensuel/"),
    ("bulletin-hebdomadaire", "/produits/bulletin-hebdomadaire/"),
    ("bulletin-clima-sante", "/produits/bulletin-clima-sante/"),
    ("bulletin-agrometeologique-decadaire", "/produits/bulletin-agrometeologique-decadaire/"),
    # ("climat-du-burkina-faso", "/produits/climat-du-burkina-faso/"),
    # ("bulletin-de-previsions-saisonnieres", "/produits/bulletin-de-previsions-saisonnieres/"),
    # ("etat-annuel-du-climat", "/produits/etat-annuel-du-climat/"),
    # ("bulletin-climat-sante", "/produits/bulletin-climat-sante/"),
    # ("bulletin-eau-energie", "/produits/bulletin-eau-energie/"),
    # ("bulletin-climatique-mensuel", "/produits/bulletin-climatique-mensuel/"),
    # ("bulletin-de-suivi-de-la-sécheresse", "/produits/bulletin-de-suivi-de-la-sécheresse/"),
    # ("bulletin-agrometeorologique-mensuel", "/produits/bulletin-agrometeorologique-mensuel/"),
    # ("bulletin-agrometeo-pour-les-medias", "/produits/bulletin-agrometeo-pour-les-medias/"),
]

MAX_PAGES = 15  # sécurité : jamais plus loin dans l'historique en un seul passage, même au 1er lancement


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log(f"etat local illisible ({exc}), redemarre a vide")
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def log(msg: str) -> None:
    from datetime import datetime, timezone

    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


def login() -> str:
    r = requests.post(f"{BASE_URL}/auth/login",
                      json={"identifier": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=20)
    r.raise_for_status()
    body = r.json()
    if not body.get("requires_2fa"):
        raise RuntimeError(f"Réponse de login inattendue (2FA non requise ?) : {body}")
    code = pyotp.TOTP(ADMIN_TOTP_SECRET).now()
    r = requests.post(f"{BASE_URL}/auth/2fa/verify",
                      json={"challenge_token": body["challenge_token"], "code": code}, timeout=20)
    r.raise_for_status()
    return r.json()["access_token"]


def _authed(method: str, url: str, headers: dict, **kwargs) -> requests.Response:
    """Requête authentifiée ; si le token a expiré (401), se reconnecte une fois et réessaie.
    Un passage complet (14 types, gros rattrapage initial) peut dépasser la durée de vie du
    token -- constaté en prod : le rattrapage de bulletin-quotidien seul a pris ~30 min, faisant
    échouer les 13 types suivants en 401 d'un coup, sans que rien ne soit retenté."""
    r = requests.request(method, url, headers=headers, **kwargs)
    if r.status_code == 401:
        headers["Authorization"] = f"Bearer {login()}"
        r = requests.request(method, url, headers=headers, **kwargs)
    return r


def new_entries_since(list_path: str, known_detail_url: str | None) -> list[dict]:
    """Parcourt la page de liste (et sa pagination) jusqu'à retrouver `known_detail_url` (ou liste
    vide, ou MAX_PAGES atteint) ; renvoie les entrées plus récentes que lui, les plus récentes en
    premier : [{detail_url, title}]."""
    prefix = f"{list_path.rstrip('/')}/"
    entries: list[dict] = []
    seen_on_page: set[str] = set()
    for page_num in range(1, MAX_PAGES + 1):
        url = f"{SITE_BASE}{list_path}" + (f"?page={page_num}" if page_num > 1 else "")
        r = requests.get(url, timeout=30)
        if r.status_code != 200:
            break
        soup = BeautifulSoup(r.text, "html.parser")
        page_entries = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            # Les hrefs du site sont percent-encodés (ex. "%C3%A9" pour "é") ; `list_path` est en
            # clair -- décoder avant de comparer, sinon tout type dont le slug contient un accent
            # (ex. bulletin-de-suivi-de-la-sécheresse) ne trouve jamais aucune entrée, silencieusement.
            decoded_href = unquote(href)
            if not decoded_href.startswith(prefix) or decoded_href.rstrip("/") == list_path.rstrip("/"):
                continue
            detail_url = urljoin(SITE_BASE, href)
            if detail_url in seen_on_page:
                continue
            seen_on_page.add(detail_url)
            page_entries.append({"detail_url": detail_url, "title": a.get_text(strip=True) or href})
        if not page_entries:
            break
        hit_known = False
        for entry in page_entries:
            if entry["detail_url"] == known_detail_url:
                hit_known = True
                break
            entries.append(entry)
        if hit_known:
            break
    return entries


def find_pdf_url(detail_url: str) -> str | None:
    r = requests.get(detail_url, timeout=30)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for a in soup.find_all("a", href=True):
        if a["href"].lower().endswith(".pdf"):
            return urljoin(SITE_BASE, a["href"])
    return None


def main() -> int:
    state = load_state()
    token = login()
    headers = {"Authorization": f"Bearer {token}"}

    total_ingested = 0
    for slug, list_path in TYPES:
        seen = state.setdefault(slug, {})
        try:
            r = _authed("GET", f"{BASE_URL}/external-documents/latest", headers,
                        params={"source_type": slug}, timeout=20)
            r.raise_for_status()
            known_detail_url = r.json()
            entries = new_entries_since(list_path, known_detail_url)
        except requests.RequestException as exc:
            # Un incident réseau (site source ou API) ne doit pas empêcher d'essayer les autres
            # types : on reprendra ce type-ci au prochain passage cron (toutes les 2h).
            log(f"[{slug}] echec reseau pendant la recherche de nouvelles entrées, ignoré ce passage : {exc}")
            continue

        # Filtre les entrées déjà traitées lors d'un passage précédent (ingérées, déjà connues, ou
        # sans PDF) : évite de retélécharger/retenter indéfiniment les mêmes pages quand le curseur
        # `known_detail_url` reste coincé derrière elles (backfill désordonné, page sans PDF -- voir
        # le docstring du module).
        entries = [e for e in entries if e["detail_url"] not in seen]
        if not entries:
            continue
        log(f"[{slug}] {len(entries)} nouvelle(s) entrée(s) détectée(s)")

        for entry in reversed(entries):  # du plus ancien au plus récent : ingère dans l'ordre chronologique
            url = entry["detail_url"]
            try:
                pdf_url = find_pdf_url(url)
                if not pdf_url:
                    log(f"  pas de PDF trouvé sur {url}, ignoré définitivement")
                    seen[url] = "pas_de_pdf"
                    continue

                pdf_resp = requests.get(pdf_url, timeout=60)
                if pdf_resp.status_code != 200 or not pdf_resp.content.startswith(b"%PDF"):
                    log(f"  echec du telechargement du PDF ({pdf_resp.status_code}) : {pdf_url}")
                    continue  # pas marqué vu : retenté au prochain passage (incident peut-être transitoire)

                # NB : la clé de dédoublonnage côté API est `source_url`, ici la page de DÉTAIL (stable
                # et lisible), pas l'URL du PDF (identifiants numériques non séquentiels sur le site).
                files = {"file": ("document.pdf", pdf_resp.content, "application/pdf")}
                data = {"source_type": slug, "source_url": url,
                        "title": entry["title"] or slug, "published_label": entry["title"]}
                ir = _authed("POST", f"{BASE_URL}/external-documents/ingest", headers,
                             data=data, files=files, timeout=120)
                if ir.status_code == 409:
                    seen[url] = "deja_connu"
                    continue
                if ir.status_code != 201:
                    log(f"  echec de l'ingestion ({ir.status_code}) : {ir.text[:300]}")
                    continue  # pas marqué vu : retenté au prochain passage
                seen[url] = "ingere"
                total_ingested += 1
                log(f"  ok : {entry['title']}")
            except requests.RequestException as exc:
                # Idem : un incident réseau sur UNE entrée ne doit pas faire perdre les entrées
                # suivantes (ni les autres types) -- celle-ci sera retentée au prochain passage,
                # puisqu'elle n'a pas été marquée comme vue.
                log(f"  echec reseau sur {url}, ignoré ce passage : {exc}")
                continue
            finally:
                save_state(state)

    log(f"termine : {total_ingested} nouveau(x) document(s) ingere(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
