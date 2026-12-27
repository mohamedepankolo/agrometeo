"""Ingestion d'un export de stations météo (Module 2) : GeoJSON (échantillon d'origine) ou Excel
officiel (`.xlsx`, format réel reçu de l'ANAM, voir module2/README.md) -- déduit de l'extension.

Contrairement au Module 3 (fichier WRF de plusieurs Go, tâche de fond), un export fait quelques
dizaines de Ko : l'ingestion est synchrone, directement dans la requête HTTP.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import media_jobs
from . import module2_bridge as bridge
from .models_content import MediaStatus, Station, StationObservation

_FIELD_BY_KIND = {
    "temperature": {"tmin": "temp_min_c", "tmax": "temp_max_c"},
    "pluviometrie": {"value": "rainfall_mm"},
    "humidite": {"umin": "humidity_min_pct", "umax": "humidity_max_pct"},
}


def _find_or_create_station(db: Session, record: dict) -> Station:
    """Rattache un relevé à sa station : d'abord par `external_id` (code stable du format Excel
    officiel, voir module2/README.md), sinon par nom (format GeoJSON, ou première apparition
    d'une station). Si une station déjà connue par son nom reçoit maintenant un `external_id` ou
    un `station_kind` qu'elle n'avait pas encore, on le complète plutôt que de l'ignorer.

    Deux stations différentes peuvent partager le même nom affiché avec des `external_id`
    différents (ex. "Bobo-Dioulasso", voir module2/README.md) : le repli par nom ne doit alors
    PAS les fusionner -- sinon un deuxième relevé le même jour pour la "même" station au sens du
    nom finit en doublon (station_id, observed_date) au moment du commit. On ne réutilise une
    station trouvée par son nom que si elle n'a pas déjà un `external_id` différent du nôtre ; la
    nouvelle station créée dans ce cas a son nom complété du code (`Station.name` est unique en
    base), voir plus bas."""
    external_id = record.get("external_id")
    station = None
    if external_id:
        station = db.scalar(select(Station).where(Station.external_id == external_id))
    if station is None:
        by_name = db.scalar(select(Station).where(Station.name == record["station"]))
        if by_name is not None and not (external_id and by_name.external_id and by_name.external_id != external_id):
            station = by_name
    if station is None:
        name = record["station"]
        if external_id and db.scalar(select(Station).where(Station.name == name)) is not None:
            # Même nom, code différent (ex. "Bobo-Dioulasso", voir module2/README.md) : `name` a
            # une contrainte d'unicité en base -- on le complète du code pour rester créable sans
            # fusionner à tort avec l'autre station du même nom.
            name = f"{name} ({external_id})"
        station = Station(name=name, latitude=record["latitude"], longitude=record["longitude"],
                          external_id=external_id, station_kind=record.get("station_kind"))
        db.add(station)
        db.flush()  # obtenir station.id avant de créer l'observation qui y pointe
    else:
        if external_id and not station.external_id:
            station.external_id = external_id
        if record.get("station_kind") and not station.station_kind:
            station.station_kind = record["station_kind"]
    return station


def ingest_file(db: Session, path: Path) -> dict:
    """Ingère un export (GeoJSON ou Excel officiel, déduit de l'extension) : crée les stations
    inconnues, met à jour (ou crée) l'observation du jour pour chacune. Renvoie
    `{"kind", "observed_date", "stations_created", "stations_updated"}`."""
    export = bridge.read_export_xlsx(path) if path.suffix.lower() == ".xlsx" else bridge.read_export(path)
    kind, date, records = export["kind"], export["date"], export["records"]
    fields = _FIELD_BY_KIND[kind]

    created = updated = 0
    pending: dict[str, StationObservation] = {}  # station_id -> observation déjà vue DANS ce fichier
    station_names: dict[str, str] = {}
    # (la session a autoflush=False (voir app/db.py) : un select() ne voit pas un `add()` du même
    # fichier pas encore flushé -- un doublon (ex. ligne dupliquée dans l'export) créerait donc un
    # 2e INSERT pour la même (station_id, observed_date) et ferait échouer la contrainte d'unicité
    # au commit, plutôt que de mettre à jour le même relevé)
    for record in records:
        station = _find_or_create_station(db, record)
        station_names[station.id] = station.name

        obs = pending.get(station.id)
        if obs is None:
            obs = db.scalar(select(StationObservation).where(
                StationObservation.station_id == station.id, StationObservation.observed_date == date))
        if obs is None:
            obs = StationObservation(station_id=station.id, observed_date=date)
            db.add(obs)
            created += 1
        else:
            updated += 1
        pending[station.id] = obs
        for source_key, column in fields.items():
            setattr(obs, column, record[source_key])
        # Audio mooré "météo du point" : ce relevé vient de changer (nouvelle variable ou valeur
        # mise à jour), l'éventuel audio déjà généré ne correspond plus -- à régénérer (déclenché
        # après le commit, même principe que forecast_jobs._enqueue_audio_for_run).
        obs.audio_status, obs.audio_mos_path, obs.audio_error = MediaStatus.processing, None, None

    db.commit()
    for station_id, obs in pending.items():
        media_jobs.run_station_observation_audio(obs.id, station_names[station_id])
    return {"kind": kind, "observed_date": date, "stations_created": created, "stations_updated": updated}
