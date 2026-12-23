from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import services
from ..config import get_settings
from ..db import get_db
from ..identifiers import classify_identifier
from ..models import PasswordResetCode, RefreshSession, Role, TwoFactorCode, User, UserStatus, VerificationCode, utcnow
from ..rbac import get_current_user, get_user_for_2fa_setup
from ..schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    LoginResponse,
    MessageResponse,
    RefreshRequest,
    RegisterRequest,
    ResendRequest,
    ResetPasswordRequest,
    TokenPair,
    TwoFactorEnableRequest,
    TwoFactorLoginRequest,
    TwoFactorSetupResponse,
    VerifyRequest,
)
from ..security import (
    TokenError,
    check_totp,
    codes_match,
    create_jwt,
    decode_jwt,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    hash_token,
    new_totp_secret,
    totp_uri,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["Authentification"])
audit = logging.getLogger("auth.audit")

INVALID_CREDENTIALS = HTTPException(status.HTTP_401_UNAUTHORIZED, "Identifiant ou mot de passe incorrect.")
INVALID_CODE = HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré.")


class RegisterResponse(BaseModel):
    user_id: str
    status: UserStatus
    verification_required: bool
    verification_channel: str | None
    message: str


# ============================================================== inscription
@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    """Inscription grand public : par téléphone (code SMS), e-mail (code par e-mail), les deux
    (un code par canal, chacun vérifiable indépendamment) ou compte local.

    Le rôle attribué est toujours `grand_public` ; les rôles internes sont créés par un administrateur.
    """
    s = get_settings()
    if services.find_conflicts(db, body.phone, body.email, body.username):
        raise HTTPException(status.HTTP_409_CONFLICT, "Un compte existe déjà avec cet identifiant.")

    channel = {"phone": "sms", "email": "email", "both": "both", "local": None}[body.method]
    if body.method == "local":
        account_status = UserStatus.active if s.local_account_auto_activate else UserStatus.pending
    else:
        account_status = UserStatus.pending  # activé après vérification du code

    user = User(
        phone=body.phone if body.method in ("phone", "both") else None,
        email=body.email if body.method in ("email", "both") else None,
        username=body.username if body.method == "local" else None,
        password_hash=hash_password(body.password),
        full_name=body.full_name,
        role=Role.grand_public,
        status=account_status,
        commune=body.commune,
        language=body.language,
    )
    user.notification_channels = services.default_channels(user.phone, user.email)
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Un compte existe déjà avec cet identifiant.") from None

    if channel == "both":
        services.issue_verification_code(db, user, "sms", respect_cooldown=False)
        services.issue_verification_code(db, user, "email", respect_cooldown=False)
        message = ("Compte créé. Saisissez le code reçu par SMS ou par e-mail pour l'activer "
                   "(l'autre canal pourra être confirmé plus tard).")
    elif channel:
        services.issue_verification_code(db, user, channel, respect_cooldown=False)
        message = "Compte créé. Saisissez le code reçu pour l'activer."
    elif account_status == UserStatus.pending:
        message = "Compte créé. Il sera utilisable après validation par un administrateur."
    else:
        message = "Compte créé et activé."
    return RegisterResponse(user_id=user.id, status=user.status, verification_required=channel is not None,
                            verification_channel=channel, message=message)


@router.post("/verify", response_model=MessageResponse)
def verify(body: VerifyRequest, db: Session = Depends(get_db)):
    """Valide le code reçu par SMS / e-mail et active le compte.

    Si le compte a reçu un code sur chaque canal (inscription par `both`), chaque canal se vérifie
    indépendamment avec son propre code : l'identifiant fourni (téléphone ou e-mail) détermine lequel.
    """
    s = get_settings()
    ident = classify_identifier(body.identifier)
    user = services.find_user(db, body.identifier) if ident and ident[0] != "username" else None
    row = None
    if user:
        channel = "sms" if ident[0] == "phone" else "email"
        row = db.scalar(select(VerificationCode).where(VerificationCode.user_id == user.id, VerificationCode.channel == channel,
                                                        VerificationCode.consumed.is_(False))
                        .order_by(VerificationCode.created_at.desc()).limit(1))
    if not user or not row or row.expires_at < utcnow():
        raise INVALID_CODE

    row.attempts += 1
    if row.attempts > s.verification_max_attempts:
        row.consumed = True
        db.commit()
        raise INVALID_CODE
    if not codes_match(body.code, row.code_hash):
        db.commit()
        raise INVALID_CODE

    row.consumed = True
    if row.channel == "sms":
        user.phone_verified = True
    else:
        user.email_verified = True
    if user.status == UserStatus.pending:
        user.status = UserStatus.active
    db.commit()
    audit.info("compte activé user=%s", user.id)
    return MessageResponse(message="Compte activé. Vous pouvez vous connecter.")


@router.post("/resend-code", response_model=MessageResponse, status_code=status.HTTP_202_ACCEPTED)
def resend_code(body: ResendRequest, db: Session = Depends(get_db)):
    """Renvoie un code. Réponse identique que le compte existe ou non (pas d'énumération de comptes).

    Fonctionne aussi sur un compte déjà actif si le canal visé par l'identifiant n'est pas encore
    vérifié (cas d'une inscription par `both` où l'autre canal reste à confirmer)."""
    ident = classify_identifier(body.identifier)
    user = services.find_user(db, body.identifier) if ident and ident[0] != "username" else None
    if user:
        channel = "sms" if ident[0] == "phone" else "email"
        verified = user.phone_verified if channel == "sms" else user.email_verified
        if user.status == UserStatus.pending or (user.status == UserStatus.active and not verified):
            services.issue_verification_code(db, user, channel)
    return MessageResponse(message="Si un code peut être envoyé pour cet identifiant, il vient de l'être.")


# ============================================================== mot de passe oublié
FORGOT_PASSWORD_MESSAGE = "Si un compte correspond à cet identifiant, un code de réinitialisation vient d'être envoyé."


@router.post("/forgot-password", response_model=MessageResponse, status_code=status.HTTP_202_ACCEPTED)
def forgot_password(body: ForgotPasswordRequest, db: Session = Depends(get_db)):
    """Démarre la réinitialisation : envoie un code par SMS ou e-mail (selon l'identifiant fourni).

    Réponse identique que le compte existe ou non, et quel que soit son état (pas d'énumération de
    comptes). Uniquement pour les comptes téléphone/e-mail : un compte local (identifiant seul,
    sans contact) n'a pas de canal pour recevoir un code."""
    ident = classify_identifier(body.identifier)
    user = services.find_user(db, body.identifier) if ident and ident[0] in ("phone", "email") else None
    if user and user.status == UserStatus.active:
        services.issue_password_reset_code(db, user, "sms" if ident[0] == "phone" else "email")
    return MessageResponse(message=FORGOT_PASSWORD_MESSAGE)


@router.post("/reset-password", response_model=MessageResponse)
def reset_password(body: ResetPasswordRequest, db: Session = Depends(get_db)):
    """Termine la réinitialisation : code reçu + nouveau mot de passe. Ferme toutes les sessions en cours."""
    ident = classify_identifier(body.identifier)
    user = services.find_user(db, body.identifier) if ident and ident[0] in ("phone", "email") else None
    row = None
    if user:
        channel = "sms" if ident[0] == "phone" else "email"
        row = db.scalar(select(PasswordResetCode).where(PasswordResetCode.user_id == user.id, PasswordResetCode.channel == channel,
                                                         PasswordResetCode.consumed.is_(False))
                        .order_by(PasswordResetCode.created_at.desc()).limit(1))
    if not user or not row or row.expires_at < utcnow():
        raise INVALID_CODE

    row.attempts += 1
    if row.attempts > get_settings().verification_max_attempts:
        row.consumed = True
        db.commit()
        raise INVALID_CODE
    if not codes_match(body.code, row.code_hash):
        db.commit()
        raise INVALID_CODE

    row.consumed = True
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    services.clear_failures(user)
    services.revoke_all_sessions(db, user.id)
    db.commit()
    audit.info("mot de passe réinitialisé user=%s", user.id)
    return MessageResponse(message="Mot de passe réinitialisé. Vous pouvez vous connecter.")


# ============================================================== connexion
@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """Connexion par téléphone, e-mail ou identifiant local + mot de passe.

    Selon le compte, la réponse contient soit les jetons (`tokens`), soit un `challenge_token` à
    échanger avec le code 2FA (`/auth/2fa/verify`) -- rôles qui l'exigent : administrateur, agent
    ANAM. Le code attendu est envoyé par e-mail, sauf pour un compte déjà configuré en TOTP (ex.
    compte technique d'automatisation), qui garde son appli d'authentification.
    """
    s = get_settings()
    services.ensure_ip_not_rate_limited(request)
    user = services.find_user(db, body.identifier)
    if user:
        services.ensure_not_locked(user)
    password_ok = verify_password(body.password, user.password_hash if user else None)
    if not user or not password_ok:
        if user:
            services.register_failure(db, user)
        services.register_ip_failure(request)
        audit.warning("échec de connexion identifiant=%s", body.identifier[:40])
        raise INVALID_CREDENTIALS

    if user.status == UserStatus.pending:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Compte non activé.")
    if user.status == UserStatus.disabled:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Compte désactivé.")

    services.clear_failures(user)
    if user.totp_enabled or user.role.value in s.roles_requiring_2fa:
        db.commit()
        if not user.totp_secret_enc:
            # Pas de TOTP configuré sur ce compte : code de connexion envoyé par e-mail -- plus
            # simple qu'une appli d'authentification pour les comptes humains du back-office. Les
            # comptes techniques déjà configurés en TOTP (ex. automatisation CITADEL) continuent
            # avec leur appli, inchangé.
            if not user.email:
                raise HTTPException(status.HTTP_409_CONFLICT, "La 2FA par e-mail nécessite une adresse "
                                    "e-mail sur ce compte : contactez un administrateur.")
            services.issue_two_factor_code(db, user)
        return LoginResponse(requires_2fa=True,
                             challenge_token=create_jwt(user.id, "2fa", s.challenge_token_minutes))

    audit.info("connexion user=%s", user.id)
    return LoginResponse(tokens=services.issue_tokens(db, user, request))


# ============================================================== 2FA
@router.post("/2fa/verify", response_model=TokenPair)
def two_factor_verify(body: TwoFactorLoginRequest, request: Request, db: Session = Depends(get_db)):
    """2e étape de connexion : échange le `challenge_token` + code contre les jetons.

    Le code attendu dépend du compte : TOTP (appli d'authentification) pour un compte déjà
    configuré ainsi, code reçu par e-mail sinon (cas par défaut pour les comptes humains)."""
    try:
        user_id = decode_jwt(body.challenge_token, "2fa")
    except TokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Challenge invalide ou expiré.") from None
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None or user.status != UserStatus.active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Challenge invalide ou expiré.")
    services.ensure_not_locked(user)

    if user.totp_secret_enc:
        step = check_totp(decrypt_secret(user.totp_secret_enc), body.code, user.totp_last_step)
        if step is None:
            services.register_failure(db, user)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Code 2FA incorrect.")
        user.totp_last_step = step
    else:
        row = db.scalar(select(TwoFactorCode).where(TwoFactorCode.user_id == user.id, TwoFactorCode.consumed.is_(False))
                        .order_by(TwoFactorCode.created_at.desc()).limit(1))
        if not row or row.expires_at < utcnow():
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Code 2FA incorrect ou expiré.")
        row.attempts += 1
        if row.attempts > get_settings().verification_max_attempts:
            row.consumed = True
            db.commit()
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Code 2FA incorrect ou expiré.")
        if not codes_match(body.code, row.code_hash):
            db.commit()
            services.register_failure(db, user)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Code 2FA incorrect ou expiré.")
        row.consumed = True
        user.totp_enabled = True

    services.clear_failures(user)
    audit.info("connexion 2FA user=%s", user.id)
    return services.issue_tokens(db, user, request)


@router.post("/2fa/setup", response_model=TwoFactorSetupResponse)
def two_factor_setup(user: User = Depends(get_user_for_2fa_setup), db: Session = Depends(get_db)):
    """Génère un secret TOTP (à scanner en QR code dans une application d'authentification).
    Opt-in explicite (ex. compte technique d'automatisation) : par défaut, un compte dont le rôle
    exige la 2FA utilise directement un code par e-mail, sans configuration préalable."""
    if user.totp_secret_enc:
        raise HTTPException(status.HTTP_409_CONFLICT, "La 2FA TOTP est déjà configurée sur ce compte.")
    secret = new_totp_secret()
    user.totp_secret_enc = encrypt_secret(secret)
    db.commit()
    account = user.email or user.username or user.phone
    return TwoFactorSetupResponse(secret=secret, otpauth_uri=totp_uri(secret, account))


@router.post("/2fa/enable", response_model=TokenPair)
def two_factor_enable(body: TwoFactorEnableRequest, request: Request,
                      user: User = Depends(get_user_for_2fa_setup), db: Session = Depends(get_db)):
    """Confirme la configuration avec un premier code, active la 2FA et ouvre la session."""
    if not user.totp_secret_enc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Appelez d'abord /auth/2fa/setup.")
    services.ensure_not_locked(user)
    step = check_totp(decrypt_secret(user.totp_secret_enc), body.code, user.totp_last_step)
    if step is None:
        services.register_failure(db, user)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Code 2FA incorrect.")
    user.totp_enabled = True
    user.totp_last_step = step
    services.clear_failures(user)
    audit.info("2FA activée user=%s", user.id)
    return services.issue_tokens(db, user, request)


# ============================================================== sessions
@router.post("/refresh", response_model=TokenPair)
def refresh(body: RefreshRequest, request: Request, db: Session = Depends(get_db)):
    """Renouvelle la session. Le refresh token est à usage unique (rotation) : le réutiliser
    après échange est traité comme un vol et ferme toutes les sessions du compte."""
    row = db.scalar(select(RefreshSession).where(RefreshSession.token_hash == hash_token(body.refresh_token)))
    invalid = HTTPException(status.HTTP_401_UNAUTHORIZED, "Session invalide ou expirée.")
    if row is None:
        raise invalid
    if row.revoked:
        services.revoke_all_sessions(db, row.user_id)
        db.commit()
        audit.warning("réutilisation d'un refresh token user=%s : sessions révoquées", row.user_id)
        raise invalid
    user = db.scalar(select(User).where(User.id == row.user_id))
    if row.expires_at < utcnow() or user is None or user.status != UserStatus.active:
        raise invalid
    row.revoked = True
    return services.issue_tokens(db, user, request)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(body: RefreshRequest, db: Session = Depends(get_db)):
    """Termine la session correspondant à ce refresh token (idempotent)."""
    row = db.scalar(select(RefreshSession).where(RefreshSession.token_hash == hash_token(body.refresh_token)))
    if row:
        row.revoked = True
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Termine toutes les sessions du compte, sur tous les appareils."""
    services.revoke_all_sessions(db, user.id)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
