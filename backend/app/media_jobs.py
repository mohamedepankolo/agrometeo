"""Tâches de fond : génération des audios/vidéos d'une alerte ou d'un bulletin.

Une génération dure 1 à 3 minutes : l'API répond tout de suite (`media_status = processing`) et le
client interroge le contenu jusqu'à `ready` ou `failed`. Deux générations au plus en parallèle
(ffmpeg + services de traduction/synthèse externes), sur deux threads démons dédiés qui consomment
une file -- PAS via `BackgroundTasks` de Starlette/FastAPI (qui dispatche sur le threadpool partagé
de l'appli, le même que les routes synchrones) et PAS via un sémaphore classique (`threading.
Semaphore`) : dans les deux cas, un job qui attend son tour reste bloqué en gardant une ressource
partagée (connexion DB, puis thread du pool) -- constaté en prod lors du rattrapage initial du
scraper (dizaines de bulletins promus d'un coup) : épuisement du pool DB d'abord
(`sqlalchemy.exc.TimeoutError`), puis, une fois corrigé, épuisement du pool de threads lui-même
(API entièrement bloquée, timeouts sur toutes les requêtes). Une file + deux threads dédiés ne
consomment aucune ressource partagée tant qu'un job attend : seuls les deux jobs réellement en
cours de génération occupent quoi que ce soit.
"""

from __future__ import annotations

import logging
import queue
import shutil
import threading

from . import module1_bridge as bridge
from . import storage
from .db import new_session
from .models_content import Alert, Bulletin, MediaStatus, StationObservation, ZoneForecast
from .scraping.types import DECADAIRE_TYPE, QUOTIDIEN_TYPE

log = logging.getLogger("backend.media")
_WORKERS = 2  # ffmpeg + services de traduction/synthèse externes : 2 générations au plus en parallèle
_QUEUE: "queue.Queue[tuple]" = queue.Queue()
_LOCK = threading.Lock()
_PENDING = 0
_IDLE = threading.Event()
_IDLE.set()


def _enqueue(model, content_id: str, generate, store=None, fail=None, on_done=None) -> None:
    global _PENDING
    with _LOCK:
        _PENDING += 1
        _IDLE.clear()
    _QUEUE.put((model, content_id, generate, store or _store_result, fail or _fail_result, on_done))


def wait_idle(timeout: float = 5.0) -> bool:
    """Pour les tests uniquement : attend que tous les jobs en file (et en cours) soient terminés,
    au lieu de supposer -- comme avant la décorrélation du threadpool partagé -- qu'un job est déjà
    fini dès que la requête qui l'a déclenché a répondu. Renvoie False si le délai est dépassé (ne
    devrait arriver qu'en cas de bug réel, pas en usage normal)."""
    return _IDLE.wait(timeout)


def _store_result(row, result: dict) -> None:
    row.texts = result["texts"]
    row.media = {lang: {"audio": storage.rel(f["audio"]), "video": storage.rel(f["video"])}
                 for lang, f in result["files"].items()}
    row.media_status = MediaStatus.ready
    # `ready` peut s'accompagner d'un avertissement : une langue n'a pas pu être générée
    skipped = result.get("skipped") or {}
    row.media_error = ("Langues non générées : " + " ; ".join(f"{lang} ({why})" for lang, why in skipped.items()))[:500] if skipped else None


def _fail_result(row, exc: Exception) -> None:
    row.media_status = MediaStatus.failed
    row.media_error = f"{type(exc).__name__}: {exc}"[:500]


def _store_zone_forecast_audio(row: ZoneForecast, result: dict) -> None:
    row.audio_mos_path = storage.rel(result["audio"])
    row.audio_status = MediaStatus.ready
    row.audio_error = None


def _fail_zone_forecast_audio(row: ZoneForecast, exc: Exception) -> None:
    row.audio_status = MediaStatus.failed
    row.audio_error = f"{type(exc).__name__}: {exc}"[:500]


def _store_station_observation_audio(row: StationObservation, result: dict) -> None:
    row.audio_mos_path = storage.rel(result["audio"])
    row.audio_status = MediaStatus.ready
    row.audio_error = None


def _fail_station_observation_audio(row: StationObservation, exc: Exception) -> None:
    row.audio_status = MediaStatus.failed
    row.audio_error = f"{type(exc).__name__}: {exc}"[:500]


def _run_one(model, content_id: str, generate, store, fail, on_done=None) -> None:
    db = new_session()
    try:
        row = db.get(model, content_id)
        if row is None:
            return
        try:
            result = generate(row)
            store(row, result)
        except Exception as exc:  # noqa: BLE001 — l'erreur est rapportée au client, pas perdue
            log.exception("génération des médias échouée (%s %s)", model.__tablename__, content_id)
            fail(row, exc)
        db.commit()
    finally:
        db.close()
    if on_done:
        try:
            on_done()
        except Exception:  # noqa: BLE001 — un échec du callback ne doit pas invalider la génération déjà faite
            log.exception("callback de fin de génération média échoué (%s %s)", model.__tablename__, content_id)


def _worker_loop() -> None:
    global _PENDING
    while True:
        model, content_id, generate, store, fail, on_done = _QUEUE.get()
        try:
            _run_one(model, content_id, generate, store, fail, on_done)
        except Exception:  # noqa: BLE001 — un worker ne doit jamais s'arrêter sur une erreur
            log.exception("erreur inattendue dans le worker de génération média")
        finally:
            with _LOCK:
                _PENDING -= 1
                if _PENDING == 0:
                    _IDLE.set()


for _ in range(_WORKERS):
    threading.Thread(target=_worker_loop, daemon=True).start()


def run_alert_media(alert_id: str) -> None:
    def generate(alert: Alert):
        image = storage.absolute(alert.image_path)
        out_dir = storage.content_dir("alerts", alert.id) / "media"
        shutil.rmtree(out_dir, ignore_errors=True)
        return bridge.generate_alert_media(image, alert.raw_text, out_dir)

    _enqueue(Alert, alert_id, generate)


def run_bulletin_media(bulletin_id: str, on_done=None) -> None:
    """Décadaire format RECLIM (upload manuel back-office) et quotidien (PR_02, scraper) : pipeline
    riche (cartes extraites du PDF). Décadaire format public (scraper, voir
    parsers/decadaire_public.py) et les autres types parlables (hebdomadaire, mensuel, ...) :
    pipeline générique, image fixe, à partir de `parsed.narration_fr` -- un type "rapport" (non
    parlable) n'appelle jamais cette fonction. `on_done`, si fourni, est appelé une fois la
    génération terminée (succès ou échec) -- sert à déclencher la diffusion automatique seulement
    une fois `texts` rempli (voir external_documents.py : diffuser avant que ce job ne termine
    enverrait un e-mail vide aux destinataires en anglais/mooré, `_bulletin_sections` retombant
    alors sur `content.texts[lang]`, encore vide à ce moment-là)."""
    def generate(bulletin: Bulletin):
        out_dir = storage.content_dir("bulletins", bulletin.id) / "media"
        shutil.rmtree(out_dir, ignore_errors=True)
        parsed = bulletin.parsed or {}
        is_reclim_decadaire = bulletin.bulletin_type == DECADAIRE_TYPE and parsed.get("format") != "public"
        if is_reclim_decadaire:
            return bridge.generate_bulletin_media(storage.absolute(bulletin.pdf_path), out_dir)
        if bulletin.bulletin_type == QUOTIDIEN_TYPE and bulletin.pdf_path:
            return bridge.generate_quotidien_bulletin_media(
                storage.absolute(bulletin.pdf_path), parsed.get("date_text"),
                parsed.get("observed") or "", parsed.get("forecast") or "", out_dir)
        narration_fr = parsed.get("narration_fr") or ""
        return bridge.generate_generic_bulletin_media(narration_fr, out_dir)

    _enqueue(Bulletin, bulletin_id, generate, on_done=on_done)


def run_zone_forecast_audio(zone_forecast_id: str, zone_name: str) -> None:
    """Audio mooré "météo du point" : un seul texte composé des indicateurs déjà résumés
    (température, vent, humidité, pluie), une seule langue (mooré) -- contrairement à
    `run_alert_media`/`run_bulletin_media` (3 langues, image+vidéo). Gabarit "Carte" fourni par
    l'app (repris aussi pour "Accueil", structurellement identique -- un utilisateur y écoute la
    météo de sa propre commune) : "À <commune>, il fait X degrés. Vent X km/h. Humidité X %.
    Pluie prévue / Pas de pluie prévue." `zone_name` est passé par l'appelant plutôt que relu ici :
    `ZoneForecast` ne porte pas de relation vers `Zone`."""
    def generate(zf: ZoneForecast) -> dict:
        wind_kmh = zf.wind_speed_mean_ms * 3.6
        pluie = "Pluie prévue." if zf.precip_total_mm >= 0.5 else "Pas de pluie prévue."
        text_fr = (f"À {zone_name}, il fait {zf.temp_mean_c:.0f} degrés. "
                  f"Vent {wind_kmh:.0f} kilomètres par heure. "
                  f"Humidité {zf.humidity_mean_pct:.0f} pour cent. {pluie}")
        text_mos = bridge.translate(text_fr, "mos")
        out_path = storage.content_dir("zone_forecasts", zf.id) / "audio.wav"
        return {"audio": bridge.tts_moore(text_mos, out_path)}

    _enqueue(ZoneForecast, zone_forecast_id, generate,
             store=_store_zone_forecast_audio, fail=_fail_zone_forecast_audio)


def run_station_observation_audio(observation_id: str, station_name: str) -> None:
    """Audio mooré "météo du point" pour un relevé réel (Module 2) -- même principe que
    `run_zone_forecast_audio` (Module 3), mais les valeurs peuvent être partiellement absentes
    (température/pluviométrie/humidité importées séparément le même jour, voir
    observation_jobs.ingest_file) : le texte ne mentionne que ce qui est disponible au moment de
    la génération. `station_name` est passé par l'appelant plutôt que relu ici : `StationObservation`
    ne porte pas de relation vers `Station`."""
    def generate(obs: StationObservation) -> dict:
        parts = []
        if obs.temp_min_c is not None and obs.temp_max_c is not None:
            parts.append(f"Température entre {obs.temp_min_c:.0f} et {obs.temp_max_c:.0f} degrés.")
        if obs.humidity_min_pct is not None and obs.humidity_max_pct is not None:
            parts.append(f"Humidité entre {obs.humidity_min_pct:.0f} et {obs.humidity_max_pct:.0f} pour cent.")
        if obs.rainfall_mm is not None:
            parts.append("Pas de pluie." if obs.rainfall_mm < 0.5
                         else f"Pluie : {obs.rainfall_mm:.0f} millimètres.")
        detail = " ".join(parts) if parts else "Aucune donnée disponible pour le moment."
        text_fr = f"À {station_name}, le {obs.observed_date}. {detail}"
        text_mos = bridge.translate(text_fr, "mos")
        out_path = storage.content_dir("station_observations", obs.id) / "audio.wav"
        return {"audio": bridge.tts_moore(text_mos, out_path)}

    _enqueue(StationObservation, observation_id, generate,
             store=_store_station_observation_audio, fail=_fail_station_observation_audio)
