from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api_docs import annotate_access
from .config import get_settings
from .db import init_db, new_session
from .routers import (
    admin,
    advisories,
    alerts,
    auth,
    backoffice,
    bulletins,
    dev,
    external_documents,
    forecasts,
    me,
    observations,
    partners,
    platform,
    reference,
    reports,
    tools,
)
from .seed import seed_reference_data

log = logging.getLogger("backend.main")

DESCRIPTION = """
API de la plateforme agrométéorologique de l'ANAM-BF.

**Conventions**
- Format JSON, UTF-8. Dates en UTC au format ISO 8601.
- Authentification : en-tête `Authorization: Bearer <access_token>` (voir la section *Authentification*).
  Les contenus publiés (bulletins, alertes, avis, carte, zones) sont **publics** : consultables sans compte.
- Erreurs : `{"detail": "message lisible"}` avec le code HTTP adapté (401 non connecté, 403 droits insuffisants,
  404 introuvable, 409 conflit d'état, 422 données invalides, 429 trop de tentatives).
- Listes paginées : paramètres `limit` et `offset`, réponse `{"total": N, "items": [...]}`.
- Langues : `fr` (français), `en` (anglais), `mos` (mooré).
- Génération audio/vidéo : asynchrone. Lancer, puis relire le contenu jusqu'à `media.status` = `ready`.
"""

TAGS = [
    {"name": "Authentification", "description": "Inscription, connexion, 2FA, sessions."},
    {"name": "Profil", "description": "Profil de l'utilisateur connecté : commune, langue, canaux de notification, appareils."},
    {"name": "Bulletins", "description": "Bulletins agrométéorologiques avec audios et vidéos (français, anglais, mooré)."},
    {"name": "Alertes", "description": "Alertes météo : saisie, médias, publication, diffusion."},
    {"name": "Avis et conseils", "description": "Avis et conseils, avis de planification anticipée."},
    {"name": "Zones, carte et référentiels", "description": "Zones, carte des alertes par couleur, types d'alerte, messages de prévention."},
    {"name": "Observations (Module 2)", "description": "Ingestion des exports GeoJSON de stations météo de l'ANAM et relevés réels (température, pluviométrie, humidité)."},
    {"name": "Prévisions (Module 3)", "description": "Ingestion des fichiers WRF (NetCDF) de l'ANAM et résumés journaliers par zone."},
    {"name": "Plateforme", "description": "Configuration publique, rôles et permissions."},
    {"name": "Médias", "description": "Fichiers audio, vidéo, image et PDF."},
    {"name": "Statistiques d'usage", "description": "Événements de consultation envoyés par l'application."},
    {"name": "Administration", "description": "Comptes utilisateurs, rôles, statistiques par commune."},
    {"name": "Back-office", "description": "Tableau de bord, suivi des diffusions, paramètres."},
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_settings()  # échoue tôt si la configuration est invalide (ex. JWT_SECRET en prod)
    init_db()
    db = new_session()
    try:
        seed_reference_data(db)
    finally:
        db.close()
    yield


# Doc interactive (Swagger/Redoc) et schéma OpenAPI : contrôlée par son propre réglage
# (`api_docs_enabled`), pas par `dev_tools` -- la doc ne contient aucun secret (contrairement à
# `/dev/*`), donc un déploiement non-dev peut l'activer explicitement, ex. pour que les
# développeurs du back-office consultent les endpoints sans ouvrir `/dev/*`.
_docs_enabled = get_settings().api_docs_enabled
app = FastAPI(title="ANAM-BF - API de la plateforme agrométéo", description=DESCRIPTION, version="1.0.0",
              openapi_tags=TAGS, lifespan=lifespan,
              docs_url="/docs" if _docs_enabled else None,
              redoc_url="/redoc" if _docs_enabled else None,
              openapi_url="/openapi.json" if _docs_enabled else None)


class ForwardedPrefixMiddleware:
    """Honore l'en-tête X-Forwarded-Prefix posé par un reverse proxy qui retire un préfixe
    d'URL (ex. /api/) avant de transmettre la requête. Sans ça, Swagger UI et l'OpenAPI
    générés pointent vers la racine du site au lieu du préfixe, et cassent derrière un tel proxy."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            prefix = dict(scope["headers"]).get(b"x-forwarded-prefix")
            if prefix:
                scope["root_path"] = prefix.decode()
        await self.app(scope, receive, send)


app.add_middleware(ForwardedPrefixMiddleware)


_settings = get_settings()
if _settings.cors_origin_list:
    app.add_middleware(CORSMiddleware, allow_origins=_settings.cors_origin_list, allow_credentials=False,
                       allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception:
        # Un handler enregistré via `@app.exception_handler(Exception)` serait sans effet ici : Starlette
        # le redirige vers `ServerErrorMiddleware`, qui est AU-DESSUS de `CORSMiddleware` -- la réponse
        # n'aurait alors jamais d'en-têtes CORS, et le navigateur verrait une erreur réseau opaque ("pas
        # de réponse") au lieu d'un vrai 500 lisible (déjà vécu une fois avec un bug CORS réel). En
        # l'attrapant ici, DANS ce middleware (lui-même sous CORSMiddleware), la réponse de secours
        # ressort normalement et reçoit bien les en-têtes CORS.
        log.exception("Erreur interne non gérée : %s %s", request.method, request.url.path)
        response = JSONResponse(status_code=500, content={"detail": "Erreur interne du serveur."})
    response.headers["X-Content-Type-Options"] = "nosniff"
    if not request.url.path.startswith("/media/"):
        response.headers["Cache-Control"] = "no-store"
    # Strict-Transport-Security : volontairement pas posé ici -- le reverse proxy devant l'API (seul
    # point qui termine le HTTPS, voir anam_deployment_citadel_server) l'ajoute déjà pour tout le
    # domaine ; le refaire ici produisait un en-tête en double (relevé par un test de vulnérabilité).
    return response


_routers = [auth, me, platform, reference, bulletins, alerts, advisories, observations, forecasts, admin, backoffice,
           partners, external_documents, reports, tools]
if _settings.dev_tools:
    _routers.append(dev)
for module in _routers:
    annotate_access(module.router)
    app.include_router(module.router)


@app.get("/health", tags=["Plateforme"])
def health():
    """Vérifie que le service répond. Public."""
    return {"status": "ok"}


# Petits outils internes (pages statiques, ex. validation manuelle des inscriptions en attente
# le temps que l'écran dédié existe dans le back-office). Servi sur la même origine que l'API :
# évite tout souci de CORS/contenu mixte (l'API tourne en HTTP, pas encore de certificat TLS).
_static_tools_dir = Path(__file__).resolve().parents[1] / "static_tools"
if _static_tools_dir.is_dir():
    app.mount("/outils", StaticFiles(directory=_static_tools_dir, html=True), name="outils")
