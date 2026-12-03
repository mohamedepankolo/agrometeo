"""Lecture des exports Excel officiels de stations météo de l'ANAM (Module 2, format réel).

Reçus de Steve SANKARA le 2026-12-03, en remplacement/complément de l'échantillon GeoJSON
d'origine (voir `geojson_reader.py` et module2/README.md) : un fichier par variable, un jour par
fichier, une feuille ("Sheet1") avec une ligne par station. Colonnes communes aux 3 fichiers :
`EG_GH_ID` (code stable de station, ex. "200078W" -- absent du format GeoJSON), `YEAR`, `MONTH`,
`DAY`, `Stations` (nom), `Longitude`, `Latitude`, `Type` (type de capteur : ADCON/CLASSIQUE/
PULSONIC). Puis, selon le fichier :
- pluviométrie : `PARAMETER` (toujours "RR"), `VALUE` (mm, cumul du jour)
- température : `TMIN`, `TMAX` (°C)
- humidité relative : `UMIN`, `UMAX` (%)

La variable est déduite des colonnes présentes (voir `detect_kind`), pas du nom de fichier --
même principe que `geojson_reader.detect_kind`, la convention de nommage de qui exporte
(`ExportRR_AAAAMMJJ.xlsx`...) n'étant pas garantie.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from openpyxl import load_workbook

Kind = Literal["temperature", "pluviometrie", "humidite"]

_KIND_COLUMNS: dict[Kind, tuple[str, ...]] = {
    "temperature": ("TMIN", "TMAX"),
    "humidite": ("UMIN", "UMAX"),
    "pluviometrie": ("VALUE",),
}


def detect_kind(columns: set[str]) -> Kind:
    for kind, keys in _KIND_COLUMNS.items():
        if all(k in columns for k in keys):
            return kind
    raise ValueError(f"Variable non reconnue dans les colonnes : {sorted(columns)}")


def read_export(path: Path) -> dict:
    """Lit un export Excel de stations. Renvoie `{"kind", "date", "records"}` où `records` est une
    liste de `{"station", "latitude", "longitude", "external_id", "station_kind", ...valeurs}`
    (un par station) -- même forme que `geojson_reader.read_export`, avec deux clés en plus.

    Toutes les lignes doivent porter la même date (AAAA/MM/JJ) ; une incohérence lève `ValueError`
    plutôt que de mélanger silencieusement deux jours dans le même import."""
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    try:
        header = [str(c).strip() if c is not None else "" for c in next(rows)]
    except StopIteration:
        raise ValueError("Export vide (aucune ligne).") from None
    kind = detect_kind(set(header))

    records = []
    date: str | None = None
    for raw in rows:
        if raw is None or all(v is None for v in raw):
            continue
        row = dict(zip(header, raw))
        row_date = f"{int(row['YEAR']):04d}-{int(row['MONTH']):02d}-{int(row['DAY']):02d}"
        if date is None:
            date = row_date
        elif row_date != date:
            raise ValueError(f"Date incohérente dans le même fichier (station {row.get('Stations')!r}).")
        record = {
            "station": row["Stations"],
            "latitude": row["Latitude"],
            "longitude": row["Longitude"],
            "external_id": row.get("EG_GH_ID"),
            "station_kind": row.get("Type"),
        }
        for key in _KIND_COLUMNS[kind]:
            record[key.lower()] = row[key]
        records.append(record)

    if not records:
        raise ValueError("Export vide (aucune station).")
    return {"kind": kind, "date": date, "records": records}
