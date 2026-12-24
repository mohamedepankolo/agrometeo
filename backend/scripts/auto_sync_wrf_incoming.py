"""Synchronisation des fichiers WRF réels (Module 3) depuis le dépôt partagé CITADEL
(`/home/data/prevision/<AAAAMMJJ>/<00h|12h>/wrfout_d02_*.nc`, déposés par
`/home/data/prevision/wrfdownload.sh`) vers `wrf_incoming_dir`
(`/home/citadelle/anam-data/wrf_incoming/` par défaut), le seul dossier que le conteneur
anam-backend voit réellement (monté sur `/data/wrf_incoming`).

Format et contenu réels d'un dossier de run (constaté le 2026-12-24 sur `20261215/00h`, 156
fichiers) -- bien plus riche que les 3 échantillons d'origine ne le laissaient penser :
  - DEUX domaines mélangés dans le même dossier (`wrfout_d01_...` ET `wrfout_d02_...`) -- d01
    (9 km, région élargie Burkina + voisins) et d02 (3 km, centré Burkina -- même résolution que
    les échantillons d'origine, voir module3/README.md). **Décision ANAM (2026-12-24) : on ne
    retient que d02**, plus précis par commune.
  - Chaque run couvre PLUSIEURS JOURS calendaires (ex. 00h du 15/12 -> échéances du 15 au 18/12,
    ~78 h de délai), pas un seul comme supposé au départ -- et un jeu de variables reprocédé
    ("WEBGIS" : lat/lon à la place de XLAT/XLONG, pas de PSFC, RH seulement par niveau de
    pression, un fichier par échéance horaire) -- voir module3/wrf_reader.py:is_webgis_format.

Conséquence : une même date calendaire peut être couverte par PLUSIEURS runs différents (un run
ancien à longue échéance, un run plus récent à échéance courte -- donc plus fiable). **Décision
ANAM (2026-12-24) : le run le plus récent gagne** -- ce script synchronise donc par DATE CIBLE
(pas par dossier de run) : `wrf_incoming_dir/<AAAA-MM-JJ>/` reçoit toujours les fichiers d02 du
run le PLUS RÉCENT disponible pour cette date, et est réécrit (remplacé) si un run encore plus
récent fournit ensuite de meilleures données pour la même date. `POST /forecasts/ingest` avec
`filename=<AAAA-MM-JJ>` (voir routers/forecasts.py) remplace alors l'ingestion précédente pour
cette date plutôt que de la dupliquer.

Fenêtre glissante (AUTO_SYNC_WRF_LOOKBACK_DAYS, 4 jours par défaut) : ne regarde JAMAIS tout
l'historique (`/home/data/prevision/` en contient depuis fin octobre) -- seulement les derniers
jours, pour ne synchroniser que des prévisions pertinentes (passées = inutiles) et ne jamais
retélécharger ~100 Go de vieux runs d'un coup (régression trouvée et corrigée le 2026-12-24 : la
première version de ce script, sans fenêtre ni filtre de domaine, avait commencé à tout
recopier -- tuée avant d'avoir rempli le disque, mais jamais déployée ainsi).

Un (run, date) n'est copié que si "stable" (aucun de ses fichiers modifié depuis
AUTO_SYNC_WRF_STABLE_SECONDS, 5 minutes par défaut) pour éviter de copier une date encore en
cours de dépôt par wrfdownload.sh (rsync). État persisté (AUTO_SYNC_WRF_STATE) pour ne jamais
recopier une date déjà synchronisée depuis un run au moins aussi récent.

Tourne en tant qu'utilisateur hôte `citadelle` (accès lecture déjà vérifié sur `/home/data/`),
chaîné dans `run.sh` AVANT `auto_ingest_wrf.py` (inchangé, appelle toujours juste l'API) -- même
cron que l'ingestion existante, pas de nouvel horaire à caler.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from datetime import date, timedelta
from pathlib import Path

SOURCE_DIR = Path(os.environ.get("ANAM_WRF_SOURCE_DIR", "/home/data/prevision"))
DEST_DIR = Path(os.environ.get("ANAM_WRF_INCOMING_DIR", "/home/citadelle/anam-data/wrf_incoming"))
STATE_PATH = Path(os.environ.get("AUTO_SYNC_WRF_STATE", str(Path(__file__).resolve().parent / "state_wrf_sync.json")))
STABLE_SECONDS = int(os.environ.get("AUTO_SYNC_WRF_STABLE_SECONDS", "300"))
LOOKBACK_DAYS = int(os.environ.get("AUTO_SYNC_WRF_LOOKBACK_DAYS", "4"))

_FILE_RE = re.compile(r"wrfout_d02_(\d{4}-\d{2}-\d{2})_\d{2}-\d{2}-\d{2}\.nc")


def log(msg: str) -> None:
    from datetime import datetime, timezone

    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


def load_state() -> dict:
    if STATE_PATH.is_file():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state), encoding="utf-8")


def _is_stable(files: list[Path]) -> bool:
    now = time.time()
    return all(now - f.stat().st_mtime > STABLE_SECONDS for f in files)


def _run_dirs_in_window() -> list[tuple[int, Path]]:
    """[(clé_chronologique, dossier_run)], triés du plus ancien au plus récent, limités à
    AUTO_SYNC_WRF_LOOKBACK_DAYS jours en arrière -- jamais tout l'historique."""
    cutoff = int((date.today() - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d"))
    out = []
    for day_dir in SOURCE_DIR.iterdir():
        if not (day_dir.is_dir() and day_dir.name.isdigit() and len(day_dir.name) == 8):
            continue
        day_num = int(day_dir.name)
        if day_num < cutoff:
            continue
        for run_dir in day_dir.iterdir():
            if run_dir.is_dir() and run_dir.name in ("00h", "12h"):
                run_key = day_num * 100 + (0 if run_dir.name == "00h" else 12)
                out.append((run_key, run_dir))
    return sorted(out, key=lambda t: t[0])


def main() -> int:
    if not SOURCE_DIR.is_dir():
        log(f"dossier source introuvable, rien a faire : {SOURCE_DIR}")
        return 0

    state = load_state()
    synced = 0
    for run_key, run_dir in _run_dirs_in_window():
        by_date: dict[str, list[Path]] = {}
        for f in run_dir.glob("wrfout_d02_*.nc"):
            m = _FILE_RE.match(f.name)
            if m:
                by_date.setdefault(m.group(1), []).append(f)

        for target_date, files in by_date.items():
            known = state.get(target_date)
            if known is not None and known["run_key"] >= run_key:
                continue  # deja synchronise depuis un run au moins aussi recent
            if not _is_stable(files):
                log(f"{target_date} (run {run_dir.parent.name}/{run_dir.name}) : fichiers "
                    "recents (depot en cours probable), on attend")
                continue

            dest = DEST_DIR / target_date
            shutil.rmtree(dest, ignore_errors=True)  # remplace l'eventuelle ancienne version (run plus ancien)
            dest.mkdir(parents=True)
            for f in sorted(files):
                shutil.copy2(f, dest / f.name)
            state[target_date] = {"run_key": run_key, "file_count": len(files)}
            save_state(state)
            synced += 1
            log(f"{target_date} : {len(files)} fichier(s) depuis {run_dir.parent.name}/{run_dir.name} "
                f"copie(s) vers {dest}")

    if not synced:
        log("rien de nouveau a synchroniser")
    return 0


if __name__ == "__main__":
    sys.exit(main())
