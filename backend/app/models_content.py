"""Modèles des contenus (bulletins, alertes, avis), des zones et de la diffusion."""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import _enum, new_id, utcnow


class AlertLevel(str, enum.Enum):
    """Niveaux de la cartographie. « vert » = aucune alerte active : jamais stocké, calculé pour la carte."""

    jaune = "jaune"
    orange = "orange"
    rouge = "rouge"


LEVEL_ORDER = {"vert": 0, "jaune": 1, "orange": 2, "rouge": 3}


class ContentStatus(str, enum.Enum):
    draft = "draft"  # brouillon, visible seulement du personnel
    published = "published"
    cancelled = "cancelled"  # alerte annulée / avis retiré
    archived = "archived"  # bulletin dépublié


class MediaStatus(str, enum.Enum):
    none = "none"
    processing = "processing"
    ready = "ready"
    failed = "failed"


class AdvisoryKind(str, enum.Enum):
    conseil = "conseil"  # avis et conseils (F6.2)
    planification = "planification"  # avis de planification anticipée (F8.2)


class ZoneKind(str, enum.Enum):
    commune = "commune"
    region = "region"


class Zone(Base):
    __tablename__ = "zones"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[ZoneKind] = mapped_column(_enum(ZoneKind), default=ZoneKind.commune)
    is_pilot: Mapped[bool] = mapped_column(Boolean, default=False)
    # communes des utilisateurs concernées par une alerte sur cette zone (ciblage de la diffusion)
    commune_names: Mapped[list] = mapped_column(JSON, default=list)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    geometry: Mapped[dict | None] = mapped_column(JSON)  # GeoJSON (Polygon/MultiPolygon), fourni par l'ANAM


class AlertType(Base):
    __tablename__ = "alert_types"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    label_fr: Mapped[str] = mapped_column(String(80))
    label_en: Mapped[str | None] = mapped_column(String(80))
    label_mos: Mapped[str | None] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class PreventionMessage(Base):
    __tablename__ = "prevention_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    alert_type_id: Mapped[str] = mapped_column(ForeignKey("alert_types.id", ondelete="CASCADE"), index=True)
    text_fr: Mapped[str] = mapped_column(Text)
    text_en: Mapped[str | None] = mapped_column(Text)
    text_mos: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    alert_type_id: Mapped[str] = mapped_column(ForeignKey("alert_types.id"), index=True)
    level: Mapped[AlertLevel] = mapped_column(_enum(AlertLevel))
    title: Mapped[str] = mapped_column(String(200))
    raw_text: Mapped[str] = mapped_column(Text)  # texte de l'alerte tel que rédigé (format WhatsApp)
    parsed: Mapped[dict | None] = mapped_column(JSON)  # sections reconnues (situation, évolution, risques, conseils)
    texts: Mapped[dict | None] = mapped_column(JSON)  # texte lu par langue : {fr, en, mos}
    status: Mapped[ContentStatus] = mapped_column(_enum(ContentStatus), default=ContentStatus.draft, index=True)
    image_path: Mapped[str | None] = mapped_column(String(255))
    media: Mapped[dict | None] = mapped_column(JSON)  # {fr: {audio, video}, en: {...}, mos: {...}} (chemins relatifs)
    media_status: Mapped[MediaStatus] = mapped_column(_enum(MediaStatus), default=MediaStatus.none)
    media_error: Mapped[str | None] = mapped_column(String(500))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)


class AlertZone(Base):
    __tablename__ = "alert_zones"
    __table_args__ = (UniqueConstraint("alert_id", "zone_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_id: Mapped[str] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    zone_id: Mapped[str] = mapped_column(ForeignKey("zones.id", ondelete="CASCADE"), index=True)


class Partner(Base):
    """Partenaire associé à un bulletin (ex. Reclim) -- facultatif : un bulletin sans partenaire
    est un bulletin "Général" (ANAM seule), `Bulletin.partner_id` reste alors à None."""

    __tablename__ = "partners"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    logo_path: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PartnerZone(Base):
    """Zones attribuées à un partenaire (ex. Reclim actif à Kaya et Ziniaré) -- plusieurs partenaires
    peuvent couvrir la même zone, pas de contrainte d'exclusivité. Table de liaison simple (pas de
    relation ORM dans ce projet, voir CLAUDE.md) : jointure manuelle côté routeur."""

    __tablename__ = "partner_zones"

    partner_id: Mapped[str] = mapped_column(ForeignKey("partners.id", ondelete="CASCADE"), primary_key=True)
    zone_id: Mapped[str] = mapped_column(ForeignKey("zones.id", ondelete="CASCADE"), primary_key=True)


class ReportStatus(str, enum.Enum):
    nouveau = "nouveau"
    en_cours = "en_cours"
    valide = "valide"
    rejete = "rejete"


class ReportEventType(str, enum.Enum):
    """Mêmes 4 valeurs que l'app mobile (`ReportType`, lib/models/report.dart) -- un signalement
    choisit parmi un type fixe, pas une `AlertType` gérée en base comme pour les alertes."""
    flood = "flood"
    wind = "wind"
    heavyRain = "heavyRain"
    other = "other"


class ReportSeverity(str, enum.Enum):
    low = "low"
    moderate = "moderate"
    severe = "severe"


class Report(Base):
    """Signalement : un utilisateur CONNECTÉ décrit un événement vu sur le terrain (≠ `Alert`, message
    officiel émis par Météo Burkina). Jamais public : visible seulement par son auteur et par le
    personnel (`content:manage`) -- voir l'accès média dédié dans `routers/platform.py`.
    Champs alignés sur ce qu'envoie l'app mobile (voir lib/services/report_service.dart) : un type et
    une sévérité fixes (pas de table `alert_types`), une commune en texte libre (déjà contrainte côté
    app par le sélecteur de commune), jusqu'à 3 photos et un message vocal facultatifs."""

    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    type: Mapped[ReportEventType] = mapped_column(_enum(ReportEventType), index=True)
    severity: Mapped[ReportSeverity] = mapped_column(_enum(ReportSeverity))
    commune: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    photos: Mapped[list[str] | None] = mapped_column(JSON)  # jusqu'à 3 chemins relatifs (storage.rel)
    voice_note_path: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[ReportStatus] = mapped_column(_enum(ReportStatus), default=ReportStatus.nouveau, index=True)
    review_note: Mapped[str | None] = mapped_column(String(300))
    alert_id: Mapped[str | None] = mapped_column(ForeignKey("alerts.id", ondelete="SET NULL"))
    created_by_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    reviewed_by_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Bulletin(Base):
    __tablename__ = "bulletins"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    bulletin_type: Mapped[str] = mapped_column(String(60), default="bulletin-quotidien", index=True)
    partner_id: Mapped[str | None] = mapped_column(ForeignKey("partners.id", ondelete="SET NULL"), index=True)
    date_text: Mapped[str | None] = mapped_column(String(80))  # date telle qu'écrite dans le PDF
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    status: Mapped[ContentStatus] = mapped_column(_enum(ContentStatus), default=ContentStatus.draft, index=True)
    pdf_path: Mapped[str | None] = mapped_column(String(255))
    parsed: Mapped[dict | None] = mapped_column(JSON)  # champs structurés, selon bulletin_type (voir app/scraping/parsers)
    texts: Mapped[dict | None] = mapped_column(JSON)  # {fr, en, mos}
    media: Mapped[dict | None] = mapped_column(JSON)
    media_status: Mapped[MediaStatus] = mapped_column(_enum(MediaStatus), default=MediaStatus.none)
    media_error: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)


class ExternalDocumentStatus(str, enum.Enum):
    new = "new"
    promoted = "promoted"  # type parlable : a produit un Bulletin, voir promoted_bulletin_id
    failed = "failed"  # extraction impossible ou écarté par le garde-fou -- jamais public


class ExternalDocument(Base):
    """Document récupéré automatiquement sur meteoburkina.bf (scraper, voir backend/scripts/
    auto_scrape_meteoburkina.py). Les 8 types "parlables" produisent en plus un vrai `Bulletin`
    (promoted_bulletin_id) avec audio/vidéo ; les 6 types "rapport" restent uniquement consultables
    ici. Publication automatique : pas de brouillon, `status` sert seulement au suivi interne."""

    __tablename__ = "external_documents"
    __table_args__ = (UniqueConstraint("source_url", name="uq_external_document_source_url"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_type: Mapped[str] = mapped_column(String(60), index=True)  # slug, voir app/scraping/types.py
    source_url: Mapped[str] = mapped_column(String(500))
    title: Mapped[str] = mapped_column(String(300))
    published_label: Mapped[str | None] = mapped_column(String(120))  # ex. "N°31", "23 Novembre 2026"
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    pdf_path: Mapped[str | None] = mapped_column(String(255))
    raw_text: Mapped[str] = mapped_column(Text)
    parsed: Mapped[dict | None] = mapped_column(JSON)
    partner_id: Mapped[str | None] = mapped_column(ForeignKey("partners.id", ondelete="SET NULL"))
    status: Mapped[ExternalDocumentStatus] = mapped_column(_enum(ExternalDocumentStatus),
                                                            default=ExternalDocumentStatus.new, index=True)
    status_detail: Mapped[str | None] = mapped_column(String(500))  # raison si failed
    promoted_bulletin_id: Mapped[str | None] = mapped_column(ForeignKey("bulletins.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Advisory(Base):
    """Avis et conseils (F6.2) et avis de planification anticipée (F8.2)."""

    __tablename__ = "advisories"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[AdvisoryKind] = mapped_column(_enum(AdvisoryKind), index=True)
    title_fr: Mapped[str] = mapped_column(String(200))
    title_en: Mapped[str | None] = mapped_column(String(200))
    title_mos: Mapped[str | None] = mapped_column(String(200))
    body_fr: Mapped[str] = mapped_column(Text)
    body_en: Mapped[str | None] = mapped_column(Text)
    body_mos: Mapped[str | None] = mapped_column(Text)
    status: Mapped[ContentStatus] = mapped_column(_enum(ContentStatus), default=ContentStatus.draft, index=True)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)


# ------------------------------------------------------------------ appareils et diffusion
class DeviceToken(Base):
    __tablename__ = "device_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token: Mapped[str] = mapped_column(String(512), unique=True)  # jeton FCM
    platform: Mapped[str] = mapped_column(String(10), default="android")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Broadcast(Base):
    __tablename__ = "broadcasts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    content_type: Mapped[str] = mapped_column(String(20), index=True)  # alert | bulletin | advisory
    content_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued | running | done | failed
    trigger: Mapped[str] = mapped_column(String(10), default="manual")  # auto | manual
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    target_count: Mapped[int] = mapped_column(Integer, default=0)
    sent_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(String(500))


class Delivery(Base):
    __tablename__ = "deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    broadcast_id: Mapped[str] = mapped_column(ForeignKey("broadcasts.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    channel: Mapped[str] = mapped_column(String(10), index=True)  # sms | push | email | whatsapp
    recipient: Mapped[str] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued | sent | simulated | failed
    error: Mapped[str | None] = mapped_column(String(300))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict | list | str | int | bool | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    content_type: Mapped[str] = mapped_column(String(20), index=True)
    content_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # view | play_audio | play_video | share
    language: Mapped[str | None] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


# ============================================================== Module 3 : prévisions NetCDF (WRF)
class ForecastRun(Base):
    """Un fichier WRF ingéré (une journée, un domaine) -- ou, pour le format réellement reçu sur
    CITADEL ("WEBGIS", un fichier par échéance horaire plutôt que par journée, voir
    module3/README.md), un dossier de run regroupant tous ses fichiers horaires. Le(s) fichier(s)
    source(nt) reste(nt) sur disque dans `wrf_incoming_dir` (plusieurs Go : jamais en base, jamais
    dans le stockage applicatif habituel) ; seul le résumé par zone (ZoneForecast) est conservé."""

    __tablename__ = "forecast_runs"
    __table_args__ = (UniqueConstraint("source_file", name="uq_forecast_run_source_file"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    # ex. "wrfout_d02_2022-05-23_01-00-00" (fichier unique) ou "20261216_00h" (dossier de run "WEBGIS")
    source_file: Mapped[str] = mapped_column(String(255))
    domain: Mapped[str] = mapped_column(String(10))  # ex. "d02"
    forecast_date: Mapped[str | None] = mapped_column(String(10))  # AAAA-MM-JJ, lu dans le fichier
    status: Mapped[MediaStatus] = mapped_column(_enum(MediaStatus), default=MediaStatus.none)
    error: Mapped[str | None] = mapped_column(String(500))
    zones_done: Mapped[int] = mapped_column(Integer, default=0)
    zones_skipped: Mapped[int] = mapped_column(Integer, default=0)  # hors domaine ou sans coordonnées
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class ZoneForecast(Base):
    """Résumé journalier des prévisions WRF au point de grille le plus proche d'une zone. Une ligne
    par (run, zone). `distance_km` mesure l'écart entre la zone et le point de grille utilisé (grille
    à 3 km) : une valeur élevée signale une zone hors du domaine couvert par le fichier."""

    __tablename__ = "zone_forecasts"
    __table_args__ = (UniqueConstraint("run_id", "zone_id", name="uq_zone_forecast_run_zone"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("forecast_runs.id", ondelete="CASCADE"), index=True)
    zone_id: Mapped[str] = mapped_column(ForeignKey("zones.id", ondelete="CASCADE"), index=True)
    forecast_date: Mapped[str] = mapped_column(String(10), index=True)  # AAAA-MM-JJ, dupliqué pour filtrer sans jointure
    distance_km: Mapped[float] = mapped_column(Float)
    temp_min_c: Mapped[float] = mapped_column(Float)
    temp_max_c: Mapped[float] = mapped_column(Float)
    temp_mean_c: Mapped[float] = mapped_column(Float)
    precip_total_mm: Mapped[float] = mapped_column(Float)
    wind_speed_mean_ms: Mapped[float] = mapped_column(Float)
    wind_speed_max_ms: Mapped[float] = mapped_column(Float)
    humidity_mean_pct: Mapped[float] = mapped_column(Float)
    # Variables "étendues" (nébulosité, rayonnement, hauteur de couche limite, humidité/température
    # du sol...), cf. module3.wrf_reader.EXTENDED_VARIABLES -- {cle: valeur}, pas une colonne par
    # variable pour pouvoir en ajouter sans migration. Le reste des 242 variables du fichier WRF
    # n'est PAS stocké (ni ici ni ailleurs) : accessible à la demande via GET /forecasts/raw tant
    # que le fichier source existe encore dans wrf_incoming_dir, cf. module3/README.md.
    extended: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Audio mooré "météo du point" (carte de l'app) : généré automatiquement pour les 351 zones à
    # chaque ingestion (voir forecast_jobs.run_forecast_ingest) -- aucun endpoint ne déclenche cette
    # génération à la demande, l'app ne fait que lire `audio_url` (GET /forecasts, public, comme le
    # reste des prévisions) une fois `audio_status == "ready"`.
    audio_status: Mapped[MediaStatus] = mapped_column(_enum(MediaStatus), default=MediaStatus.none)
    audio_mos_path: Mapped[str | None] = mapped_column(String(255))
    audio_error: Mapped[str | None] = mapped_column(String(500))


# ============================================================== Module 2 : observations de stations (GeoJSON)
class Station(Base):
    """Station météo physique de l'ANAM -- un référentiel à part de `Zone` (noms et nombre
    différents des 351 communes). Nom gardé tel que fourni par l'ANAM, verbatim : des quasi-
    doublons existent dans les exports reçus (ex. "Mane"/"Mané") et ne sont pas fusionnés
    automatiquement, voir module2/README.md."""

    __tablename__ = "stations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    # Code stable de l'export Excel officiel (ex. "200078W", colonne EG_GH_ID) -- absent des
    # anciens exports GeoJSON (échantillon ponctuel, jamais vraiment exploité). Permet d'identifier
    # une station de façon fiable même en cas de quasi-doublon de nom (voir module2/README.md) ;
    # NULL pour une station connue seulement via l'ancien format.
    external_id: Mapped[str | None] = mapped_column(String(20), unique=True, index=True)
    # Type de capteur tel que fourni par l'ANAM (ex. "ADCON", "CLASSIQUE", "PULSONIC").
    station_kind: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StationObservation(Base):
    """Relevé RÉEL d'une station pour un jour donné (mesure, pas une prévision -- contrairement
    au Module 3). Une ligne par (station, date) ; les colonnes se remplissent au fur et à mesure
    des imports (température, pluviométrie, humidité ne sont pas forcément reçues le même jour
    pour la même station, cf. module2/README.md)."""

    __tablename__ = "station_observations"
    __table_args__ = (UniqueConstraint("station_id", "observed_date", name="uq_station_observation_date"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    station_id: Mapped[str] = mapped_column(ForeignKey("stations.id", ondelete="CASCADE"), index=True)
    observed_date: Mapped[str] = mapped_column(String(10), index=True)  # AAAA-MM-JJ
    temp_min_c: Mapped[float | None] = mapped_column(Float)
    temp_max_c: Mapped[float | None] = mapped_column(Float)
    humidity_min_pct: Mapped[float | None] = mapped_column(Float)
    humidity_max_pct: Mapped[float | None] = mapped_column(Float)
    rainfall_mm: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    # Audio mooré "météo du point" : même principe que ZoneForecast.audio_status (voir plus haut),
    # régénéré à chaque import touchant cette observation -- température/pluviométrie/humidité
    # pouvant arriver séparément (voir observation_jobs.ingest_file), le texte généré ne mentionne
    # que ce qui est disponible au moment de la génération.
    audio_status: Mapped[MediaStatus] = mapped_column(_enum(MediaStatus), default=MediaStatus.none)
    audio_mos_path: Mapped[str | None] = mapped_column(String(255))
    audio_error: Mapped[str | None] = mapped_column(String(500))
