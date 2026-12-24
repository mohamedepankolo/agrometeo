"""Routes transverses pour les applications : médias, événements d'usage, appareils, rôles, configuration publique."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage
from ..config import get_settings
from ..db import get_db
from ..models import User
from ..models_content import Alert, Bulletin, ContentStatus, DeviceToken, ExternalDocument, Partner, Report, UsageEvent
from ..rbac import (
    PERMISSION_LABELS,
    ROLE_LABELS,
    ROLE_PERMISSIONS,
    get_current_user,
    get_optional_user,
    has_permission,
)
from ..schemas_content import ConfigOut, DeviceRegister, DeviceUnregister, RolesOut, UsageEventIn
from ..seed import all_commune_names, get_setting

router = APIRouter(tags=["Plateforme"])

ALERT_LEVELS = [
    {"code": "vert", "label": "Aucune alerte", "color": "#2E7D32"},
    {"code": "jaune", "label": "Soyez attentif", "color": "#F9A825"},
    {"code": "orange", "label": "Soyez très vigilant", "color": "#EF6C00"},
    {"code": "rouge", "label": "Vigilance absolue", "color": "#C62828"},
]
LANGUAGES = [{"code": "fr", "label": "Français"}, {"code": "mos", "label": "Mooré"}, {"code": "en", "label": "English"}]


@router.get("/config", response_model=ConfigOut)
def public_config(db: Session = Depends(get_db)):
    """Configuration publique pour l'application : langues, communes, niveaux d'alerte et couleurs, source à citer."""
    return {
        "platform_name": get_setting(db, "platform.name"),
        "default_language": get_setting(db, "platform.default_language"),
        "languages": LANGUAGES,
        "communes": sorted(all_commune_names()),
        "alert_levels": ALERT_LEVELS,
        "notification_channels": ["push", "sms", "email"],
        "source_citation": get_setting(db, "platform.source_citation"),
    }


@router.get("/roles", response_model=RolesOut)
def roles_and_permissions():
    """Les 5 rôles, leurs permissions, et ceux dont la connexion exige la 2FA. Public (aucune donnée sensible)."""
    need_2fa = get_settings().roles_requiring_2fa
    return {
        "roles": [{"role": r.value, "label": ROLE_LABELS[r], "permissions": sorted(perms),
                   "requires_2fa": r.value in need_2fa} for r, perms in ROLE_PERMISSIONS.items()],
        "permissions": PERMISSION_LABELS,
    }


# ============================================================== médias
@router.get("/media/{path:path}", response_class=FileResponse, tags=["Médias"])
def get_media(path: str,
              exp: int | None = Query(default=None, include_in_schema=False),
              sig: str | None = Query(default=None, include_in_schema=False),
              user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)):
    """Fichier généré (audio, vidéo, image, PDF). Les médias des contenus **publiés** sont publics ; ceux
    des brouillons ne sont lisibles que par le personnel (en-tête `Authorization`) ou via un lien signé
    et temporaire (`?exp=&sig=`, déjà inclus dans l'URL fournie par l'API quand nécessaire -- jamais
    besoin de coller un jeton d'accès dans l'URL), à l'exception de la photo d'une alerte (`image_url`) :
    toujours publique et permanente, même en brouillon, pour un aperçu immédiat au back-office. Les
    photos et le message vocal de **signalement** (`reports`) ne sont jamais publics, quel que soit leur
    statut : accessibles soit via le lien signé, soit (sans ce lien) par leur auteur et le personnel.
    Les URLs à utiliser sont fournies dans les champs `media` / `image_url` / `pdf_url` des contenus."""
    not_found = HTTPException(status.HTTP_404_NOT_FOUND, "Fichier introuvable.")
    parts = path.split("/")
    if len(parts) < 3 or parts[0] not in {"alerts", "bulletins", "avatars", "partners", "external_documents", "reports"}:
        raise not_found

    def _signature_ok() -> bool:
        return exp is not None and sig is not None and storage.verify_media_signature(path, exp, sig)

    is_public = True
    if parts[0] in ("avatars", "partners", "external_documents"):
        # Pas de notion de brouillon/publié pour ces 3 : avatar public dès l'envoi, logo de partenaire
        # public dès l'envoi, document externe public dès l'ingestion (publication automatique du
        # scraper, voir ExternalDocument). Juste vérifier que la ligne existe encore.
        model = {"avatars": User, "partners": Partner, "external_documents": ExternalDocument}[parts[0]]
        if db.get(model, parts[1]) is None:
            raise not_found
    elif parts[0] == "reports":
        report = db.get(Report, parts[1])
        if report is None:
            raise not_found
        is_public = False  # jamais public, voir docstring
        if not _signature_ok():
            if report.created_by_id != (user.id if user else None) and not has_permission(user, "content:manage"):
                raise not_found
    else:
        row = db.get(Alert if parts[0] == "alerts" else Bulletin, parts[1])
        if row is None:
            raise not_found
        if parts[0] == "alerts" and len(parts) >= 3 and parts[2].startswith("image"):
            # Photo de l'alerte (PUT /alerts/{id}/image) : toujours publique, même en brouillon --
            # le back-office doit pouvoir l'afficher dans un <img> juste après l'envoi, avant publication,
            # sans pouvoir y attacher d'en-tête Authorization. Contrairement aux audios/vidéos générés
            # (sous .../media/, eux restent gardés jusqu'à publication) et aux photos de signalement
            # (jamais publiques, voir plus haut).
            is_public = True
        else:
            is_public = row.status == ContentStatus.published
            if not is_public:
                # Le lien signé n'est accepté que tant que le contenu est encore un brouillon (aperçu
                # avant décision, voir media_info) : une fois annulée/dépubliée, la décision doit
                # immédiatement couper l'accès, même à un lien émis juste avant son expiration.
                signed_ok = row.status == ContentStatus.draft and _signature_ok()
                if not signed_ok and not has_permission(user, "content:manage"):
                    raise not_found
    try:
        file = storage.absolute(path)
    except ValueError:
        raise not_found from None
    if not file.is_file():
        raise not_found
    # Pas "immutable" : un média (avatar, logo de partenaire, audio/vidéo d'un bulletin via
    # POST /bulletins/{id}/regenerate-media) peut être réécrit à la même URL. max-age borne le
    # risque de version périmée ; au-delà, le client revalide via ETag/Last-Modified (déjà posés
    # par FileResponse), ce qui reste rapide. "private" évite qu'un fichier non public (brouillon,
    # signalement) soit réutilisable par un autre utilisateur via un cache partagé (proxy/CDN).
    cache = "public, max-age=86400" if is_public else "private, max-age=3600"
    # "inline" : affichage direct dans le navigateur (ex. PDF dans un <iframe> du back-office) au lieu
    # du téléchargement par défaut que certains navigateurs appliquent sans cet en-tête explicite.
    return FileResponse(file, headers={"Cache-Control": cache, "Content-Disposition": "inline"})


# ============================================================== événements d'usage
@router.post("/events", status_code=status.HTTP_204_NO_CONTENT, tags=["Statistiques d'usage"])
def track_event(body: UsageEventIn, user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)):
    """À appeler par l'application quand un contenu est consulté (`view`), écouté (`play_audio`), regardé
    (`play_video`) ou partagé (`share`) : alimente les statistiques d'usage du back-office. Connexion facultative."""
    db.add(UsageEvent(user_id=user.id if user else None, content_type=body.content_type, content_id=body.content_id,
                      kind=body.kind, language=body.language))
    db.commit()


# ============================================================== appareils (notifications push)
@router.post("/me/devices", status_code=status.HTTP_204_NO_CONTENT, tags=["Profil"])
def register_device(body: DeviceRegister, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Enregistre le jeton Firebase (FCM) de l'appareil pour recevoir les notifications push.
    À appeler après chaque connexion et quand Firebase renouvelle le jeton."""
    existing = db.scalar(select(DeviceToken).where(DeviceToken.token == body.token))
    if existing:
        existing.user_id, existing.platform = user.id, body.platform
    else:
        db.add(DeviceToken(user_id=user.id, token=body.token, platform=body.platform))
    db.commit()


@router.delete("/me/devices", status_code=status.HTTP_204_NO_CONTENT, tags=["Profil"])
def unregister_device(body: DeviceUnregister | None = Body(default=None),
                       token: str | None = Query(default=None, min_length=10, include_in_schema=False),
                       user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Supprime le jeton de l'appareil (à appeler à la déconnexion). Jeton attendu dans le corps
    (`{"token": ...}`) ; l'ancien `?token=` en paramètre d'URL reste accepté pour ne pas casser une
    application mobile déjà déployée avec l'ancien contrat, mais ne doit plus être utilisé par un
    nouveau client (voir le rapport de vulnérabilité, point 6 -- donnée sensible dans une URL)."""
    device_token = (body.token if body else None) or token
    if not device_token:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Jeton d'appareil manquant.")
    row = db.scalar(select(DeviceToken).where(DeviceToken.token == device_token, DeviceToken.user_id == user.id))
    if row:
        db.delete(row)
        db.commit()

