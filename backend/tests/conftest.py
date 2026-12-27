import os
import shutil
import tempfile
import types
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="anam_auth_test_")
os.environ.update(
    ENV="test",
    JWT_SECRET="test-secret-" + "x" * 40,
    DATABASE_URL=f"sqlite:///{Path(_TMP, 'test.db').as_posix()}",
    LOGIN_MAX_FAILURES="3",
    VERIFICATION_RESEND_SECONDS="0",
    VERIFICATION_MAX_ATTEMPTS="3",
    STORAGE_DIR=str(Path(_TMP, "storage")),
    API_DOCS_ENABLED="true",
)

import pyotp  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db as dbmod  # noqa: E402
from app import media_jobs, notifications, security  # noqa: E402
from app.main import app  # noqa: E402
from app import module1_bridge  # noqa: E402
from app.models import Language, Role, User, UserStatus  # noqa: E402
from app.seed import seed_reference_data  # noqa: E402

PASSWORD = "MotDePasse1"


class Clock:
    """Horloge contrôlée pour la 2FA (un code TOTP ne peut servir qu'une fois par pas de 30 s)."""

    def __init__(self):
        self.t = 1_800_000_000.0

    def advance(self, seconds: float = 30):
        self.t += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(security, "time", types.SimpleNamespace(time=lambda: c.t))
    return c


@pytest.fixture(autouse=True)
def fresh_db():
    # La génération média tourne sur des threads démons dédiés, indépendants du cycle de la requête
    # (voir media_jobs.py) : un job encore en cours à la fin d'un test pourrait sinon continuer à
    # écrire en base pendant que le test SUIVANT a déjà fait `drop_all`/`init_db` ci-dessous.
    media_jobs.wait_idle()
    dbmod.Base.metadata.drop_all(dbmod.get_engine())
    dbmod.init_db()
    seeder = dbmod.new_session()
    seed_reference_data(seeder)
    seeder.close()
    shutil.rmtree(Path(_TMP, "storage"), ignore_errors=True)
    notifications.OUTBOX.clear()


def _fake_media(out_dir, stem):
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for lang in ("fr", "en", "mos"):
        audio, video = out_dir / f"{stem}_{lang}.mp3", out_dir / f"{stem}_{lang}.mp4"
        audio.write_bytes(b"AUDIO-" + lang.encode())
        video.write_bytes(b"VIDEO-" + lang.encode())
        files[lang] = {"audio": audio, "video": video}
    return {"texts": {"fr": "Texte français lu.", "en": "English text read.", "mos": "Texte moore lu."}, "files": files}


@pytest.fixture(autouse=True)
def no_external_services(monkeypatch):
    """Aucun test n'appelle CITADEL, MyMemory, Edge TTS ou ffmpeg : la génération de médias est simulée."""
    monkeypatch.setattr(module1_bridge, "generate_alert_media", lambda image, text, out: _fake_media(out, "alerte"))
    monkeypatch.setattr(module1_bridge, "generate_bulletin_media", lambda pdf, out: _fake_media(out, "bulletin"))
    monkeypatch.setattr(module1_bridge, "generate_generic_bulletin_media", lambda narration, out: _fake_media(out, "bulletin"))
    monkeypatch.setattr(module1_bridge, "translate", lambda text, lang: f"[{lang}] {text}")
    monkeypatch.setattr(module1_bridge, "transcribe_moore", lambda audio_path: "[transcription simulee]")

    def _fake_tts(text, out_path):
        Path(out_path).write_bytes(b"FAKE-WAV")
        return Path(out_path)

    monkeypatch.setattr(module1_bridge, "tts_moore", _fake_tts)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def db():
    session = next(dbmod.get_db())
    yield session
    session.close()


@pytest.fixture
def make_user(db):
    def _make(role=Role.grand_public, *, email=None, phone=None, username=None, status=UserStatus.active,
              commune=None, password=PASSWORD, channels=("push",), language=Language.fr,
              phone_verified=None, email_verified=None):
        # Par défaut, un contact fourni est considéré vérifié (comme un vrai compte actif) ; un test qui
        # veut spécifiquement un canal non vérifié passe phone_verified=False / email_verified=False.
        user = User(email=email, phone=phone, username=username, password_hash=security.hash_password(password),
                    role=role, status=status, commune=commune, notification_channels=list(channels), language=language,
                    phone_verified=bool(phone) if phone_verified is None else phone_verified,
                    email_verified=bool(email) if email_verified is None else email_verified)
        db.add(user)
        db.commit()
        return user

    return _make


class Session:
    """Connexion complète d'un compte (gère la 2FA), avec l'en-tête d'autorisation prêt à l'emploi."""

    def __init__(self, client, clock):
        self.client, self.clock = client, clock
        self.secrets = {}

    def login(self, identifier, password=PASSWORD):
        r = self.client.post("/auth/login", json={"identifier": identifier, "password": password})
        assert r.status_code == 200, r.text
        body = r.json()
        if body["requires_2fa"]:
            if identifier in self.secrets:
                # Compte ayant opté pour TOTP (cf. test dédié) : code généré, pas envoyé par e-mail.
                self.clock.advance()
                code = pyotp.TOTP(self.secrets[identifier]).at(self.clock.t)
            else:
                # Cas par défaut : code de connexion envoyé par e-mail.
                code = notifications.OUTBOX[-1]["message"].split("est ")[1][:6]
            r = self.client.post("/auth/2fa/verify", json={"challenge_token": body["challenge_token"], "code": code})
            assert r.status_code == 200, r.text
            return r.json()
        return body["tokens"]

    def headers(self, identifier, password=PASSWORD):
        return {"Authorization": f"Bearer {self.login(identifier, password)['access_token']}"}


@pytest.fixture
def session(client, clock):
    return Session(client, clock)


ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "module1" / "samples"


@pytest.fixture
def staff(make_user, session):
    """Renvoie les en-têtes d'autorisation d'un compte du rôle demandé (2FA comprise), créé à la demande."""
    cache = {}

    def _staff(role=Role.agent_anam):
        if role not in cache:
            email = f"{role.value}@anam.bf"
            make_user(role, email=email)
            cache[role] = session.headers(email)
            notifications.OUTBOX.clear()  # la connexion envoie un code 2FA par e-mail : bruit hors sujet ici
        return cache[role]

    return _staff
