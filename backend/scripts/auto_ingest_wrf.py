"""Automatisation de l'ingestion des fichiers WRF (Module 3) : jusqu'ici entièrement manuelle
(déposer un fichier dans `wrf_incoming_dir`, puis appeler `POST /forecasts/ingest` à la main pour
chacun). Ce script fait juste ça automatiquement, en appelant l'API HTTP déployée -- aucun accès
direct à la base ou au code applicatif, donc aucune dépendance lourde (pas de netCDF4/torch ici) :
seulement `requests` et `pyotp`.

Ne fait rien de spécial : liste les fichiers déjà présents dans `wrf_incoming_dir`
(`GET /forecasts/incoming`), compare aux ingestions déjà connues (`GET /forecasts/runs`), et lance
`POST /forecasts/ingest` pour chaque fichier qui n'a encore aucune ingestion associée. Pensé pour
tourner périodiquement via une tâche cron (de l'utilisateur `citadelle`, pas root -- n'installe ni
ne modifie rien au niveau système) :

    */10 * * * * /home/citadelle/anam-data/auto_ingest/venv/bin/python3 \
        /home/citadelle/anam-data/auto_ingest/auto_ingest_wrf.py \
        >> /home/citadelle/anam-data/auto_ingest.log 2>&1

Variables d'environnement -- BASE_URL/EMAIL ont une valeur par défaut adaptée au déploiement
CITADEL, mais le mot de passe et le secret 2FA n'ont volontairement AUCUN défaut (jamais
d'identifiant en dur dans un script versionné) : à définir sur la machine qui exécute le cron,
jamais dans ce fichier ni dans le dépôt.
  ANAM_API_BASE_URL      (défaut: http://127.0.0.1:8000)
  ANAM_ADMIN_EMAIL       (défaut: admin@anam-demo.bf)
  ANAM_ADMIN_PASSWORD    (obligatoire)
  ANAM_ADMIN_TOTP_SECRET (obligatoire)
"""
from __future__ import annotations

import os
import sys

import pyotp
import requests

BASE_URL = os.environ.get("ANAM_API_BASE_URL", "http://127.0.0.1:8000")
ADMIN_EMAIL = os.environ.get("ANAM_ADMIN_EMAIL", "admin@anam-demo.bf")
ADMIN_PASSWORD = os.environ["ANAM_ADMIN_PASSWORD"]
ADMIN_TOTP_SECRET = os.environ["ANAM_ADMIN_TOTP_SECRET"]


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


def main() -> int:
    token = login()
    headers = {"Authorization": f"Bearer {token}"}

    incoming = requests.get(f"{BASE_URL}/forecasts/incoming", headers=headers, timeout=20).json()
    runs = requests.get(f"{BASE_URL}/forecasts/runs", headers=headers, params={"limit": 100}, timeout=20).json()
    already_known = {run["source_file"] for run in runs}

    # Un dossier de run "WEBGIS" (plusieurs fichiers, un par echeance -- voir
    # module3/wrf_reader.py:is_webgis_format) est signale par un '/' final dans /forecasts/incoming
    # (voir routers/forecasts.py) ; ForecastRun.source_file le stocke sans ce '/'.
    incoming_names = sorted({f.rstrip("/") for f in incoming})
    todo = [f for f in incoming_names if f not in already_known]
    if not todo:
        log(f"rien à faire ({len(incoming)} fichier(s) dans wrf_incoming_dir, tous déjà ingérés)")
        return 0

    for filename in todo:
        log(f"ingestion : {filename}")
        r = requests.post(f"{BASE_URL}/forecasts/ingest", json={"filename": filename}, headers=headers, timeout=30)
        if r.status_code != 202:
            log(f"  echec du lancement ({r.status_code}) : {r.text[:300]}")
            continue
        run_id = r.json()["id"]

        import time

        for _ in range(30):  # extraction locale rapide (< 1s/zone) : 30 x 2s est largement assez
            time.sleep(2)
            run = requests.get(f"{BASE_URL}/forecasts/runs/{run_id}", headers=headers, timeout=20).json()
            if run["status"] in ("ready", "failed"):
                break
        else:
            log(f"  toujours en cours après 60s (run {run_id}), on continue sans attendre")
            continue

        if run["status"] == "failed":
            log(f"  echec : {run.get('error')}")
        else:
            log(f"  ok : {run['forecast_date']}, {run['zones_done']} zones ({run['zones_skipped']} hors domaine)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
