"""Module 3 (prévisions WRF) : ingestion d'un fichier wrfout et consultation des résumés par zone.

Un vrai fichier wrfout fait plusieurs Go : les tests en fabriquent un minuscule mais structurellement
identique (mêmes variables/dimensions que les fichiers réels) via netCDF4, pour exercer la vraie
logique d'extraction (module3/wrf_reader.py) plutôt qu'une version simulée."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.models import Role

# Point au centre de la mini-grille de test ; loin de tout point -> hors domaine.
IN_DOMAIN = (12.70, -1.30)
OUT_OF_DOMAIN = (48.8566, 2.3522)  # Paris


def _write_fake_wrfout(path: Path) -> None:
    import netCDF4

    n_time, ny, nx = 3, 4, 5
    ds = netCDF4.Dataset(path, "w", format="NETCDF4")
    try:
        ds.createDimension("Time", n_time)
        ds.createDimension("DateStrLen", 19)
        ds.createDimension("south_north", ny)
        ds.createDimension("west_east", nx)
        ds.createDimension("soil_layers_stag", 4)

        times = ds.createVariable("Times", "S1", ("Time", "DateStrLen"))
        labels = ["2022-05-23_00:00:00", "2022-05-23_12:00:00", "2022-05-23_23:00:00"]
        for t, label in enumerate(labels):
            times[t, :] = np.array(list(label), dtype="S1")

        lat0, lon0, step = 12.5, -1.6, 0.1
        lat2d = np.array([[lat0 + j * step for _ in range(nx)] for j in range(ny)])
        lon2d = np.array([[lon0 + i * step for i in range(nx)] for _ in range(ny)])
        xlat = ds.createVariable("XLAT", "f4", ("Time", "south_north", "west_east"))
        xlong = ds.createVariable("XLONG", "f4", ("Time", "south_north", "west_east"))
        for t in range(n_time):
            xlat[t] = lat2d
            xlong[t] = lon2d

        def surf(name, fill):
            var = ds.createVariable(name, "f4", ("Time", "south_north", "west_east"))
            var[:] = fill
            return var

        # T2 varie avec le temps pour donner un min/max/mean distincts (301.15K=28C .. 308.15K=35C)
        t2 = ds.createVariable("T2", "f4", ("Time", "south_north", "west_east"))
        for t, val in enumerate([301.15, 308.15, 303.15]):
            t2[t] = val
        surf("Q2", 0.012)
        surf("PSFC", 97000.0)
        surf("U10", 2.0)
        surf("V10", 1.0)
        # RAINC/RAINNC : cumuls croissants -> 5 mm de pluie dans la journée
        rainc = ds.createVariable("RAINC", "f4", ("Time", "south_north", "west_east"))
        rainnc = ds.createVariable("RAINNC", "f4", ("Time", "south_north", "west_east"))
        for t, val in enumerate([0.0, 2.0, 3.0]):
            rainc[t] = val
            rainnc[t] = val * 0.5

        # Variables etendues (module3.wrf_reader.EXTENDED_VARIABLES)
        surf("CLDFRAC2D", 0.6)
        surf("SWDOWN", 250.0)
        surf("GLW", 400.0)
        surf("PBLH", 900.0)
        soil = ds.createVariable("SMOIS", "f4", ("Time", "soil_layers_stag", "south_north", "west_east"))
        soil[:] = 0.15  # m3/m3 (-> 15 % une fois mis a l'echelle)
        tslb = ds.createVariable("TSLB", "f4", ("Time", "soil_layers_stag", "south_north", "west_east"))
        tslb[:] = 303.15  # K (-> 30 C)
    finally:
        ds.close()


@pytest.fixture
def wrf_file(tmp_path, monkeypatch):
    incoming = tmp_path / "wrf_incoming"
    incoming.mkdir()
    # Note Windows : la convention WRF ("wrfout_d02_2022-05-23_01:00:00") met des ':' dans le nom.
    # NTFS/Win32 les refuse à la création ET à l'ouverture (CreateFile), que ce soit un disque USB
    # ou le disque système -- ce n'est pas un détail du périphérique, c'est l'API Windows qui bloque
    # ces noms. Un fichier déposé par un outil Linux (ntfs-3g) peut exister avec ces ':' et rester
    # lisible via un outil bas niveau (7-Zip sur le volume brut), mais pas via les API normales -- un
    # fichier WRF reçu doit donc être renommé (':' -> '-') avant d'être placé dans wrf_incoming_dir
    # sur un serveur Windows. Un serveur Linux n'a pas cette contrainte. Voir module3/README.md.
    filename = "wrfout_d02_2022-05-23_01-00-00"
    _write_fake_wrfout(incoming / filename)
    monkeypatch.setattr(get_settings(), "wrf_incoming_dir", str(incoming))
    return filename


def _write_fake_webgis_hour(path: Path, t2_k: float, rainc: float, rainnc: float, units: str) -> None:
    """Un fichier "WEBGIS" (voir module3/wrf_reader.py:is_webgis_format) : une seule échéance
    horaire, lat/lon (2D, statiques) au lieu de XLAT/XLONG, XTIME (+ units CF) au lieu de Times,
    pas de PSFC -- RH fournie seulement par niveau de pression (variable `level`, en Pa)."""
    import netCDF4

    ny, nx, nlev = 4, 5, 3
    ds = netCDF4.Dataset(path, "w", format="NETCDF4")
    try:
        ds.createDimension("time", 1)
        ds.createDimension("nlat", ny)
        ds.createDimension("nlon", nx)
        ds.createDimension("nlev", nlev)

        lat0, lon0, step = 12.5, -1.6, 0.1
        lat2d = np.array([[lat0 + j * step for _ in range(nx)] for j in range(ny)])
        lon2d = np.array([[lon0 + i * step for i in range(nx)] for _ in range(ny)])
        ds.createVariable("lat", "f4", ("nlat", "nlon"))[:] = lat2d
        ds.createVariable("lon", "f4", ("nlat", "nlon"))[:] = lon2d

        xtime = ds.createVariable("XTIME", "f8", ("time",))
        xtime.units = units
        xtime[:] = [0.0]

        def surf(name, fill):
            var = ds.createVariable(name, "f4", ("time", "nlat", "nlon"))
            var[:] = fill

        surf("T2", t2_k)
        surf("U10", 2.0)
        surf("V10", 1.0)
        surf("RAINC", rainc)
        surf("RAINNC", rainnc)

        # Pression decroissante avec l'altitude (index 0 = plus proche du sol) ; RH differente par
        # niveau pour verifier que l'index "le plus proche du sol" (pression max) est bien choisi.
        ds.createVariable("level", "f4", ("nlev",))[:] = [100000.0, 97000.0, 85000.0]
        rh = ds.createVariable("RH", "f4", ("time", "nlev", "nlat", "nlon"))
        rh[0, 0] = 55.0
        rh[0, 1] = 40.0
        rh[0, 2] = 20.0
    finally:
        ds.close()


@pytest.fixture
def wrf_webgis_run(tmp_path, monkeypatch):
    """Un dossier "WEBGIS" réel (voir module3/README.md), nommé par sa date cible (pas par run --
    `auto_sync_wrf_incoming.py` resynchronise par date, "le run le plus récent gagne", voir
    AUTO_SYNC_WRF_LOOKBACK_DAYS) : un fichier par échéance horaire, domaine d02 uniquement.
    `GET /forecasts/incoming` le liste comme `<date>/`, `POST /forecasts/ingest` avec
    `filename=<date>` déclenche l'extraction sur tous ses fichiers."""
    incoming = tmp_path / "wrf_incoming"
    incoming.mkdir()
    target_date = "2026-12-16"
    run_dir = incoming / target_date
    run_dir.mkdir()
    # T2 (28C, 35C, 30C) et cumuls de pluie (0/0 -> 2/1 -> 3/1.5, soit 4.5 mm) : memes valeurs que
    # le fichier de test brut (wrf_file), pour comparer facilement les resumes entre les 2 formats.
    hours = [
        ("wrfout_d02_2026-12-16_01-00-00.nc", 301.15, 0.0, 0.0, "minutes since 2026-12-16 01:00:00"),
        ("wrfout_d02_2026-12-16_12-00-00.nc", 308.15, 2.0, 1.0, "minutes since 2026-12-16 12:00:00"),
        ("wrfout_d02_2026-12-16_23-00-00.nc", 303.15, 3.0, 1.5, "minutes since 2026-12-16 23:00:00"),
    ]
    for filename, t2_k, rainc, rainnc, units in hours:
        _write_fake_webgis_hour(run_dir / filename, t2_k, rainc, rainnc, units)
    monkeypatch.setattr(get_settings(), "wrf_incoming_dir", str(incoming))
    return target_date


@pytest.fixture
def no_preexisting_zones(db):
    """Les communes pilotes seedées par défaut ont de vraies coordonnées (Module 3) qui tombent
    parfois près de la minuscule grille synthétique de ces tests : on repart d'une table vide
    pour que les tests contrôlent entièrement les zones en présence."""
    from app.models_content import Zone

    db.query(Zone).delete()
    db.commit()


@pytest.fixture
def pilot_zone(db, no_preexisting_zones):
    from app.models_content import Zone, ZoneKind

    zone = Zone(name="Kaya-test", kind=ZoneKind.commune, is_pilot=True, commune_names=["Kaya-test"],
                latitude=IN_DOMAIN[0], longitude=IN_DOMAIN[1])
    db.add(zone)
    db.commit()
    return zone


@pytest.fixture
def far_zone(db, no_preexisting_zones):
    from app.models_content import Zone, ZoneKind

    zone = Zone(name="Paris-test", kind=ZoneKind.commune, is_pilot=False, commune_names=[],
                latitude=OUT_OF_DOMAIN[0], longitude=OUT_OF_DOMAIN[1])
    db.add(zone)
    db.commit()
    return zone


@pytest.fixture
def other_zone(db, no_preexisting_zones):
    """Une commune non pilote mais dans le domaine (contrairement a far_zone) : pour distinguer
    pilot_only=true (qui doit l'exclure) d'un simple hors-domaine (qui l'exclurait de toute facon)."""
    from app.models_content import Zone, ZoneKind

    zone = Zone(name="Ziniare-test", kind=ZoneKind.commune, is_pilot=False, commune_names=["Ziniare-test"],
                latitude=IN_DOMAIN[0] + 0.05, longitude=IN_DOMAIN[1] + 0.05)
    db.add(zone)
    db.commit()
    return zone


def test_wrf_reader_extracts_plausible_daily_summary(wrf_file, tmp_path):
    """Logique pure (module3/wrf_reader.py), sans passer par l'API."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "module3"))
    import wrf_reader

    path = Path(get_settings().wrf_incoming_dir) / wrf_file
    summary = wrf_reader.daily_summary_at_point(wrf_reader.open_wrf(path), *IN_DOMAIN)
    assert summary.forecast_date == "2022-05-23"
    assert summary.distance_km < 1.0  # point demandé == point de grille généré
    assert summary.temp_min_c == pytest.approx(28.0, abs=0.1)
    assert summary.temp_max_c == pytest.approx(35.0, abs=0.1)
    assert summary.precip_total_mm == pytest.approx(4.5, abs=0.1)  # (3+1.5) - (0+0)
    assert summary.wind_speed_mean_ms == pytest.approx((2.0**2 + 1.0**2) ** 0.5, abs=0.01)
    assert 0 < summary.humidity_mean_pct <= 100


def test_ingest_requires_content_manage_permission(client, wrf_file):
    r = client.post("/forecasts/ingest", json={"filename": wrf_file})
    assert r.status_code == 401

    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers={"Authorization": "Bearer invalid"})
    assert r.status_code == 401


def test_ingest_missing_file_marks_run_failed(client, staff):
    r = client.post("/forecasts/ingest", json={"filename": "wrfout_d02_2099-01-01_00:00:00"},
                    headers=staff(Role.agent_anam))
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]

    r = client.get(f"/forecasts/runs/{run_id}", headers=staff(Role.agent_anam))
    body = r.json()
    assert body["status"] == "failed"
    assert "introuvable" in body["error"]


def test_ingest_rejects_path_traversal_filename(client, staff, tmp_path, monkeypatch):
    """`filename` isole son nom de base avant d'être joint à wrf_incoming_dir (ingestion ET
    `/forecasts/raw`) : un nom avec '..' ou un chemin absolu ne doit jamais désigner un fichier
    hors de ce dossier -- même si un tel fichier existe réellement ailleurs sur le disque."""
    incoming = tmp_path / "wrf_incoming"
    incoming.mkdir()
    monkeypatch.setattr(get_settings(), "wrf_incoming_dir", str(incoming))

    outside = tmp_path / "outside.nc"
    outside.write_text("pas un vrai fichier wrfout", encoding="utf-8")

    r = client.post("/forecasts/ingest", json={"filename": str(outside)}, headers=staff(Role.agent_anam))
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]

    r = client.get(f"/forecasts/runs/{run_id}", headers=staff(Role.agent_anam))
    body = r.json()
    # Échoue comme un fichier manquant (cherché dans wrf_incoming_dir par son seul nom de base,
    # "outside.nc", qui n'y existe pas) -- jamais lu depuis son chemin absolu réel.
    assert body["status"] == "failed"
    assert "introuvable" in body["error"]


def test_default_incoming_dir_resolves_next_to_repo_root(client, staff):
    """Régression : la résolution du chemin par défaut (`wrf_incoming_dir` relatif, pas remplacé
    par la fixture `wrf_file`) doit pointer sur `agrometeo/wrf_incoming/`, pas un niveau plus
    haut -- une erreur d'index (`parents[N]`) trouvée et corrigée dans `routers/forecasts.py`
    (ici) ET `forecast_jobs.py`, qui partagent le même calcul."""
    root = Path(__file__).resolve().parents[2]  # backend/tests -> backend -> agrometeo
    incoming = root / "wrf_incoming"
    incoming.mkdir(exist_ok=True)
    marker = incoming / "_test_marker_default_path.txt"
    marker.write_text("x", encoding="utf-8")
    try:
        r = client.get("/forecasts/incoming", headers=staff(Role.agent_anam))
        assert r.status_code == 200
        assert "_test_marker_default_path.txt" in r.json()
    finally:
        marker.unlink()


def test_ingest_then_list_forecasts(client, staff, wrf_file, pilot_zone, far_zone):
    headers = staff(Role.agent_anam)
    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    assert r.json()["status"] == "processing"  # état au moment de la réponse, avant la tâche de fond

    # la tâche de fond a déjà tourné (TestClient l'exécute de façon synchrone) : un second appel
    # relit l'état final en base, comme le ferait un vrai client qui "repolle" GET /forecasts/runs/{id}.
    run = client.get(f"/forecasts/runs/{run_id}", headers=headers).json()
    assert run["status"] == "ready"
    assert run["forecast_date"] == "2022-05-23"
    assert run["zones_done"] == 1  # pilot_zone seulement : far_zone est hors domaine
    assert run["zones_skipped"] == 1

    # liste publique, sans authentification
    r = client.get("/forecasts")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 1
    item = items[0]
    assert item["zone_name"] == "Kaya-test"
    assert item["forecast_date"] == "2022-05-23"
    assert item["temp_max_c"] == pytest.approx(35.0, abs=0.1)
    assert item["precip_total_mm"] == pytest.approx(4.5, abs=0.1)

    r = client.get("/forecasts", params={"zone_id": pilot_zone.id})
    assert len(r.json()) == 1

    r = client.get("/forecasts", params={"forecast_date": "2099-12-31"})
    assert r.json() == []


def test_list_forecasts_pilot_only_and_zone_name(client, staff, wrf_file, pilot_zone, other_zone):
    """pilot_zone (is_pilot=True) et other_zone (is_pilot=False, mais dans le domaine) : de quoi
    distinguer pilot_only=true d'un simple filtre géographique."""
    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=staff(Role.agent_anam))
    assert r.status_code == 202, r.text

    r = client.get("/forecasts")
    assert {item["zone_name"] for item in r.json()} == {"Kaya-test", "Ziniare-test"}

    r = client.get("/forecasts", params={"pilot_only": True})
    items = r.json()
    assert len(items) == 1 and items[0]["zone_name"] == "Kaya-test"

    # zone_name : exact, insensible a la casse -- alternative a zone_id quand on ne le connait pas
    r = client.get("/forecasts", params={"zone_name": "kaya-TEST"})
    assert len(r.json()) == 1 and r.json()[0]["zone_name"] == "Kaya-test"

    r = client.get("/forecasts", params={"zone_name": "Commune-Inexistante"})
    assert r.json() == []


def test_ingest_same_file_twice_conflicts(client, staff, wrf_file):
    headers = staff(Role.agent_anam)
    r1 = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    assert r1.status_code == 202
    r2 = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    assert r2.status_code == 409


def test_list_incoming_files(client, staff, wrf_file):
    r = client.get("/forecasts/incoming", headers=staff(Role.agent_anam))
    assert r.status_code == 200
    assert wrf_file in r.json()


def test_list_variables_catalog(client, staff):
    r = client.get("/forecasts/variables", headers=staff(Role.agent_anam))
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 242
    by_name = {v["name"]: v for v in rows}
    assert by_name["T2"]["in_core"] is True and by_name["T2"]["in_extended"] is False
    assert by_name["SWDOWN"]["in_core"] is False and by_name["SWDOWN"]["in_extended"] is True
    assert by_name["HGT"]["in_core"] is False and by_name["HGT"]["in_extended"] is False


def test_list_forecasts_fields_core_vs_extended(client, staff, wrf_file, pilot_zone):
    client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=staff(Role.agent_anam))

    core = client.get("/forecasts").json()[0]
    assert core["extended"] is None

    ext = client.get("/forecasts", params={"fields": "extended"}).json()[0]
    assert ext["extended"]["nebulosite_pct"] == pytest.approx(60.0, abs=0.1)
    assert ext["extended"]["temperature_sol_c"] == pytest.approx(30.0, abs=0.1)


def test_raw_variable_single_and_all(client, staff, wrf_file, pilot_zone):
    headers = staff(Role.agent_anam)
    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    run_id = r.json()["id"]

    # une seule variable, par zone_name
    r = client.get("/forecasts/raw", headers=headers,
                   params={"run_id": run_id, "zone_name": "Kaya-test", "variable": "SWDOWN"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["zone_name"] == "Kaya-test"
    assert body["results"]["SWDOWN"]["mean"] == pytest.approx(250.0, abs=0.1)
    assert len(body["results"]["SWDOWN"]["hourly_values"]) == 3  # 3 echeances dans le fichier de test

    # variable a 4 dimensions sans level -> erreur rapportee, pas une exception serveur
    r = client.get("/forecasts/raw", headers=headers,
                   params={"run_id": run_id, "zone_id": pilot_zone.id, "variable": "SMOIS"})
    assert r.status_code == 200
    assert "SMOIS" in r.json()["errors"]

    # avec level
    r = client.get("/forecasts/raw", headers=headers,
                   params={"run_id": run_id, "zone_id": pilot_zone.id, "variable": "SMOIS", "level": 0})
    assert r.json()["results"]["SMOIS"]["mean"] == pytest.approx(0.15, abs=0.001)

    # plusieurs variables d'un coup
    r = client.get("/forecasts/raw", headers=headers, params={
        "run_id": run_id, "zone_id": pilot_zone.id, "variable": ["T2", "U10"],
    })
    assert set(r.json()["results"]) == {"T2", "U10"}

    # "all" -> les 242 (dont beaucoup en erreur : statiques, profils verticaux sans level...)
    r = client.get("/forecasts/raw", headers=headers,
                   params={"run_id": run_id, "zone_id": pilot_zone.id, "variable": "all"})
    assert r.status_code == 200
    body = r.json()
    assert "T2" in body["results"] and "SWDOWN" in body["results"]


def test_ingest_averages_over_polygon_when_zone_has_geometry(client, staff, wrf_file, no_preexisting_zones, db):
    """Une zone avec un contour GeoJSON est résumée par moyenne sur tous les points de grille
    qu'il contient (pas juste le point le plus proche de son centre) : ici un polygone couvrant
    6 points de grille (lat 12.6/12.7 x lon -1.5/-1.4/-1.3) sur la mini-grille de test, dont la
    température varie dans le temps mais est uniforme spatialement (donc le résultat agrégé doit
    rester identique à un résumé par point) tandis que `distance_km` doit valoir 0 (signal
    "résumé polygone", pas un point unique mesuré)."""
    from app.models_content import Zone, ZoneKind

    polygon_geometry = {
        "type": "Polygon",
        "coordinates": [[
            [-1.55, 12.55], [-1.25, 12.55], [-1.25, 12.75], [-1.55, 12.75], [-1.55, 12.55],
        ]],
    }
    zone = Zone(name="Kaya-poly-test", kind=ZoneKind.commune, is_pilot=True, commune_names=["Kaya-poly-test"],
               latitude=IN_DOMAIN[0], longitude=IN_DOMAIN[1], geometry=polygon_geometry)
    db.add(zone)
    db.commit()

    headers = staff(Role.agent_anam)
    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    run_id = r.json()["id"]
    run = client.get(f"/forecasts/runs/{run_id}", headers=headers).json()
    assert run["zones_done"] == 1

    item = client.get("/forecasts", params={"zone_id": zone.id}).json()[0]
    assert item["distance_km"] == 0.0
    assert item["temp_max_c"] == pytest.approx(35.0, abs=0.1)
    assert item["precip_total_mm"] == pytest.approx(4.5, abs=0.1)


def test_zone_without_geometry_still_uses_nearest_point(client, staff, wrf_file, pilot_zone):
    """Non-régression : une zone sans `geometry` (le cas de toutes les zones existantes avant
    cette fonctionnalité) continue d'utiliser le point le plus proche, comme avant."""
    headers = staff(Role.agent_anam)
    assert pilot_zone.geometry is None
    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    run_id = r.json()["id"]
    run = client.get(f"/forecasts/runs/{run_id}", headers=headers).json()
    assert run["zones_done"] == 1
    item = client.get("/forecasts", params={"zone_id": pilot_zone.id}).json()[0]
    assert item["distance_km"] < 1.0


def test_raw_variable_requires_source_file_still_present(client, staff, wrf_file, pilot_zone):
    headers = staff(Role.agent_anam)
    r = client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=headers)
    run_id = r.json()["id"]
    assert client.get(f"/forecasts/runs/{run_id}", headers=headers).json()["source_available"] is True
    assert client.get("/forecasts/runs", headers=headers).json()[0]["source_available"] is True

    import os
    os.remove(Path(get_settings().wrf_incoming_dir) / wrf_file)

    r = client.get("/forecasts/raw", headers=headers,
                   params={"run_id": run_id, "zone_id": pilot_zone.id, "variable": "T2"})
    assert r.status_code == 409
    # le run reste "ready" (ses résumés par zone restent valides) mais signale l'absence du fichier
    # source, pour que le back-office puisse désactiver la consultation des variables brutes
    # au lieu de laisser l'utilisateur tomber sur l'erreur 409 ci-dessus sans prévenir.
    run = client.get(f"/forecasts/runs/{run_id}", headers=headers).json()
    assert run["status"] == "ready" and run["source_available"] is False


# --- Format "WEBGIS" (fichiers réels CITADEL, voir module3/wrf_reader.py:is_webgis_format) : un
# run est un dossier de fichiers horaires plutôt qu'un fichier unique -- voir wrf_webgis_run.

def test_wrf_reader_extracts_plausible_daily_summary_webgis(wrf_webgis_run, tmp_path):
    """Logique pure (module3/wrf_reader.py), format "WEBGIS" : mêmes valeurs que le format brut
    (wrf_file) -- température/pluie identiques, humidité approximée par la RH du niveau de
    pression le plus proche du sol (100000 Pa -> 55 %, voir wrf_webgis_run/_write_fake_webgis_hour)."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "module3"))
    import wrf_reader

    run_dir = Path(get_settings().wrf_incoming_dir) / wrf_webgis_run
    paths = sorted(run_dir.glob("*.nc"))
    datasets = [wrf_reader.open_wrf(p) for p in paths]
    try:
        assert wrf_reader.is_webgis_format(datasets[0])
        summary = wrf_reader.daily_summary_at_point_multi(datasets, *IN_DOMAIN)
    finally:
        for ds in datasets:
            ds.close()
    assert summary.forecast_date == "2026-12-16"
    assert summary.distance_km < 1.0
    assert summary.temp_min_c == pytest.approx(28.0, abs=0.1)
    assert summary.temp_max_c == pytest.approx(35.0, abs=0.1)
    assert summary.precip_total_mm == pytest.approx(4.5, abs=0.1)
    assert summary.humidity_mean_pct == pytest.approx(55.0, abs=0.1)
    assert summary.extended == {}


def test_list_incoming_files_marks_run_directory_with_trailing_slash(client, staff, wrf_webgis_run):
    r = client.get("/forecasts/incoming", headers=staff(Role.agent_anam))
    assert r.status_code == 200
    assert f"{wrf_webgis_run}/" in r.json()


def test_ingest_webgis_run_then_list_forecasts(client, staff, wrf_webgis_run, pilot_zone, far_zone):
    """Ingestion d'un run "WEBGIS" (dossier de fichiers horaires) via l'API, comme pour un fichier
    unique classique -- même résultat attendu (voir test_ingest_then_list_forecasts)."""
    headers = staff(Role.agent_anam)
    r = client.post("/forecasts/ingest", json={"filename": f"{wrf_webgis_run}/"}, headers=headers)
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]

    run = client.get(f"/forecasts/runs/{run_id}", headers=headers).json()
    assert run["status"] == "ready", run
    assert run["source_file"] == wrf_webgis_run  # le '/' final n'est pas stocké
    assert run["domain"] == "d02"
    assert run["forecast_date"] == "2026-12-16"
    assert run["zones_done"] == 1
    assert run["zones_skipped"] == 1

    item = client.get("/forecasts", params={"zone_id": pilot_zone.id}).json()[0]
    assert item["temp_max_c"] == pytest.approx(35.0, abs=0.1)
    assert item["precip_total_mm"] == pytest.approx(4.5, abs=0.1)
    assert item["humidity_mean_pct"] == pytest.approx(55.0, abs=0.1)


def test_ingest_webgis_run_again_replaces_instead_of_conflicting(client, staff, wrf_webgis_run, pilot_zone):
    """Décision ANAM : "le run le plus récent gagne" -- une date déjà ingérée (dossier "WEBGIS",
    nommé par sa date cible) est REMPLACÉE par une nouvelle ingestion (pas de 409, contrairement à
    un fichier wrfout brut classique -- voir test_ingest_same_file_twice_conflicts) : l'ancien
    ForecastRun et ses ZoneForecast sont supprimés, remplacés par ceux de la nouvelle ingestion."""
    headers = staff(Role.agent_anam)
    r1 = client.post("/forecasts/ingest", json={"filename": wrf_webgis_run}, headers=headers)
    assert r1.status_code == 202
    old_run_id = r1.json()["id"]

    r2 = client.post("/forecasts/ingest", json={"filename": wrf_webgis_run}, headers=headers)
    assert r2.status_code == 202, r2.text
    new_run_id = r2.json()["id"]
    assert new_run_id != old_run_id

    assert client.get(f"/forecasts/runs/{old_run_id}", headers=headers).status_code == 404
    new_run = client.get(f"/forecasts/runs/{new_run_id}", headers=headers).json()
    assert new_run["status"] == "ready"

    # Un seul resume par zone (l'ancien a bien ete supprime par la cascade, pas duplique)
    items = client.get("/forecasts", params={"zone_id": pilot_zone.id}).json()
    assert len(items) == 1
    assert items[0]["run_id"] == new_run_id


def test_raw_variable_rejects_webgis_run(client, staff, wrf_webgis_run, pilot_zone):
    """Pas encore pris en charge pour un run multi-fichiers (voir routers/forecasts.py) : 409
    explicite plutôt qu'une erreur serveur."""
    headers = staff(Role.agent_anam)
    r = client.post("/forecasts/ingest", json={"filename": wrf_webgis_run}, headers=headers)
    run_id = r.json()["id"]

    r = client.get("/forecasts/raw", headers=headers,
                   params={"run_id": run_id, "zone_id": pilot_zone.id, "variable": "T2"})
    assert r.status_code == 409
    assert "WEBGIS" in r.json()["detail"]


def test_forecast_ingest_generates_audio_for_all_zones_automatically(client, staff, wrf_file, pilot_zone, other_zone):
    """L'audio mooré "météo du point" n'est plus généré à la demande : une ingestion le déclenche
    d'emblée pour toutes ses zones (ici pilot_zone ET other_zone), sans qu'aucun appareil n'ait
    jamais appelé POST /forecasts/audio. Lecture publique (GET /forecasts), sans connexion."""
    from app import media_jobs

    client.post("/forecasts/ingest", json={"filename": wrf_file}, headers=staff(Role.agent_anam))
    media_jobs.wait_idle()

    items = client.get("/forecasts").json()
    assert len(items) == 2
    for item in items:
        assert item["audio_status"] == "ready"
        assert item["audio_url"].endswith(".wav")


def test_forecast_reingest_retries_failed_audio(client, staff, wrf_webgis_run, pilot_zone, monkeypatch):
    """Aucun endpoint ne permet de relancer une génération audio échouée à la main (voir
    models_content.py:ZoneForecast.audio_status) : une réingestion (même date, "le run le plus
    récent gagne") la redéclenche naturellement, comme pour les autres indicateurs recalculés."""
    from app import media_jobs, module1_bridge

    monkeypatch.setattr(module1_bridge, "translate", lambda text, lang: (_ for _ in ()).throw(RuntimeError("CITADEL indisponible")))
    client.post("/forecasts/ingest", json={"filename": wrf_webgis_run}, headers=staff(Role.agent_anam))
    media_jobs.wait_idle()  # généré automatiquement par l'ingestion, mais échoue (translate cassé)
    assert client.get("/forecasts", params={"zone_id": pilot_zone.id}).json()[0]["audio_status"] == "failed"

    monkeypatch.setattr(module1_bridge, "translate", lambda text, lang: f"[{lang}] {text}")
    client.post("/forecasts/ingest", json={"filename": wrf_webgis_run}, headers=staff(Role.agent_anam))
    media_jobs.wait_idle()
    item = client.get("/forecasts", params={"zone_id": pilot_zone.id}).json()[0]
    assert item["audio_status"] == "ready"
    assert item["audio_url"].endswith(".wav")
