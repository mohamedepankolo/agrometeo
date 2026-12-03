"""Ingestion d'un export de stations météo (Module 2) : GeoJSON (échantillon d'origine) ou Excel
officiel (`.xlsx`, format réel reçu de l'ANAM, voir module2/README.md) -- déduit de l'extension.

Contrairement au Module 3 (fichier WRF de plusieurs Go, tâche de fond), un export fait quelques
dizaines de Ko : l'ingestion est synchrone, directement dans la requête HTTP.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import module2_bridge as bridge
from .models_content import Station, StationObservation

_FIELD_BY_KIND = {
    "temperature": {"tmin": "temp_min_c", "tmax": "temp_max_c"},
    "pluviometrie": {"value": "rainfall_mm"},
    "humidite": {"umin": "humidity_min_pct", "umax": "humidity_max_pct"},
}


def _find_or_create_station(db: Session, record: dict) -> Station:
    """Rattache un relevé à sa station : d'abord par `external_id` (code stable du format Excel
    officiel, voir module2/README.md), sinon par nom (format GeoJSON, ou première apparition
    d'une station). Si une station déjà connue par son nom reçoit maintenant un `external_id` ou
    un `station_kind` qu'elle n'avait pas encore, on le complète plutôt que de l'ignorer."""
    external_id = record.get("external_id")
    station = None
    if external_id:
        station = db.scalar(select(Station).where(Station.external_id == external_id))
    if station is None:
        station = db.scalar(select(Station).where(Station.name == record["station"]))
    if station is None:
        station = Station(name=record["station"], latitude=record["latitude"], longitude=record["longitude"],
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
    for record in records:
        station = _find_or_create_station(db, record)

        obs = db.scalar(select(StationObservation).where(
            StationObservation.station_id == station.id, StationObservation.observed_date == date))
        if obs is None:
            obs = StationObservation(station_id=station.id, observed_date=date)
            db.add(obs)
            created += 1
        else:
            updated += 1
        for source_key, column in fields.items():
            setattr(obs, column, record[source_key])

    db.commit()
    return {"kind": kind, "observed_date": date, "stations_created": created, "stations_updated": updated}
