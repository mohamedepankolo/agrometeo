from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from .identifiers import is_valid_username, normalize_phone
from .models import Channel, Language, Role, UserStatus
from .seed import all_commune_names

Password = Field(min_length=8, max_length=128)


def _check_commune(v: str | None) -> str | None:
    if v is not None and v not in all_commune_names():
        raise ValueError("Commune inconnue (voir GET /config pour la liste des 351 communes valides).")
    return v


class _Identity(BaseModel):
    """Champs d'identification partagés par l'inscription et la création de compte interne."""

    phone: str | None = None
    email: EmailStr | None = None
    username: str | None = None

    @field_validator("phone")
    @classmethod
    def _phone(cls, v):
        if v is None:
            return v
        n = normalize_phone(v)
        if not n:
            raise ValueError("Numéro de téléphone invalide (format international ou 8 chiffres burkinabè).")
        return n

    @field_validator("username")
    @classmethod
    def _username(cls, v):
        if v is None:
            return v
        if not is_valid_username(v):
            raise ValueError("Identifiant : 3 à 32 caractères (lettres, chiffres, . _ -), avec au moins une lettre.")
        return v.lower()

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return v.lower() if v else v


class RegisterRequest(_Identity):
    method: Literal["phone", "email", "both", "local"]
    password: str = Password
    full_name: str = Field(min_length=1, max_length=120, description="Au moins un nom/prénom -- obligatoire.")
    commune: str | None = None
    language: Language = Language.fr

    _commune = field_validator("commune")(_check_commune)

    @field_validator("full_name")
    @classmethod
    def _full_name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("Le nom (full_name) est obligatoire.")
        return v

    @model_validator(mode="after")
    def _required_field(self):
        if self.method == "both":
            if not (self.phone and self.email):
                raise ValueError("Les champs 'phone' et 'email' sont obligatoires pour une inscription par 'both'.")
            return self
        field = {"phone": "phone", "email": "email", "local": "username"}[self.method]
        if not getattr(self, field):
            raise ValueError(f"Le champ '{field}' est obligatoire pour une inscription par '{self.method}'.")
        return self


class VerifyRequest(BaseModel):
    identifier: str
    code: str = Field(pattern=r"^\d{6}$")


class ResendRequest(BaseModel):
    identifier: str


class ForgotPasswordRequest(BaseModel):
    identifier: str


class ResetPasswordRequest(BaseModel):
    identifier: str
    code: str = Field(pattern=r"^\d{6}$")
    new_password: str = Password


class LoginRequest(BaseModel):
    identifier: str
    password: str


class TwoFactorLoginRequest(BaseModel):
    challenge_token: str
    code: str = Field(pattern=r"^\d{6}$")


class TwoFactorEnableRequest(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # secondes de validité du access_token
    must_change_password: bool = False


class LoginResponse(BaseModel):
    """Trois cas exclusifs : jetons (connexion terminée), challenge 2FA, ou configuration 2FA à faire."""

    tokens: TokenPair | None = None
    requires_2fa: bool = False
    challenge_token: str | None = None
    requires_2fa_setup: bool = False
    setup_token: str | None = None


class TwoFactorSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str  # à afficher en QR code côté application


class MessageResponse(BaseModel):
    message: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    phone: str | None
    email: str | None
    username: str | None
    full_name: str | None
    avatar_url: str | None
    role: Role
    status: UserStatus
    phone_verified: bool
    email_verified: bool
    commune: str | None
    language: Language
    notification_channels: list[Channel]
    totp_enabled: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None


class ProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    commune: str | None = None
    language: Language | None = None
    notification_channels: list[Channel] | None = None

    _commune = field_validator("commune")(_check_commune)


class LocationIn(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class LocationSuggestionOut(BaseModel):
    detected_commune: str
    current_commune: str | None
    suggested: bool = Field(description="True si une notification push vient d'être envoyée pour "
                                        "proposer ce changement de commune (voir POST /me/location).")


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Password


class PhoneAdd(BaseModel):
    phone: str

    @field_validator("phone")
    @classmethod
    def _phone(cls, v):
        n = normalize_phone(v)
        if not n:
            raise ValueError("Numéro de téléphone invalide (format international ou 8 chiffres burkinabè).")
        return n


class EmailAdd(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _lower(cls, v):
        return v.lower()


class VerifyContactRequest(BaseModel):
    channel: Literal["sms", "email"]
    code: str = Field(pattern=r"^\d{6}$")


class InternalAccountCreate(_Identity):
    """Création d'un compte agent / administrateur / etc. par un administrateur. `password` facultatif :
    absent, un mot de passe provisoire est généré et envoyé par e-mail (ou SMS si seulement un
    téléphone) -- voir `credentials_channel` dans la réponse. Changement obligatoire à la 1re connexion."""

    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: Role
    full_name: str | None = Field(default=None, max_length=120)
    commune: str | None = None

    _commune = field_validator("commune")(_check_commune)

    @model_validator(mode="after")
    def _one_identifier(self):
        if not (self.phone or self.email or self.username):
            raise ValueError("Fournir au moins un identifiant : phone, email ou username.")
        if self.password is None and not (self.phone or self.email):
            raise ValueError("Sans phone ni email pour envoyer un mot de passe provisoire, "
                            "fournissez un password explicite.")
        return self


class InternalAccountOut(UserOut):
    credentials_channel: Literal["email", "sms"] | None = Field(
        default=None, description="Canal par lequel le mot de passe provisoire a été envoyé (absent "
                                  "si un password a été fourni explicitement à la création).")


class RoleChange(BaseModel):
    role: Role


class UserList(BaseModel):
    total: int
    items: list[UserOut]


class CommuneStat(BaseModel):
    commune: str
    users: int
