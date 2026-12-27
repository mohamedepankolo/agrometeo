from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import Role
from .models_content import (AdvisoryKind, AlertLevel, ContentStatus, MediaStatus, ReportEventType,
                             ReportSeverity, ReportStatus, ZoneKind)

Lang = Literal["fr", "en", "mos"]


# ------------------------------------------------------------------ zones
def _check_geometry(v):
    if v is not None and v.get("type") not in {"Polygon", "MultiPolygon"}:
        raise ValueError("La géométrie doit être un GeoJSON Polygon ou MultiPolygon.")
    return v


class ZoneOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    kind: ZoneKind
    is_pilot: bool
    commune_names: list[str]
    latitude: float | None
    longitude: float | None


class ZoneDetail(ZoneOut):
    geometry: dict | None


class ZoneWrite(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: ZoneKind = ZoneKind.commune
    is_pilot: bool = False
    commune_names: list[str] = []
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    geometry: dict | None = Field(default=None, description="GeoJSON Polygon ou MultiPolygon")

    _geometry = field_validator("geometry")(_check_geometry)


class ZoneUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    kind: ZoneKind | None = None
    is_pilot: bool | None = None
    commune_names: list[str] | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    geometry: dict | None = None

    _geometry = field_validator("geometry")(_check_geometry)


# ------------------------------------------------------------------ types d'alerte et prévention
class AlertTypeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str
    label_fr: str
    label_en: str | None
    label_mos: str | None
    active: bool


class AlertTypeWrite(BaseModel):
    code: str = Field(pattern=r"^[a-z0-9_]{2,40}$")
    label_fr: str = Field(min_length=2, max_length=80)
    label_en: str | None = None
    label_mos: str | None = None
    active: bool = True


class AlertTypeUpdate(BaseModel):
    label_fr: str | None = Field(default=None, min_length=2, max_length=80)
    label_en: str | None = None
    label_mos: str | None = None
    active: bool | None = None


class PreventionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    alert_type_id: str
    text_fr: str
    text_en: str | None
    text_mos: str | None
    active: bool


class PreventionWrite(BaseModel):
    alert_type_id: str
    text_fr: str = Field(min_length=3)
    text_en: str | None = None
    text_mos: str | None = None
    active: bool = True


class PreventionUpdate(BaseModel):
    text_fr: str | None = Field(default=None, min_length=3)
    text_en: str | None = None
    text_mos: str | None = None
    active: bool | None = None


class TranslateRequest(BaseModel):
    langs: list[Literal["en", "mos"]] = ["en", "mos"]
    overwrite: bool = False


# ------------------------------------------------------------------ médias
class MediaFiles(BaseModel):
    audio: str | None = None
    video: str | None = None


class MediaInfo(BaseModel):
    status: MediaStatus
    error: str | None = Field(
        default=None,
        description="Si `failed` : la cause de l'échec. Si `ready` : avertissement éventuel "
                    "(ex. une langue n'a pas pu être générée ; elle est alors absente de `files`).")
    files: dict[Lang, MediaFiles] = {}


# ------------------------------------------------------------------ auteur (alertes, signalements)
class AuthorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str | None
    username: str | None
    role: Role


# ------------------------------------------------------------------ alertes
class AlertCreate(BaseModel):
    alert_type_id: str
    level: AlertLevel
    raw_text: str = Field(min_length=10, description="Texte de l'alerte, tel que rédigé (format WhatsApp accepté)")
    title: str | None = Field(default=None, max_length=200)
    zone_ids: list[str] = []
    valid_until: datetime | None = Field(default=None, description="UTC ; par défaut : maintenant + durée de validité configurée")
    source_report_id: str | None = Field(default=None, description="Signalement à l'origine de cette alerte, "
                                                                   "le cas échéant (voir POST /reports)")


class AlertUpdate(BaseModel):
    alert_type_id: str | None = None
    level: AlertLevel | None = None
    raw_text: str | None = Field(default=None, min_length=10)
    title: str | None = Field(default=None, max_length=200)
    zone_ids: list[str] | None = None
    valid_until: datetime | None = None


class AlertPreviewRequest(BaseModel):
    raw_text: str


class AlertOut(BaseModel):
    id: str
    type: AlertTypeOut
    level: AlertLevel
    title: str
    status: ContentStatus
    is_active: bool = Field(description="Publiée et non expirée")
    zones: list[ZoneOut]
    parsed: dict | None
    texts: dict[Lang, str] | None = Field(description="Texte lu, par langue (disponible quand les médias sont prêts)")
    prevention: list[PreventionOut]
    image_url: str | None
    media: MediaInfo
    valid_until: datetime | None
    created_at: datetime
    published_at: datetime | None
    source: str
    raw_text: str | None = Field(default=None, description="Réservé au personnel")
    created_by: AuthorOut | None = Field(default=None, description="Agent ayant créé l'alerte")


class AlertList(BaseModel):
    total: int
    items: list[AlertOut]


# ------------------------------------------------------------------ signalements (≠ alertes)
class ReportReview(BaseModel):
    status: Literal["en_cours", "valide", "rejete"]
    review_note: str | None = Field(default=None, max_length=300)
    alert_id: str | None = None


class ReportOut(BaseModel):
    id: str
    type: ReportEventType
    severity: ReportSeverity
    commune: str
    latitude: float | None
    longitude: float | None
    description: str
    photo_urls: list[str]
    voice_note_url: str | None
    status: ReportStatus
    review_note: str | None
    alert_id: str | None
    created_by: AuthorOut | None
    created_at: datetime


class ReportList(BaseModel):
    total: int
    items: list[ReportOut]


# ------------------------------------------------------------------ bulletins
class BulletinOut(BaseModel):
    id: str
    title: str
    bulletin_type: str
    partner_id: str | None
    partner_name: str | None
    date_text: str | None
    issued_at: datetime | None
    status: ContentStatus
    parsed: dict | None
    texts: dict[Lang, str] | None
    pdf_url: str | None
    media: MediaInfo
    created_at: datetime
    published_at: datetime | None
    source: str
    valid_until: datetime | None = Field(
        default=None, description="Jusqu'à quand ce bulletin doit être affiché comme le bulletin courant "
                                   "(ex. quotidien : 24h après son émission, donc 12h->12h prochain, "
                                   "18h->18h prochain). Null si la notion ne s'applique pas à ce type. "
                                   "Ne change pas le comportement de GET /bulletins/latest (qui renvoie toujours "
                                   "le plus récent, expiré ou non) -- à utiliser côté client pour décider s'il "
                                   "faut encore le présenter comme \"courant\" ou basculer vers l'historique.")


class BulletinList(BaseModel):
    total: int
    items: list[BulletinOut]


class BulletinUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    partner_id: str | None = Field(default=None, description="Changer le partenaire associé (null = Général)")
    bulletin_type: str | None = Field(default=None, description="Changer le type (voir GET /bulletins/types)")


class BulletinTypeOut(BaseModel):
    slug: str
    label_fr: str


# ------------------------------------------------------------------ partenaires
class PartnerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    logo_url: str | None
    description: str | None
    zones: list[ZoneOut]
    created_at: datetime


class PartnerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    zone_ids: list[str] | None = Field(default=None, description="Remplace la liste complète des zones "
                                                                  "attribuées ; absent = inchangé, [] = aucune.")


# ------------------------------------------------------------------ documents externes (scraper)
class ExternalDocumentOut(BaseModel):
    id: str
    source_type: str
    source_url: str
    title: str
    published_label: str | None
    issued_at: datetime | None
    pdf_url: str | None
    parsed: dict | None
    partner_id: str | None
    status: str
    promoted_bulletin_id: str | None
    created_at: datetime


class ExternalDocumentList(BaseModel):
    total: int
    items: list[ExternalDocumentOut]


# ------------------------------------------------------------------ avis
class AdvisoryWrite(BaseModel):
    kind: AdvisoryKind
    title_fr: str = Field(min_length=2, max_length=200)
    body_fr: str = Field(min_length=3)
    title_en: str | None = None
    title_mos: str | None = None
    body_en: str | None = None
    body_mos: str | None = None


class AdvisoryUpdate(BaseModel):
    title_fr: str | None = Field(default=None, min_length=2, max_length=200)
    body_fr: str | None = Field(default=None, min_length=3)
    title_en: str | None = None
    title_mos: str | None = None
    body_en: str | None = None
    body_mos: str | None = None


class AdvisoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: AdvisoryKind
    title_fr: str
    title_en: str | None
    title_mos: str | None
    body_fr: str
    body_en: str | None
    body_mos: str | None
    status: ContentStatus
    created_at: datetime
    published_at: datetime | None


class AdvisoryList(BaseModel):
    total: int
    items: list[AdvisoryOut]


# ------------------------------------------------------------------ carte
class MapAlertSummary(BaseModel):
    id: str
    title: str
    level: AlertLevel
    type_code: str
    valid_until: datetime | None


class MapZone(BaseModel):
    zone: ZoneDetail
    level: Literal["vert", "jaune", "orange", "rouge"]
    alerts: list[MapAlertSummary]


class AlertMap(BaseModel):
    zones: list[MapZone]
    national_alerts: list[MapAlertSummary] = Field(description="Alertes actives sans zone précise (tout le territoire)")


# ------------------------------------------------------------------ diffusion
class BroadcastOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    content_type: str
    content_id: str
    status: str
    trigger: str
    created_at: datetime
    finished_at: datetime | None
    target_count: int
    sent_count: int
    failed_count: int
    note: str | None


class BroadcastList(BaseModel):
    total: int
    items: list[BroadcastOut]


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    channel: str
    recipient: str
    status: str
    error: str | None
    sent_at: datetime | None


class BroadcastDetail(BroadcastOut):
    by_channel: dict[str, dict[str, int]] = Field(description="Décompte des envois par canal et par statut")
    deliveries: list[DeliveryOut]


class ShareKit(BaseModel):
    """Contenu prêt à publier manuellement (WhatsApp, réseaux sociaux) : texte formaté et liens médias."""

    text: dict[Lang, str]
    media: dict[Lang, MediaFiles]
    image_url: str | None = None
    note: str


# ------------------------------------------------------------------ appareils, événements
class DeviceRegister(BaseModel):
    token: str = Field(min_length=10, max_length=512, description="Jeton Firebase (FCM) de l'appareil")
    platform: Literal["android", "ios", "web"] = "android"


class DeviceUnregister(BaseModel):
    token: str = Field(min_length=10, max_length=512, description="Jeton Firebase (FCM) de l'appareil")


class UsageEventIn(BaseModel):
    content_type: Literal["alert", "bulletin", "advisory"]
    content_id: str
    kind: Literal["view", "play_audio", "play_video", "share"] = "view"
    language: Lang | None = None


class SettingsUpdate(BaseModel):
    values: dict[str, Any] = Field(description="Paramètres à modifier : {clé: valeur}")


# ------------------------------------------------------------------ configuration, rôles, aperçu
class LanguageInfo(BaseModel):
    code: Lang
    label: str


class AlertLevelInfo(BaseModel):
    code: Literal["vert", "jaune", "orange", "rouge"]
    label: str
    color: str = Field(description="Couleur à utiliser (hexadécimal)")


class ConfigOut(BaseModel):
    platform_name: str
    default_language: Lang
    languages: list[LanguageInfo]
    communes: list[str]
    alert_levels: list[AlertLevelInfo]
    notification_channels: list[Literal["push", "sms", "email"]]
    source_citation: str = Field(description="Mention de source à afficher sur les contenus")


class RoleInfo(BaseModel):
    role: str
    label: str
    permissions: list[str]
    requires_2fa: bool


class RolesOut(BaseModel):
    roles: list[RoleInfo]
    permissions: dict[str, str] = Field(description="Code de permission -> description")


class AlertPreview(BaseModel):
    date_text: str | None = None
    situation: str = ""
    evolution: str = ""
    risques: list[str] = []
    conseils_intro: str | None = None
    conseils: list[str] = []


# ------------------------------------------------------------------ back-office
class CommuneCount(BaseModel):
    commune: str
    users: int


class DashboardUsers(BaseModel):
    total: int
    by_status: dict[str, int]
    by_role: dict[str, int]
    active_by_commune: list[CommuneCount]


class DashboardContent(BaseModel):
    bulletins_published: int
    bulletins_draft: int
    alerts_published: int
    alerts_active: int
    alerts_draft: int
    advisories_published: int
    media_failed: int = Field(description="Bulletins/alertes dont la génération audio-vidéo a échoué")


class DashboardDiffusion(BaseModel):
    deliveries_by_channel: dict[str, dict[str, int]] = Field(description="canal -> statut -> nombre d'envois")
    recent_broadcasts: list[BroadcastOut]


class DashboardOut(BaseModel):
    users: DashboardUsers
    content: DashboardContent
    diffusion: DashboardDiffusion
    usage_last_7_days: dict[str, int] = Field(description="type d'événement -> nombre")


class TopContent(BaseModel):
    content_type: str
    content_id: str
    events: int


class UsageOut(BaseModel):
    days: int
    by_day: dict[str, dict[str, int]] = Field(description="date -> type d'événement -> nombre")
    by_language: dict[str, int]
    top_content: list[TopContent]


class SmsPilotOut(BaseModel):
    target_users: int
    users_opted_in_sms: int = Field(description="Comptes actifs ayant choisi le SMS")
    distinct_recipients_reached: int
    deliveries_by_status: dict[str, int]
    progress: float | None = Field(description="Avancement vers l'objectif, entre 0 et 1")


# ------------------------------------------------------------------ Module 3 : prévisions NetCDF (WRF)
class ForecastIngestRequest(BaseModel):
    filename: str = Field(description="Nom du fichier wrfout, ou d'un dossier de run \"WEBGIS\" "
                                      "(plusieurs fichiers, un par échéance horaire -- voir "
                                      "module3/README.md), dans le dossier d'arrivée "
                                      "(wrf_incoming_dir) -- voir GET /forecasts/incoming. "
                                      "Ex. 'wrfout_d02_2022-05-23_01-00-00' ou '20261216_00h'")


class ForecastRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source_file: str
    domain: str
    forecast_date: str | None
    status: MediaStatus
    error: str | None
    zones_done: int
    zones_skipped: int
    created_at: datetime
    finished_at: datetime | None
    source_available: bool = Field(description="Le fichier/dossier source est encore présent dans "
                                                "wrf_incoming_dir -- si faux, GET /forecasts/raw échouera "
                                                "pour ce run (nettoyage périodique du dossier) ; les résumés "
                                                "par zone déjà calculés (GET /forecasts) restent disponibles.")


class ZoneForecastOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    zone_id: str
    zone_name: str
    forecast_date: str
    distance_km: float
    temp_min_c: float
    temp_max_c: float
    temp_mean_c: float
    precip_total_mm: float
    wind_speed_mean_ms: float
    wind_speed_max_ms: float
    humidity_mean_pct: float
    extended: dict[str, float] | None = Field(description="Variables étendues (nébulosité, rayonnement, "
                                                           "sol...) ; absent si non calculées pour cette ligne")
    audio_status: MediaStatus = Field(description="Audio mooré \"météo du point\" : généré automatiquement "
                                                   "à l'ingestion (aucun endpoint ne le déclenche à la demande) -- "
                                                   "\"processing\" pendant la génération, \"ready\"/\"failed\" ensuite")
    audio_url: str | None = Field(default=None, description="URL de l'audio mooré une fois audio_status=\"ready\"")


class WrfVariableOut(BaseModel):
    name: str
    description: str
    units: str
    dims: list[str]
    in_core: bool
    in_extended: bool


class RawVariableOut(BaseModel):
    variable: str
    level: int | None
    distance_km: float
    hourly_values: list[float]
    min: float
    max: float
    mean: float


class RawVariablesResponse(BaseModel):
    zone_id: str
    zone_name: str
    forecast_date: str | None
    results: dict[str, RawVariableOut]
    errors: dict[str, str] = Field(default_factory=dict, description="Variable -> raison de l'échec (absente du fichier, mauvaise dimension...)")


# ------------------------------------------------------------------ Module 2 : observations de stations (GeoJSON)
class ObservationIngestRequest(BaseModel):
    filename: str = Field(description="Nom du fichier GeoJSON dans le dossier d'arrivée "
                                      "(observations_incoming_dir), ex. 'exporttemp.geojson'")


class ObservationIngestResult(BaseModel):
    kind: Literal["temperature", "pluviometrie", "humidite"]
    observed_date: str
    stations_created: int
    stations_updated: int


class StationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    latitude: float
    longitude: float
    external_id: str | None = Field(default=None, description="Code stable de l'export Excel officiel (ex. \"200078W\") ; "
                                                              "absent pour une station connue seulement via l'ancien format GeoJSON")
    station_kind: str | None = Field(default=None, description="Type de capteur (ex. \"ADCON\", \"CLASSIQUE\", \"PULSONIC\")")


class StationObservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    station_id: str
    station_name: str
    observed_date: str
    temp_min_c: float | None
    temp_max_c: float | None
    humidity_min_pct: float | None
    humidity_max_pct: float | None
    rainfall_mm: float | None
    audio_status: MediaStatus = Field(description="Audio mooré \"météo du point\" : généré automatiquement "
                                                   "à chaque import touchant ce relevé (aucun endpoint ne le "
                                                   "déclenche à la demande) -- \"processing\" pendant la "
                                                   "génération, \"ready\"/\"failed\" ensuite")
    audio_url: str | None = Field(default=None, description="URL de l'audio mooré une fois audio_status=\"ready\"")
