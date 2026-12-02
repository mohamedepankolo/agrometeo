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
from .models_content import Alert, Bulletin, MediaStatus
from .scraping.types import DECADAIRE_TYPE

log = logging.getLogger("backend.media")
_WORKERS = 2  # ffmpeg + services de traduction/synthèse externes : 2 générations au plus en parallèle
_QUEUE: "queue.Queue[tuple]" = queue.Queue()
_LOCK = threading.Lock()
_PENDING = 0
_IDLE = threading.Event()
_IDLE.set()


def _enqueue(model, content_id: str, generate) -> None:
    global _PENDING
    with _LOCK:
        _PENDING += 1
        _IDLE.clear()
    _QUEUE.put((model, content_id, generate))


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


def _run_one(model, content_id: str, generate) -> None:
    db = new_session()
    try:
        row = db.get(model, content_id)
        if row is None:
            return
        try:
            result = generate(row)
            _store_result(row, result)
        except Exception as exc:  # noqa: BLE001 — l'erreur est rapportée au client, pas perdue
            log.exception("génération des médias échouée (%s %s)", model.__tablename__, content_id)
            row.media_status = MediaStatus.failed
            row.media_error = f"{type(exc).__name__}: {exc}"[:500]
        db.commit()
    finally:
        db.close()


def _worker_loop() -> None:
    global _PENDING
    while True:
        model, content_id, generate = _QUEUE.get()
        try:
            _run_one(model, content_id, generate)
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


def run_bulletin_media(bulletin_id: str) -> None:
    """Décadaire format RECLIM (upload manuel back-office) : pipeline riche existant (cartes
    extraites du PDF). Décadaire format public (scraper, voir parsers/decadaire_public.py) et les
    autres types parlables (quotidien, hebdomadaire, ...) : pipeline générique, image fixe, à partir
    de `parsed.narration_fr` -- un type "rapport" (non parlable) n'appelle jamais cette fonction."""
    def generate(bulletin: Bulletin):
        out_dir = storage.content_dir("bulletins", bulletin.id) / "media"
        shutil.rmtree(out_dir, ignore_errors=True)
        is_reclim_decadaire = (bulletin.bulletin_type == DECADAIRE_TYPE
                               and (bulletin.parsed or {}).get("format") != "public")
        if is_reclim_decadaire:
            return bridge.generate_bulletin_media(storage.absolute(bulletin.pdf_path), out_dir)
        narration_fr = (bulletin.parsed or {}).get("narration_fr") or ""
        return bridge.generate_generic_bulletin_media(narration_fr, out_dir)

    _enqueue(Bulletin, bulletin_id, generate)
