"""Prévisions (Module 3) : ingestion des fichiers WRF déposés par l'ANAM et consultation des
résumés journaliers par zone (température, précipitations, vent, humidité), avec un accès
étendu ou au cas par cas à n'importe quelle variable du fichier source (242 au total)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import forecast_jobs, module3_bridge as bridge, storage
from ..config import get_settings
from ..db import get_db
from ..models import User
from ..models_content import ForecastRun, MediaStatus, Zone, ZoneForecast
from ..rbac import require_permission
from ..schemas_content import (
    ForecastIngestRequest,
    ForecastRunOut,
    RawVariablesResponse,
    WrfVariableOut,
    ZoneForecastOut,
)
from .common import get_or_404, safe_filename

router = APIRouter(prefix="/forecasts", tags=["Prévisions (Module 3)"])


def _source_path(source_file: str) -> Path:
    base = Path(get_settings().wrf_incoming_dir)
    if not base.is_absolute():
        base = (Path(__file__).resolve().parents[2] / base).resolve()
    return base / safe_filename(source_file)


def _run_out(run: ForecastRun) -> ForecastRunOut:
    return ForecastRunOut(id=run.id, source_file=run.source_file, domain=run.domain,
                          forecast_date=run.forecast_date, status=run.status, error=run.error,
                          zones_done=run.zones_done, zones_skipped=run.zones_skipped,
                          created_at=run.created_at, finished_at=run.finished_at,
                          source_available=_source_path(run.source_file).exists())


def _zone_forecast_out(zf: ZoneForecast, zone_name: str, fields: str) -> ZoneForecastOut:
    return ZoneForecastOut(
        id=zf.id, run_id=zf.run_id, zone_id=zf.zone_id, zone_name=zone_name,
        forecast_date=zf.forecast_date, distance_km=zf.distance_km,
        temp_min_c=zf.temp_min_c, temp_max_c=zf.temp_max_c, temp_mean_c=zf.temp_mean_c,
        precip_total_mm=zf.precip_total_mm, wind_speed_mean_ms=zf.wind_speed_mean_ms,
        wind_speed_max_ms=zf.wind_speed_max_ms, humidity_mean_pct=zf.humidity_mean_pct,
        extended=zf.extended if fields == "extended" else None,
        audio_status=zf.audio_status, audio_url=storage.media_url(zf.audio_mos_path),
    )


def _resolve_zone(db: Session, zone_id: str | None, zone_name: str | None) -> Zone:
    if not zone_id and not zone_name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Préciser zone_id ou zone_name.")
    stmt = select(Zone)
    stmt = stmt.where(Zone.id == zone_id) if zone_id else stmt.where(func.lower(Zone.name) == zone_name.lower())
    zone = db.scalar(stmt)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Zone introuvable.")
    return zone


@router.get("/incoming", response_model=list[str])
def list_incoming_files(_: User = Depends(require_permission("content:manage"))):
    """Fichiers wrfout (bruts) ou dossiers "WEBGIS" par date cible (`<AAAA-MM-JJ>`, un fichier par
    échéance horaire, domaine d02 uniquement -- voir module3/wrf_reader.py:is_webgis_format)
    présents dans le dossier d'arrivée (`wrf_incoming_dir`), pas encore forcément ingérés. Un
    dossier est signalé par un '/' final dans la réponse ; passer son nom SANS ce '/' comme
    `filename` à `POST /forecasts/ingest` (les deux formes sont acceptées, le '/' final est
    ignoré)."""
    d = Path(get_settings().wrf_incoming_dir)
    if not d.is_absolute():
        d = (Path(__file__).resolve().parents[2] / d).resolve()
    if not d.is_dir():
        return []
    return sorted((p.name + "/") if p.is_dir() else p.name for p in d.iterdir())


@router.post("/ingest", response_model=ForecastRunOut, status_code=status.HTTP_202_ACCEPTED)
def ingest_forecast(body: ForecastIngestRequest, background: BackgroundTasks,
                    user: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Lance l'extraction des prévisions par zone à partir d'un fichier wrfout ou d'un dossier de
    run "WEBGIS" par date cible (voir `GET /forecasts/incoming`) du dossier d'arrivée. Réponse
    immédiate (`status=processing`) ; relire `GET /forecasts/runs/{id}` jusqu'à `ready`/`failed`.
    Domaine déduit du nom (`wrfout_d02_...` -> `d02` ; un dossier "WEBGIS" (`<AAAA-MM-JJ>`) est
    toujours en domaine `d02`, seul domaine retenu pour ce format -- voir module3/README.md).

    Un dossier "WEBGIS" nommé par sa date cible (`<AAAA-MM-JJ>`) REMPLACE une ingestion précédente
    pour cette même date plutôt que de la refuser (409) : `auto_sync_wrf_incoming.py` resynchronise
    une date quand un run plus récent la couvre (décision ANAM : "le run le plus récent gagne"),
    et une nouvelle ingestion doit alors remplacer l'ancienne, pas s'y ajouter en double. Un fichier
    wrfout brut classique garde le comportement historique (409 si déjà ingéré -- un nom de fichier
    répété est une vraie erreur dans ce cas, jamais une resynchronisation voulue)."""
    name = safe_filename(body.filename.rstrip("/"))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
        domain = "d02"
        existing = db.scalar(select(ForecastRun).where(ForecastRun.source_file == name))
        if existing is not None:
            db.delete(existing)  # cascade -> ZoneForecast associés (voir models_content.py)
            db.commit()
    else:
        parts = name.split("_")
        domain = parts[1] if len(parts) > 1 and parts[1].startswith("d") else "?"
    run = ForecastRun(source_file=name, domain=domain, created_by=user.id, status=MediaStatus.processing)
    db.add(run)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce fichier a déjà été ingéré.") from None
    background.add_task(forecast_jobs.run_forecast_ingest, run.id)
    return _run_out(run)


@router.get("/runs", response_model=list[ForecastRunOut])
def list_runs(limit: int = Query(default=20, ge=1, le=100),
             _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    """Historique des ingestions, de la plus récente à la plus ancienne."""
    runs = db.scalars(select(ForecastRun).order_by(ForecastRun.created_at.desc()).limit(limit)).all()
    return [_run_out(r) for r in runs]


@router.get("/runs/{run_id}", response_model=ForecastRunOut)
def get_run(run_id: str, _: User = Depends(require_permission("content:manage")), db: Session = Depends(get_db)):
    return _run_out(get_or_404(db, ForecastRun, run_id, "Ingestion"))


@router.get("", response_model=list[ZoneForecastOut])
def list_forecasts(
    zone_id: str | None = Query(default=None, description="Identifiant exact d'une zone (voir GET /zones)"),
    zone_name: str | None = Query(default=None, description="Nom exact d'une commune/région (ex. \"Kaya\"), insensible à la casse -- alternative à zone_id quand on ne le connaît pas"),
    pilot_only: bool = Query(default=False, description="Seulement les 5 communes pilotes, comme GET /zones?pilot_only"),
    forecast_date: str | None = Query(default=None, description="AAAA-MM-JJ"),
    fields: Literal["core", "extended"] = Query(default="core", description="\"core\" (température/pluie/vent/humidité, par défaut) ou \"extended\" (en plus : nébulosité, rayonnement, sol... -- voir GET /forecasts/variables)"),
    db: Session = Depends(get_db),
):
    """Résumés journaliers par zone. Public, comme les autres contenus de référence.

    Trois façons de choisir les zones, combinables avec `forecast_date` :
    - rien -> toutes les zones qui ont une prévision enregistrée (jusqu'à 351 communes si tout le
      pays a été ingéré, voir `module3/README.md`) ;
    - `pilot_only=true` -> seulement les 5 communes pilotes ;
    - `zone_id=...` (identifiant obtenu via `GET /zones`) ou `zone_name=...` (nom exact, ex. "Kaya")
      -> une seule zone. `zone_name` évite d'avoir à connaître l'identifiant à l'avance.

    `fields` choisit le NIVEAU de détail renvoyé (pas les zones) : `core` (par défaut, les 4
    indicateurs habituels) ou `extended` (les mêmes + nébulosité/rayonnement/sol...). Pour une
    variable précise qui n'est dans aucun des deux, ou pour TOUTES les 242 variables du fichier,
    voir `GET /forecasts/variables` (catalogue) et `GET /forecasts/raw` (valeurs à la demande).

    Sans `forecast_date`, renvoie TOUTES les prévisions enregistrées (pas seulement les plus
    récentes) : si plusieurs fichiers ont été ingérés pour des jours différents, filtrer par date
    ou trier côté client."""
    stmt = select(ZoneForecast, Zone.name).join(Zone, Zone.id == ZoneForecast.zone_id)
    if zone_id:
        stmt = stmt.where(ZoneForecast.zone_id == zone_id)
    if zone_name:
        stmt = stmt.where(func.lower(Zone.name) == zone_name.lower())
    if pilot_only:
        stmt = stmt.where(Zone.is_pilot.is_(True))
    if forecast_date:
        stmt = stmt.where(ZoneForecast.forecast_date == forecast_date)
    stmt = stmt.order_by(ZoneForecast.forecast_date.desc(), Zone.name)
    rows = db.execute(stmt).all()
    return [_zone_forecast_out(zf, name, fields) for zf, name in rows]


@router.get("/variables", response_model=list[WrfVariableOut])
def list_variables(_: User = Depends(require_permission("content:manage"))):
    """Catalogue complet des 242 variables du format de sortie WRF (nom, description, unité,
    dimensions), annotées `in_core`/`in_extended` selon qu'elles sont déjà résumées par
    `GET /forecasts` (`fields=core`/`extended`) ou seulement accessibles à la demande via
    `GET /forecasts/raw`. Fixe (ne lit aucun fichier) : le schéma de sortie WRF ne change pas
    d'un fichier à l'autre."""
    return bridge.list_variables()


@router.get("/raw", response_model=RawVariablesResponse)
def raw_forecast_variables(
    run_id: str = Query(description="Identifiant de l'ingestion (voir GET /forecasts/runs) -- détermine quel fichier source relire"),
    zone_id: str | None = Query(default=None, description="Identifiant de la zone (voir GET /zones)"),
    zone_name: str | None = Query(default=None, description="Nom exact de la zone, alternative à zone_id"),
    variable: list[str] = Query(description="Nom(s) de variable (voir GET /forecasts/variables) ; répéter le paramètre pour en demander plusieurs, ou passer \"all\" pour les 242"),
    level: int | None = Query(default=None, description="Index de niveau pour une variable à 4 dimensions (profil vertical ou niveau de sol) ; omis pour une variable de surface simple"),
    user: User = Depends(require_permission("content:manage")),
    db: Session = Depends(get_db),
):
    """Valeurs horaires BRUTES (pas de résumé pré-calculé) d'une ou plusieurs variables, à la
    demande, directement depuis le fichier WRF source -- qui doit encore exister dans
    `wrf_incoming_dir` (il n'est pas gardé en base, voir `module3/README.md`). Plus lent que
    `GET /forecasts` (relit le fichier), mais donne accès à n'importe laquelle des 242 variables,
    pas seulement celles déjà résumées."""
    run = get_or_404(db, ForecastRun, run_id, "Ingestion")
    zone = _resolve_zone(db, zone_id, zone_name)

    path = _source_path(run.source_file)
    if path.is_dir():
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Valeurs brutes non disponibles pour un run \"WEBGIS\" (plusieurs "
                            "fichiers, un par échéance horaire -- voir module3/README.md) pour "
                            "l'instant : utiliser GET /forecasts (résumé déjà calculé) pour ce run.")
    if not path.is_file():
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Fichier source de cette ingestion introuvable ({run.source_file}) -- "
                            "a sans doute été nettoyé de wrf_incoming_dir depuis.")
    if zone.latitude is None or zone.longitude is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Cette zone n'a pas de coordonnées.")

    variables = [v["name"] for v in bridge.list_variables()] if variable == ["all"] else variable
    raw = bridge.raw_variables(path, zone.latitude, zone.longitude, variables, level)
    errors = raw.pop("_errors", {})
    return RawVariablesResponse(zone_id=zone.id, zone_name=zone.name, forecast_date=run.forecast_date,
                                results=raw, errors=errors)
