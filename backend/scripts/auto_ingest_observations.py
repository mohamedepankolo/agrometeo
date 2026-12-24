"""Automatisation de l'ingestion des relevés de stations météo (Module 2) : jusqu'ici entièrement
manuelle (copier un fichier dans `observations_incoming_dir`, puis appeler `POST
/observations/ingest` à la main). Ce script fait juste ça automatiquement -- aucun accès direct à
la base ou au code applicatif, seulement `requests`/`pyotp` (même principe que
`auto_ingest_wrf.py`).

Le dossier réel où l'ANAM dépose ces exports (compte `sap`, lecture seule pour `citadelle`) n'est
PAS monté dans le conteneur `anam-backend` -- seul `observations_incoming_dir`
(`/data/observations_incoming`, qui pointe vers `/home/citadelle/anam-data/observations_incoming`
sur l'hôte) l'est. Ce script copie donc d'abord chaque nouveau fichier de SOURCE_DIR vers DEST_DIR
avant d'appeler l'API -- même logique que pour les bulletins du dossier local partagé (voir
`auto_watch_local_bulletins.py`), juste sans upload HTTP puisque `POST /observations/ingest`
travaille par nom de fichier déjà présent côté serveur, pas par upload multipart.

GeoJSON et Excel officiel (.xlsx) sont tous deux déjà pris en charge par le backend (déduit de
l'extension, voir `app/observation_jobs.py`) : ce script ne fait aucune distinction, il copie et
ingère tout fichier nouveau ou modifié, quel que soit le format.

Plusieurs fichiers par jour (un par variable -- température/pluviométrie/humidité) sont normaux
et attendus : chacun est ingéré séparément, l'API complète progressivement le même relevé du jour
par station (voir `observation_jobs.ingest_file`), pas besoin de les regrouper ici.

État persisté dans un `state.json` local (par nom de fichier + mtime) pour ne pas réingérer un
fichier déjà traité à chaque passage (l'ingestion est idempotente mais inutile à relancer).

Pensé pour tourner périodiquement via une tâche cron (utilisateur `citadelle`), décalée des autres
tâches (auto_ingest WRF, auto_scrape, auto_watch_local) pour ne jamais tomber sur la même minute
qu'elles (évite toute collision d'authentification -- 2FA à usage unique) :

    4,19,34,49 * * * * /home/citadelle/anam-data/auto_ingest_observations/venv/bin/python3 \
        /home/citadelle/anam/backend/scripts/auto_ingest_observations.py \
        >> /home/citadelle/anam-data/auto_ingest_observations/auto_ingest_observations.log 2>&1

Variables d'environnement -- BASE_URL/EMAIL ont une valeur par défaut adaptée au déploiement
CITADEL, mais le mot de passe et le secret 2FA n'ont volontairement AUCUN défaut (jamais
d'identifiant en dur dans un script versionné) :
  ANAM_API_BASE_URL              (défaut: http://127.0.0.1:8000)
  ANAM_ADMIN_EMAIL               (défaut: admin@anam-demo.bf)
  ANAM_ADMIN_PASSWORD            (obligatoire)
  ANAM_ADMIN_TOTP_SECRET         (obligatoire)
  ANAM_OBSERVATIONS_SOURCE_DIR   (défaut: /home/data/observation -- dossier réel déposé par l'ANAM)
  ANAM_OBSERVATIONS_DEST_DIR     (défaut: /home/citadelle/anam-data/observations_incoming -- monté
                                  dans le conteneur, voir OBSERVATIONS_INCOMING_DIR)
  AUTO_INGEST_OBSERVATIONS_STATE (défaut: state.json à côté de ce script)
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pyotp
import requests

BASE_URL = os.environ.get("ANAM_API_BASE_URL", "http://127.0.0.1:8000")
ADMIN_EMAIL = os.environ.get("ANAM_ADMIN_EMAIL", "admin@anam-demo.bf")
ADMIN_PASSWORD = os.environ["ANAM_ADMIN_PASSWORD"]
ADMIN_TOTP_SECRET = os.environ["ANAM_ADMIN_TOTP_SECRET"]

SOURCE_DIR = Path(os.environ.get("ANAM_OBSERVATIONS_SOURCE_DIR", "/home/data/observation"))
DEST_DIR = Path(os.environ.get("ANAM_OBSERVATIONS_DEST_DIR", "/home/citadelle/anam-data/observations_incoming"))
STATE_PATH = Path(os.environ.get("AUTO_INGEST_OBSERVATIONS_STATE", str(Path(__file__).resolve().parent / "state_observations.json")))


def log(msg: str) -> None:
    from datetime import datetime, timezone

    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


def load_state() -> dict:
    if STATE_PATH.is_file():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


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


def main() -> int:
    if not SOURCE_DIR.is_dir():
        log(f"dossier source introuvable, rien a faire : {SOURCE_DIR}")
        return 0
    DEST_DIR.mkdir(parents=True, exist_ok=True)

    state = load_state()
    candidates = [p for p in SOURCE_DIR.iterdir()
                 if p.is_file() and p.suffix.lower() in (".xlsx", ".geojson", ".json")]
    todo = []
    for p in candidates:
        mtime = p.stat().st_mtime
        if state.get(p.name, {}).get("mtime") != mtime:
            todo.append((p, mtime))

    if not todo:
        log(f"rien a faire ({len(candidates)} fichier(s) dans {SOURCE_DIR}, tous deja ingeres)")
        return 0

    token = login()
    headers = {"Authorization": f"Bearer {token}"}

    for path, mtime in todo:
        dest = DEST_DIR / path.name
        shutil.copy2(path, dest)
        log(f"ingestion : {path.name}")
        try:
            r = requests.post(f"{BASE_URL}/observations/ingest", json={"filename": path.name},
                              headers=headers, timeout=30)
        except requests.RequestException as exc:
            log(f"  echec reseau, reessaiera au prochain passage : {exc}")
            continue
        if r.status_code != 200:
            log(f"  echec ({r.status_code}) : {r.text[:300]}")
            if r.status_code == 422:
                # fichier illisible/mal forme : pas la peine de reessayer a l'identique
                state[path.name] = {"mtime": mtime, "status": "echec"}
                save_state(state)
            continue
        result = r.json()
        log(f"  ok : {result['kind']} du {result['observed_date']} "
           f"({result['stations_created']} nouvelle(s) station(s), {result['stations_updated']} mise(s) a jour)")
        state[path.name] = {"mtime": mtime, "status": "ingere"}
        save_state(state)

    return 0


if __name__ == "__main__":
    sys.exit(main())
