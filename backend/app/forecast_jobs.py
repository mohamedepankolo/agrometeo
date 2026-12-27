"""Tâche de fond : extraction des prévisions par zone à partir d'un fichier WRF (Module 3).

Contrairement au Module 1 (réseau + ffmpeg, 1 à 3 minutes), l'extraction WRF est une lecture
locale rapide (moins d'une seconde par zone) : passer par une tâche de fond évite surtout de
bloquer la requête HTTP le temps d'itérer sur toutes les zones.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from sqlalchemy import select

from . import media_jobs
from . import module3_bridge as bridge
from .config import get_settings
from .db import new_session
from .models import utcnow
from .models_content import ForecastRun, MediaStatus, Zone, ZoneForecast

log = logging.getLogger("backend.forecasts")

# Deux ingestions ne doivent jamais tourner en même temps : constaté le 2026-12-24 sur CITADEL avec
# le format "WEBGIS" (plusieurs dizaines de fichiers ouverts à la fois par ingestion, voir
# module3/wrf_reader.py) -- des tâches de fond concurrentes (FastAPI BackgroundTasks, threadpool
# partagé) ouvrant chacune des dizaines de fichiers netCDF4/HDF5 en parallèle font planter la
# bibliothèque HDF5 ("RuntimeError: NetCDF: HDF error", y compris à l'ouverture d'un tout nouveau
# fichier) -- HDF5 n'est pas fiable sous accès concurrent multi-thread dans le même processus. Un
# simple verrou global sérialise les ingestions (quelques dizaines de secondes à quelques minutes
# chacune, en tâche de fond : une file d'attente est largement acceptable, pas de corruption).
_ingest_lock = threading.Lock()


def run_forecast_ingest(run_id: str) -> None:
    db = new_session()
    try:
        run = db.get(ForecastRun, run_id)
        if run is None:
            return
        try:
            with _ingest_lock:
                _ingest(db, run)
            run.status = MediaStatus.ready
        except Exception as exc:  # noqa: BLE001 — l'erreur est rapportée au client, pas perdue
            log.exception("ingestion WRF échouée (run %s, fichier %s)", run.id, run.source_file)
            run.status = MediaStatus.failed
            run.error = f"{type(exc).__name__}: {exc}"[:500]
        run.finished_at = utcnow()
        db.commit()
        if run.status == MediaStatus.ready:
            _enqueue_audio_for_run(db, run.id)
    finally:
        db.close()


def _enqueue_audio_for_run(db, run_id: str) -> None:
    """Audio mooré "météo du point" (carte de l'app), pour chaque zone de ce run -- généré d'emblée
    pour toutes les zones (jusqu'à 351), aucun endpoint ne le déclenche à la demande : l'app lit
    directement `audio_url` une fois prêt (`GET /forecasts`, public), même pour un utilisateur non
    connecté. `_enqueue` (media_jobs.py) est non bloquant : ce qui suit ne fait qu'empiler jusqu'à
    351 tâches sur la file à 2 workers dédiés, sans attendre qu'elles tournent."""
    rows = db.execute(select(ZoneForecast.id, Zone.name).join(Zone, Zone.id == ZoneForecast.zone_id)
                      .where(ZoneForecast.run_id == run_id)).all()
    for zone_forecast_id, zone_name in rows:
        media_jobs.run_zone_forecast_audio(zone_forecast_id, zone_name)


def _resolve_source(settings, source_file: str) -> Path | list[Path]:
    """Résout `ForecastRun.source_file` vers soit un fichier wrfout brut unique, soit la liste
    triée des fichiers d'un run "WEBGIS" (un dossier `wrf_incoming_dir/<source_file>/` contenant un
    fichier par échéance horaire -- voir module3/wrf_reader.py:is_webgis_format). `Path(...).name` :
    isole le nom (sans répertoire) -- `source_file` vient à l'origine d'une entrée utilisateur
    (POST /forecasts/ingest) ; un nom avec '..' ou un chemin absolu ne doit jamais désigner un
    fichier/dossier hors de wrf_incoming_dir."""
    base = Path(settings.wrf_incoming_dir)
    if not base.is_absolute():
        base = (Path(__file__).resolve().parents[1] / base).resolve()
    candidate = base / Path(source_file).name
    if candidate.is_dir():
        files = sorted(candidate.glob("*.nc"))
        if not files:
            raise FileNotFoundError(f"Dossier de run vide dans wrf_incoming_dir : {source_file}")
        return files
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"Fichier ou dossier de run introuvable dans wrf_incoming_dir : {source_file}")


def _ingest(db, run: ForecastRun) -> None:
    settings = get_settings()
    source = _resolve_source(settings, run.source_file)

    zones = [z for z in db.scalars(select(Zone)) if z.latitude is not None and z.longitude is not None]
    if not zones:
        run.zones_skipped = 0
        run.forecast_date = bridge.run_date(source)
        return

    zone_inputs = {z.id: {"lat": z.latitude, "lon": z.longitude, "geometry": z.geometry} for z in zones}
    summaries = bridge.daily_summaries_for_zones(source, zone_inputs)
    by_id = {z.id: z for z in zones}

    done = skipped = 0
    forecast_date = None
    for zone_id, summary in summaries.items():
        forecast_date = summary["forecast_date"]
        if summary["distance_km"] > settings.wrf_max_distance_km:
            skipped += 1
            continue
        existing = db.scalar(select(ZoneForecast).where(ZoneForecast.run_id == run.id, ZoneForecast.zone_id == zone_id))
        row = existing or ZoneForecast(run_id=run.id, zone_id=zone_id)
        row.forecast_date = summary["forecast_date"]
        row.distance_km = summary["distance_km"]
        row.temp_min_c = summary["temp_min_c"]
        row.temp_max_c = summary["temp_max_c"]
        row.temp_mean_c = summary["temp_mean_c"]
        row.precip_total_mm = summary["precip_total_mm"]
        row.wind_speed_mean_ms = summary["wind_speed_mean_ms"]
        row.wind_speed_max_ms = summary["wind_speed_max_ms"]
        row.humidity_mean_pct = summary["humidity_mean_pct"]
        row.extended = summary.get("extended") or None
        # Les indicateurs ont pu changer (re-ingestion d'une même date -- "le run le plus récent
        # gagne", voir POST /forecasts/ingest) : l'éventuel audio déjà généré pour cette ligne ne
        # correspond plus, à regénérer (déclenché après le commit, voir _enqueue_audio_for_run).
        row.audio_status, row.audio_mos_path, row.audio_error = MediaStatus.processing, None, None
        if existing is None:
            db.add(row)
        done += 1

    run.zones_done, run.zones_skipped, run.forecast_date = done, skipped, forecast_date
