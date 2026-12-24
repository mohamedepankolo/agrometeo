from __future__ import annotations

import logging
import shutil
from datetime import timedelta

from fastapi import HTTPException, Request, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from . import storage
from .config import get_settings
from .identifiers import classify_identifier
from .models import PasswordResetCode, RefreshSession, Role, TwoFactorCode, User, UserStatus, VerificationCode, utcnow
from .models_content import Advisory, Alert, Broadcast, Bulletin, Delivery, DeviceToken, ForecastRun, Report, UsageEvent
from .notifications import (
    send_account_credentials,
    send_new_report_notification,
    send_password_reset_code,
    send_report_reviewed,
    send_two_factor_code,
    send_verification_code,
)
from .schemas import TokenPair
from .security import (
    create_access_token,
    hash_code,
    hash_token,
    new_refresh_token,
    new_verification_code,
)

audit = logging.getLogger("auth.audit")


def find_user(db: Session, raw_identifier: str) -> User | None:
    ident = classify_identifier(raw_identifier)
    if ident is None:
        return None
    kind, value = ident
    return db.scalar(select(User).where(getattr(User, kind) == value))


def find_conflicts(db: Session, phone: str | None, email: str | None, username: str | None) -> bool:
    conds = [c for c in (User.phone == phone if phone else None,
                         User.email == email if email else None,
                         User.username == username if username else None) if c is not None]
    return bool(conds) and db.scalar(select(User.id).where(or_(*conds)).limit(1)) is not None


# ------------------------------------------------------------------ codes de vérification
def issue_verification_code(db: Session, user: User, channel: str, respect_cooldown: bool = True) -> bool:
    """Crée et envoie un code. Renvoie False si un code récent existe déjà (anti-spam SMS)."""
    s = get_settings()
    now = utcnow()
    if respect_cooldown:
        last = db.scalar(
            select(VerificationCode).where(VerificationCode.user_id == user.id, VerificationCode.channel == channel)
            .order_by(VerificationCode.created_at.desc()).limit(1)
        )
        if last and (now - last.created_at) < timedelta(seconds=s.verification_resend_seconds):
            return False

    db.execute(update(VerificationCode).where(VerificationCode.user_id == user.id, VerificationCode.channel == channel,
                                              VerificationCode.consumed.is_(False))
               .values(consumed=True))
    code = new_verification_code()
    db.add(VerificationCode(user_id=user.id, channel=channel, code_hash=hash_code(code),
                            expires_at=now + timedelta(minutes=s.verification_code_minutes)))
    db.commit()

    to = user.phone if channel == "sms" else user.email
    try:
        send_verification_code(channel, to, code, s.verification_code_minutes)
    except Exception:
        audit.exception("échec d'envoi du code (%s) user=%s", channel, user.id)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Envoi du code impossible, réessayez dans un instant.") from None
    return True


# ------------------------------------------------------------------ mot de passe oublié
def issue_password_reset_code(db: Session, user: User, channel: str) -> bool:
    """Crée et envoie un code de réinitialisation. Renvoie False si un code récent existe déjà (anti-spam)."""
    s = get_settings()
    now = utcnow()
    last = db.scalar(
        select(PasswordResetCode).where(PasswordResetCode.user_id == user.id, PasswordResetCode.channel == channel)
        .order_by(PasswordResetCode.created_at.desc()).limit(1)
    )
    if last and (now - last.created_at) < timedelta(seconds=s.verification_resend_seconds):
        return False

    db.execute(update(PasswordResetCode).where(PasswordResetCode.user_id == user.id, PasswordResetCode.channel == channel,
                                               PasswordResetCode.consumed.is_(False))
               .values(consumed=True))
    code = new_verification_code()
    db.add(PasswordResetCode(user_id=user.id, channel=channel, code_hash=hash_code(code),
                             expires_at=now + timedelta(minutes=s.verification_code_minutes)))
    db.commit()

    to = user.phone if channel == "sms" else user.email
    try:
        send_password_reset_code(channel, to, code, s.verification_code_minutes)
    except Exception:
        audit.exception("échec d'envoi du code de réinitialisation (%s) user=%s", channel, user.id)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Envoi du code impossible, réessayez dans un instant.") from None
    return True


# ------------------------------------------------------------------ 2FA par e-mail
def issue_two_factor_code(db: Session, user: User) -> bool:
    """Crée et envoie un code de connexion 2FA par e-mail (comptes sans TOTP configuré). Renvoie
    False si un code récent existe déjà (anti-spam : évite de renvoyer un mail à chaque tentative
    de connexion rapprochée) ; le code déjà émis reste valable."""
    s = get_settings()
    now = utcnow()
    last = db.scalar(
        select(TwoFactorCode).where(TwoFactorCode.user_id == user.id, TwoFactorCode.consumed.is_(False))
        .order_by(TwoFactorCode.created_at.desc()).limit(1)
    )
    if last and (now - last.created_at) < timedelta(seconds=s.verification_resend_seconds):
        return False

    db.execute(update(TwoFactorCode).where(TwoFactorCode.user_id == user.id, TwoFactorCode.consumed.is_(False))
               .values(consumed=True))
    code = new_verification_code()
    db.add(TwoFactorCode(user_id=user.id, code_hash=hash_code(code),
                         expires_at=now + timedelta(minutes=s.verification_code_minutes)))
    db.commit()

    try:
        send_two_factor_code(user.email, code, s.verification_code_minutes)
    except Exception:
        audit.exception("échec d'envoi du code 2FA user=%s", user.id)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Envoi du code 2FA impossible, réessayez dans un instant.") from None
    return True


# ------------------------------------------------------------------ verrouillage anti force brute
def ensure_not_locked(user: User) -> None:
    if user.locked_until and user.locked_until > utcnow():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Trop de tentatives : compte temporairement verrouillé.")


def register_failure(db: Session, user: User) -> None:
    s = get_settings()
    user.failed_logins += 1
    if user.failed_logins >= s.login_max_failures:
        user.locked_until = utcnow() + timedelta(minutes=s.login_lockout_minutes)
        user.failed_logins = 0
        audit.warning("compte verrouillé user=%s", user.id)
    db.commit()


def clear_failures(user: User) -> None:
    user.failed_logins = 0
    user.locked_until = None


# Compteur en mémoire (processus unique) : le verrouillage par compte ci-dessus ne protège pas contre
# un identifiant inexistant (jamais compté, voir appel conditionnel à register_failure) ni contre un
# même client visant des comptes différents. Clé = adresse IP, valeur = horodatages des échecs récents.
_ip_failures: dict[str, list] = {}


def _client_ip(request: Request) -> str:
    # sap-frontend (reverse proxy devant l'API) pose déjà X-Forwarded-For ; à défaut, IP directe.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "inconnue"


def ensure_ip_not_rate_limited(request: Request) -> None:
    s = get_settings()
    ip = _client_ip(request)
    window_start = utcnow() - timedelta(minutes=s.login_ip_window_minutes)
    recent = [t for t in _ip_failures.get(ip, []) if t > window_start]
    _ip_failures[ip] = recent
    if len(recent) >= s.login_ip_max_failures:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            "Trop de tentatives depuis cette adresse : réessayez plus tard.")


def register_ip_failure(request: Request) -> None:
    _ip_failures.setdefault(_client_ip(request), []).append(utcnow())


# ------------------------------------------------------------------ sessions
def issue_tokens(db: Session, user: User, request: Request | None = None) -> TokenPair:
    s = get_settings()
    refresh = new_refresh_token()
    ua = request.headers.get("user-agent", "")[:255] if request else None
    db.add(RefreshSession(user_id=user.id, token_hash=hash_token(refresh), user_agent=ua,
                          expires_at=utcnow() + timedelta(days=s.refresh_token_days)))
    user.last_login_at = utcnow()
    db.commit()
    return TokenPair(access_token=create_access_token(user.id), refresh_token=refresh,
                     expires_in=s.access_token_minutes * 60, must_change_password=user.must_change_password)


def revoke_all_sessions(db: Session, user_id: str) -> None:
    db.execute(update(RefreshSession).where(RefreshSession.user_id == user_id).values(revoked=True))


def delete_user(db: Session, user: User) -> None:
    """Supprime définitivement le compte (voir DELETE /admin/users/{id}) : ses données personnelles
    (signalements créés, fichiers compris, jetons d'appareil, codes de vérification/sessions) sont
    supprimées avec lui ; le contenu officiel dont il n'est que l'auteur (alertes, bulletins, avis,
    diffusions, runs de prévision) est conservé mais anonymisé (`created_by` -> null), de même pour
    les signalements d'autrui qu'il a seulement relus (`reviewed_by_id` -> null) et les statistiques
    d'usage (`UsageEvent.user_id` -> null) -- décisions confirmées avec l'ANAM."""
    if user.avatar_path:
        storage.absolute(user.avatar_path).unlink(missing_ok=True)

    # delete(Report) en SQL direct, pas db.delete(report) -- sans relationship() déclarée nulle part
    # dans ce projet (voir models.py/models_content.py), l'ordre de flush entre deux suppressions
    # d'objets ORM indépendants (Report puis User) n'est pas garanti et peut violer la contrainte de
    # clé étrangère si le flush de l'utilisateur part avant celui du signalement.
    for report_id in db.scalars(select(Report.id).where(Report.created_by_id == user.id)):
        shutil.rmtree(storage.content_dir("reports", report_id), ignore_errors=True)
    db.execute(delete(Report).where(Report.created_by_id == user.id))
    db.execute(update(Report).where(Report.reviewed_by_id == user.id).values(reviewed_by_id=None))

    db.execute(delete(DeviceToken).where(DeviceToken.user_id == user.id))
    db.execute(delete(VerificationCode).where(VerificationCode.user_id == user.id))
    db.execute(delete(TwoFactorCode).where(TwoFactorCode.user_id == user.id))
    db.execute(delete(PasswordResetCode).where(PasswordResetCode.user_id == user.id))
    db.execute(delete(RefreshSession).where(RefreshSession.user_id == user.id))

    for model in (Alert, Bulletin, Advisory, Broadcast, ForecastRun):
        db.execute(update(model).where(model.created_by == user.id).values(created_by=None))
    db.execute(update(Delivery).where(Delivery.user_id == user.id).values(user_id=None))
    db.execute(update(UsageEvent).where(UsageEvent.user_id == user.id).values(user_id=None))

    db.delete(user)
    db.commit()


def default_channels(phone: str | None, email: str | None) -> list[str]:
    channels = ["push"]
    if phone:
        channels.append("sms")
    if email:
        channels.append("email")
    return channels


def send_initial_credentials(user: User, password: str) -> str:
    """Envoie le mot de passe provisoire d'un compte interne par e-mail (prioritaire) ou SMS (si
    seulement un téléphone) ; renvoie le canal utilisé (`credentials_channel` de la réponse)."""
    channel = "email" if user.email else "sms"
    to = user.email if channel == "email" else user.phone
    identifier = user.email or user.phone or user.username
    try:
        send_account_credentials(channel, to, identifier, password)
    except Exception:
        audit.exception("échec d'envoi des identifiants (%s) user=%s", channel, user.id)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Compte créé mais l'envoi des identifiants a échoué, "
                                                          "réessayez de le communiquer manuellement.") from None
    return channel


def notify_report_author(user: User, message: str) -> None:
    """Prévient l'auteur d'un signalement traité, par e-mail ou SMS selon ses canaux choisis --
    jamais bloquant (une notification manquée ne doit pas faire échouer la vérification elle-même)."""
    if "email" in (user.notification_channels or []) and user.email:
        channel, to = "email", user.email
    elif "sms" in (user.notification_channels or []) and user.phone:
        channel, to = "sms", user.phone
    else:
        return
    try:
        send_report_reviewed(channel, to, message)
    except Exception:
        audit.exception("échec de notification de signalement (%s) user=%s", channel, user.id)


def notify_staff_new_report(db: Session, report: Report) -> None:
    """Prévient par e-mail tous les agents et administrateurs actifs (avec e-mail vérifié) qu'un
    nouveau signalement vient d'arriver -- toujours par e-mail, indépendamment des canaux choisis par
    le destinataire (il ne s'agit pas d'une préférence de diffusion de contenu mais d'une alerte
    opérationnelle interne). Jamais bloquant : un envoi manqué pour un destinataire ne doit ni faire
    échouer la création du signalement ni empêcher les autres destinataires d'être prévenus."""
    s = get_settings()
    link = f"{s.backoffice_base_url.rstrip('/')}/signalements/{report.id}" if s.backoffice_base_url else None
    summary = f"{report.type.value} ({report.severity.value}) - {report.commune}"
    staff = db.scalars(select(User).where(User.role.in_((Role.agent_anam, Role.administrateur)),
                                          User.status == UserStatus.active, User.email.is_not(None),
                                          User.email_verified.is_(True)))
    for user in staff:
        try:
            send_new_report_notification(user.email, summary, link)
        except Exception:
            audit.exception("échec de notification de nouveau signalement user=%s", user.id)
