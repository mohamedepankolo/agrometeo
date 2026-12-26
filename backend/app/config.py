from __future__ import annotations

import logging
import secrets
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("auth")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "dev"  # dev | test | prod
    database_url: str = "sqlite:///./anam_dev.db"
    # Indépendant de `dev_tools`/`is_prod` (cf. main.py) : la doc interactive ne contient aucun secret
    # (contrairement à `/dev/*`), donc un déploiement non-dev peut choisir de l'activer explicitement
    # (ex. pour les développeurs du back-office) sans rouvrir `/dev/*`.
    api_docs_enabled: bool = False

    jwt_secret: str = ""
    data_encryption_key: str = ""  # chiffrement des secrets 2FA ; dérivé de jwt_secret si absent
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    challenge_token_minutes: int = 5

    verification_code_minutes: int = 10
    verification_max_attempts: int = 5
    verification_resend_seconds: int = 60

    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    # En complément du verrouillage par compte ci-dessus (contourné en testant des identifiants
    # inexistants, ou en visant des comptes différents depuis une même adresse -- voir services.py).
    login_ip_max_failures: int = 10
    login_ip_window_minutes: int = 15

    local_account_auto_activate: bool = False
    require_2fa_roles: str = "administrateur,agent_anam"

    cors_origins: str = ""  # liste séparée par des virgules

    sms_backend: str = "console"  # console | (orange : à brancher)
    email_backend: str = "console"  # console | smtp
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_from_name: str = "ANAM"
    smtp_starttls: bool = True

    totp_issuer: str = "ANAM"

    # Stockage des médias générés (PDF, images, audios, vidéos) et URL publique de l'API
    storage_dir: str = "./storage"
    public_base_url: str = ""  # ex. https://api.anam.bf ; vide = URLs relatives (/media/...)
    max_upload_mb: int = 25

    # Back-office (application séparée, pas dans ce dépôt) : sert à construire le lien inclus dans le
    # mail envoyé aux agents/administrateurs à la création d'un signalement (voir services.py
    # notify_staff_new_report). Vide par défaut -- le mail est alors envoyé sans lien plutôt qu'avec
    # un lien cassé, le temps que l'URL réelle du back-office soit connue.
    backoffice_base_url: str = ""

    # Chaîne audio/vidéo du Module 1
    module1_dir: str = "../module1"
    citadel_translate_url: str = ""
    citadel_api_email: str = ""
    citadel_api_password: str = ""
    moore_api_base_url: str = ""
    moore_api_token: str = ""
    # "nllb" (actuel) ou "nllb2" : à comparer avec un locuteur natif avant de basculer en production
    moore_model_type: str = "nllb"
    # "citadel" (actuel) ou "mms" (modèle MMS fine-tuné sur la voix du présentateur ANAM) : voix
    # utilisée pour la synthèse mooré. "mms" nécessite le modèle dans module1/models/
    # anam_mos_finetuned/ (pas versionné) -- expérimental, à comparer avec un locuteur natif
    # avant de basculer en production, voir module1/README.md.
    moore_tts_engine: str = "citadel"

    # Observations de stations météo du Module 2 (exports GeoJSON, fournis par l'ANAM)
    module2_dir: str = "../module2"
    # Fichiers GeoJSON déposés ici par l'équipe ANAM : petits (~20 Ko), mais pas versionnés --
    # format pas garanti stable, et pour rester cohérent avec wrf_incoming_dir ci-dessous.
    observations_incoming_dir: str = "../observations_incoming"

    # Prévisions NetCDF du Module 3 (sorties du modèle WRF, fournies par l'ANAM)
    module3_dir: str = "../module3"
    # Fichiers wrfout déposés ici par l'équipe ANAM (USB, SFTP...) : plusieurs Go chacun, jamais
    # par upload HTTP (voir max_upload_mb) ni versionnés. L'API lit ce dossier par nom de fichier.
    wrf_incoming_dir: str = "../wrf_incoming"
    # Au-delà de cette distance, le point de grille le plus proche d'une zone est jugé trop loin
    # pour être fiable (zone hors du domaine couvert par le fichier) : la zone est ignorée.
    wrf_max_distance_km: float = 15.0

    # Diffusion : push (FCM), SMS (Orange), WhatsApp (Cloud API). 'console' = simulation.
    push_backend: str = "console"  # console | fcm
    fcm_credentials_file: str = ""  # clé de compte de service Firebase (JSON)
    orange_client_id: str = ""
    orange_client_secret: str = ""
    orange_sender: str = ""  # ex. +22670000000 (numéro expéditeur enregistré chez Orange)
    orange_sender_name: str = "ANAM"
    whatsapp_backend: str = "console"  # console | cloud
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""

    @property
    def dev_tools(self) -> bool:
        """Outils de développement (/dev/*) : jamais en production."""
        return self.env in {"dev", "test"}

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    @property
    def roles_requiring_2fa(self) -> set[str]:
        return {r.strip() for r in self.require_2fa_roles.split(",") if r.strip()}

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if not s.jwt_secret:
        if s.is_prod:
            raise RuntimeError("JWT_SECRET est obligatoire en production.")
        s.jwt_secret = secrets.token_urlsafe(48)
        log.warning("JWT_SECRET absent : secret éphémère généré (les sessions sautent au redémarrage).")
    if s.is_prod and "console" in (s.sms_backend, s.email_backend, s.push_backend, s.whatsapp_backend):
        raise RuntimeError("En production, aucun backend d'envoi ne peut être 'console' (simulation).")
    return s
