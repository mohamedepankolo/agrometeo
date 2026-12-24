from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import notifications, services, storage
from ..config import get_settings
from ..db import get_db
from ..geolocation import find_commune_for_point
from ..models import User, VerificationCode, utcnow
from ..models_content import DeviceToken
from ..rbac import get_current_user
from ..schemas import (
    EmailAdd,
    LocationIn,
    LocationSuggestionOut,
    MessageResponse,
    PasswordChange,
    PhoneAdd,
    ProfileUpdate,
    UserOut,
    VerifyContactRequest,
)
from ..security import codes_match, hash_password, verify_password

router = APIRouter(prefix="/me", tags=["Profil"])


@router.get("", response_model=UserOut)
def get_me(user: User = Depends(get_current_user)):
    return user


@router.patch("", response_model=UserOut)
def update_me(body: ProfileUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Met à jour le nom, la commune, la langue préférée et le mode de réception des alertes."""
    data = body.model_dump(exclude_unset=True)
    channels = data.get("notification_channels")
    if channels is not None:
        values = {c.value if hasattr(c, "value") else c for c in channels}
        if "sms" in values and not user.phone:
            raise HTTPException(422, "Le canal SMS nécessite un numéro de téléphone sur le compte.")
        if "email" in values and not user.email:
            raise HTTPException(422, "Le canal e-mail nécessite une adresse e-mail sur le compte.")
        data["notification_channels"] = sorted(values)
    for field, value in data.items():
        setattr(user, field, value)
    db.commit()
    return user


@router.post("/location", response_model=LocationSuggestionOut)
def report_location(body: LocationIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """À appeler par l'application (avec l'accord de l'utilisateur pour la localisation) pour
    détecter sa commune actuelle. Ne change jamais `commune` automatiquement : si elle diffère de
    celle enregistrée, une notification push est envoyée pour proposer le changement (confirmé par
    l'utilisateur via PATCH /me) -- une seule fois par commune détectée tant qu'elle ne change pas,
    pour ne pas notifier à chaque appel si l'utilisateur reste en bordure de commune ou voyage."""
    zone = find_commune_for_point(db, body.latitude, body.longitude)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucune commune de référence trouvée.")

    if zone.name == user.commune:
        if user.last_suggested_commune is not None:
            user.last_suggested_commune = None
            db.commit()
        return LocationSuggestionOut(detected_commune=zone.name, current_commune=user.commune, suggested=False)

    if zone.name == user.last_suggested_commune:
        return LocationSuggestionOut(detected_commune=zone.name, current_commune=user.commune, suggested=False)

    user.last_suggested_commune = zone.name
    db.commit()
    sent = False
    if "push" in (user.notification_channels or []):
        for token in db.scalars(select(DeviceToken.token).where(DeviceToken.user_id == user.id)):
            try:
                notifications.send_commune_suggestion(token, zone.name)
                sent = True
            except notifications.InvalidRecipient:
                db.execute(delete(DeviceToken).where(DeviceToken.token == token))
                db.commit()
    return LocationSuggestionOut(detected_commune=zone.name, current_commune=user.commune, suggested=sent)


@router.post("/avatar", response_model=UserOut)
def upload_avatar(file: UploadFile = File(description="Photo de profil (JPEG ou PNG)"),
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Remplace la photo de profil. Taille et type réel du fichier vérifiés (pas seulement l'extension,
    cf. storage.save_upload) -- la précédente photo est écrasée, jamais accumulée."""
    saved = storage.save_upload(file, storage.content_dir("avatars", user.id), "avatar", "image")
    user.avatar_path = storage.rel(saved)
    db.commit()
    return user


@router.delete("/avatar", response_model=UserOut)
def delete_avatar(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Retire la photo de profil (repli sur l'avatar par défaut côté app)."""
    if user.avatar_path:
        storage.absolute(user.avatar_path).unlink(missing_ok=True)
        user.avatar_path = None
        db.commit()
    return user


@router.post("/phone", response_model=UserOut)
def add_phone(body: PhoneAdd, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Ajoute un numéro de téléphone au compte (en complément de l'e-mail, par ex.) et envoie un
    code SMS à confirmer via `/me/verify-contact`. Refusé si le compte a déjà un téléphone."""
    if user.phone:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce compte a déjà un numéro de téléphone.")
    if services.find_conflicts(db, body.phone, None, None):
        raise HTTPException(status.HTTP_409_CONFLICT, "Un compte existe déjà avec ce numéro.")
    user.phone = body.phone
    user.phone_verified = False
    db.commit()
    services.issue_verification_code(db, user, "sms", respect_cooldown=False)
    return user


@router.post("/email", response_model=UserOut)
def add_email(body: EmailAdd, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Ajoute une adresse e-mail au compte (en complément du téléphone, par ex.) et envoie un
    code e-mail à confirmer via `/me/verify-contact`. Refusé si le compte a déjà une adresse e-mail."""
    if user.email:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce compte a déjà une adresse e-mail.")
    if services.find_conflicts(db, None, body.email, None):
        raise HTTPException(status.HTTP_409_CONFLICT, "Un compte existe déjà avec cette adresse.")
    user.email = body.email
    user.email_verified = False
    db.commit()
    services.issue_verification_code(db, user, "email", respect_cooldown=False)
    return user


@router.post("/verify-contact", response_model=UserOut)
def verify_contact(body: VerifyContactRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Confirme le code reçu pour le canal donné (après `/me/phone` ou `/me/email`, ou pour finir
    de vérifier le second canal fourni à l'inscription par `both`)."""
    row = db.scalar(select(VerificationCode).where(VerificationCode.user_id == user.id, VerificationCode.channel == body.channel,
                                                    VerificationCode.consumed.is_(False))
                    .order_by(VerificationCode.created_at.desc()).limit(1))
    if not row or row.expires_at < utcnow():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré.")

    row.attempts += 1
    if row.attempts > get_settings().verification_max_attempts:
        row.consumed = True
        db.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré.")
    if not codes_match(body.code, row.code_hash):
        db.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré.")

    row.consumed = True
    if body.channel == "sms":
        user.phone_verified = True
    else:
        user.email_verified = True
    db.commit()
    return user


@router.post("/password", response_model=MessageResponse)
def change_password(body: PasswordChange, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Change le mot de passe et ferme toutes les sessions (reconnexion nécessaire)."""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Mot de passe actuel incorrect.")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    services.revoke_all_sessions(db, user.id)
    db.commit()
    return MessageResponse(message="Mot de passe modifié. Reconnectez-vous.")
