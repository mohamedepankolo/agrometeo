"""Automatisation de l'ingestion des bulletins ANAM déposés localement sur le serveur CITADEL par
une autre équipe (compte `sap`), dans /home/data/bulletin/ANAM/<dossier>/ -- voir
backend/app/scraping/types.py pour la taxonomie partagée. Même philosophie que
auto_scrape_meteoburkina.py : aucun accès direct à la base/au code applicatif, seulement l'API HTTP
déployée ; le mapping dossier -> slug est donc dupliqué ici à la main.

Contrairement au scraper web (liste ordonnée par le site, pagination, "dernier connu" suffit pour
savoir où s'arrêter), un dossier local est un ensemble plat sans ordre garanti (un fichier plus
ancien peut être déposé après un plus récent) -- on garde donc un état local (fichier JSON,
LOCAL_BULLETINS_STATE) des fichiers déjà traités, plutôt que de s'appuyer sur
GET /external-documents/latest comme le fait le scraper web.

Pensé pour tourner périodiquement via une tâche cron (toutes les 15 minutes, utilisateur
`citadelle`, pas root -- n'installe ni ne modifie rien au niveau système) :

    */15 * * * * /home/citadelle/anam-data/auto_watch_local/venv/bin/python3 \\
        /home/citadelle/anam-data/auto_watch_local/auto_watch_local_bulletins.py \\
        >> /home/citadelle/anam-data/auto_watch_local/auto_watch_local.log 2>&1

Variables d'environnement :
  ANAM_API_BASE_URL      (défaut: http://127.0.0.1:8000)
  ANAM_ADMIN_EMAIL       (défaut: admin@anam-demo.bf)
  ANAM_ADMIN_PASSWORD    (obligatoire)
  ANAM_ADMIN_TOTP_SECRET (obligatoire)
  LOCAL_BULLETINS_ROOT   (défaut: /home/data/bulletin/ANAM)
  LOCAL_BULLETINS_STATE  (défaut: <dossier du script>/state.json)

Dépendances de ce script (venv dédié, PAS celui du backend) : requests, pyotp. Pas de
beautifulsoup4 ici : pas de HTML à parser, juste un dossier local.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pyotp
import requests

BASE_URL = os.environ.get("ANAM_API_BASE_URL", "http://127.0.0.1:8000")
ADMIN_EMAIL = os.environ.get("ANAM_ADMIN_EMAIL", "admin@anam-demo.bf")
ADMIN_PASSWORD = os.environ["ANAM_ADMIN_PASSWORD"]
ADMIN_TOTP_SECRET = os.environ["ANAM_ADMIN_TOTP_SECRET"]

LOCAL_ROOT = Path(os.environ.get("LOCAL_BULLETINS_ROOT", "/home/data/bulletin/ANAM"))
STATE_PATH = Path(os.environ.get("LOCAL_BULLETINS_STATE", str(Path(__file__).resolve().parent / "state.json")))

# dossier -> slug taxonomie (backend/app/scraping/types.py) -- doit rester synchronisé si la
# taxonomie change côté backend. "bulletin_synthetique" = bulletin hebdomadaire (confirmé ANAM,
# entretien du 2026-12-22) ; bulletin_vague_chaleur mappé par cohérence même si pas prioritaire
# côté ANAM pour l'instant. Les bulletins "spécifiques" (partenaire, ex. RECLIM) sont gérés à part,
# voir SPECIFIQUES_ROOT/SPECIFIQUE_SLUG plus bas : un sous-dossier par partenaire, pas une entrée ici.
# NB : malgré son nom de dossier, "bulletin_agrometeorologique_decadaire_BAD" n'est PAS le format
# décadaire RECLIM/public (bulletin-agrometeologique-decadaire) -- le contenu réel (en-tête
# "Médias-Agriculteurs", section "Avis et Conseils agrométéorologiques") correspond au format déjà
# connu et vérifié de bulletin-agrometeo-pour-les-medias (confirmé le 2026-12-23 sur l'échantillon
# BAD26113_média.pdf, qui parse sans erreur avec parsers/agro_medias.py).
FOLDER_TYPES = {
    "bulletin_quotidien": "bulletin-quotidien",
    "bulletin_synthetique": "bulletin-hebdomadaire",
    "bulletin_mensuel": "bulletin-mensuel",
    "bulletin_agrometeorologique_decadaire_BAD": "bulletin-agrometeo-pour-les-medias",
    "bulletin_vague_chaleur": "bulletin-clima-sante",
}

# Bulletins "spécifiques" (partenaire -- ex. RECLIM) : un sous-dossier par partenaire sous
# specifiques/, nommé comme le partenaire côté back-office (voir GET /partners, comparaison
# insensible à la casse) -- pas besoin de modifier ce script pour un futur partenaire, juste créer
# le partenaire au back-office et déposer ses fichiers dans specifiques/<Nom du partenaire>/.
# Format "Bulletin Spécifique" RECLIM vérifié le 2026-12-24 sur les 21 PDF réels fournis par
# l'ANAM (parsing 100% réussi avec le pipeline RECLIM existant, module1/bulletin_parser.py) :
# même structure que bulletin-agrometeologique-decadaire, donc même slug ici, avec en plus le
# partner_id pour que le bulletin ne se confonde pas avec le décadaire public (voir
# find_duplicate_bulletin, scopé par partenaire).
SPECIFIQUES_ROOT = LOCAL_ROOT / "specifiques"
SPECIFIQUE_SLUG = "bulletin-agrometeologique-decadaire"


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
    """Requête authentifiée ; si le token a expiré (401), se reconnecte une fois et réessaie (même
    précaution que auto_scrape_meteoburkina.py pour un rattrapage initial long)."""
    r = requests.request(method, url, headers=headers, **kwargs)
    if r.status_code == 401:
        headers["Authorization"] = f"Bearer {login()}"
        r = requests.request(method, url, headers=headers, **kwargs)
    return r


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


def iter_candidate_files(folder: Path) -> list[Path]:
    """Fichiers PDF du dossier, triés par date de modification croissante -- ingère les plus
    anciens d'abord si plusieurs sont nouveaux au même passage."""
    try:
        files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"]
    except OSError as exc:
        log(f"  impossible de lister {folder} : {exc}")
        return []
    return sorted(files, key=lambda p: p.stat().st_mtime)


def _process_folder(folder: Path, tag: str, slug: str, headers: dict, state: dict,
                    partner_id: str | None = None) -> int:
    """Ingère les PDF nouveaux d'un dossier ; `tag` identifie le dossier dans l'état/les logs
    (nom de dossier simple, ou "specifiques/<partenaire>" pour un bulletin spécifique)."""
    ingested = 0
    for path in iter_candidate_files(folder):
        # mtime dans la clé : un fichier réécrit au même nom (dépôt corrigé) repart dans le
        # pipeline comme un nouveau document plutôt que d'être silencieusement ignoré.
        mtime = int(path.stat().st_mtime)
        source_url = f"file://citadel-local/{tag}/{path.name}#{mtime}"
        if source_url in state:
            continue

        try:
            content = path.read_bytes()
            if not content.startswith(b"%PDF"):
                # Pas enregistré dans l'état : peut être un fichier en cours d'écriture par le
                # dépôt (copie non terminée) -- retenté au prochain passage, pas abandonné.
                log(f"  [{tag}] {path.name} n'est pas (encore ?) un PDF valide, ignoré ce passage")
                continue

            label = path.stem
            files = {"file": (path.name, content, "application/pdf")}
            data = {"source_type": slug, "source_url": source_url, "title": label,
                    "published_label": label}
            if partner_id:
                data["partner_id"] = partner_id
            ir = _authed("POST", f"{BASE_URL}/external-documents/ingest", headers,
                         data=data, files=files, timeout=120)
            if ir.status_code == 409:
                state[source_url] = "deja_connu"
                continue
            if ir.status_code != 201:
                log(f"  [{tag}] echec de l'ingestion ({ir.status_code}) pour {path.name} : {ir.text[:300]}")
                continue  # pas enregistré : retenté au prochain passage

            state[source_url] = "ingere"
            ingested += 1
            log(f"  [{tag}] ok : {path.name}")
        except OSError as exc:
            log(f"  [{tag}] lecture impossible pour {path.name}, ignoré ce passage : {exc}")
            continue
        except requests.RequestException as exc:
            log(f"  [{tag}] echec reseau pour {path.name}, ignoré ce passage : {exc}")
            continue
        finally:
            save_state(state)
    return ingested


def _partner_ids_by_name(headers: dict) -> dict[str, str]:
    r = _authed("GET", f"{BASE_URL}/partners", headers, timeout=20)
    r.raise_for_status()
    return {p["name"].strip().lower(): p["id"] for p in r.json()}


def main() -> int:
    if not LOCAL_ROOT.is_dir():
        log(f"dossier racine introuvable ou inaccessible : {LOCAL_ROOT}")
        return 1

    state = load_state()
    token = login()
    headers = {"Authorization": f"Bearer {token}"}

    total_ingested = 0
    for folder_name, slug in FOLDER_TYPES.items():
        folder = LOCAL_ROOT / folder_name
        if folder.is_dir():
            total_ingested += _process_folder(folder, folder_name, slug, headers, state)

    if SPECIFIQUES_ROOT.is_dir():
        partners = _partner_ids_by_name(headers)
        for folder in SPECIFIQUES_ROOT.iterdir():
            if not folder.is_dir():
                continue
            partner_id = partners.get(folder.name.strip().lower())
            if partner_id is None:
                log(f"  [specifiques/{folder.name}] aucun partenaire correspondant (voir GET /partners), ignoré")
                continue
            total_ingested += _process_folder(folder, f"specifiques/{folder.name}", SPECIFIQUE_SLUG,
                                               headers, state, partner_id=partner_id)

    log(f"termine : {total_ingested} nouveau(x) document(s) ingere(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
