"""Stockage local des fichiers (PDF, images, audios, vidéos). Les chemins en base sont RELATIFS
à STORAGE_DIR, pour pouvoir déplacer le dossier (ou passer plus tard à un stockage objet)."""

from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from .config import get_settings

_MAGIC = {
    "pdf": [b"%PDF"],
    "image": [b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"],  # JPEG, PNG
}
_EXT = {b"\xff\xd8\xff": ".jpg", b"\x89PNG\r\n\x1a\n": ".png", b"%PDF": ".pdf"}

# Message vocal d'un signalement : contrairement à PDF/image, la signature n'est pas forcément au
# tout début du fichier (ex. m4a/MP4 : "ftyp" à l'octet 4) -- (décalage, signature, extension).
_AUDIO_SIGS: list[tuple[int, bytes, str]] = [
    (0, b"ID3", ".mp3"),
    (0, b"\xff\xfb", ".mp3"),
    (0, b"\xff\xf3", ".mp3"),
    (0, b"\xff\xf2", ".mp3"),
    (0, b"\xff\xf1", ".aac"),
    (0, b"\xff\xf9", ".aac"),
    (4, b"ftyp", ".m4a"),
]


def root() -> Path:
    p = Path(get_settings().storage_dir).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def content_dir(kind: str, content_id: str) -> Path:
    d = root() / kind / content_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def rel(path: Path) -> str:
    return path.resolve().relative_to(root()).as_posix()


def absolute(rel_path: str) -> Path:
    p = (root() / rel_path).resolve()
    if root() not in p.parents:
        raise ValueError("chemin hors du stockage")
    return p


def media_url(rel_path: str | None) -> str | None:
    if not rel_path:
        return None
    return f"{get_settings().public_base_url.rstrip('/')}/media/{rel_path}"


def _media_signature(rel_path: str, expires: int) -> str:
    secret = get_settings().jwt_secret.encode()
    return hmac.new(secret, f"{rel_path}:{expires}".encode(), hashlib.sha256).hexdigest()


def signed_media_url(rel_path: str | None, ttl_seconds: int = 3600) -> str | None:
    """Comme `media_url`, mais avec une signature qui expire (`ttl_seconds`, 1h par défaut) -- pour un
    fichier qui n'est jamais public (ex. photo/vocal d'un signalement) : le lien se suffit à lui-même
    dans une balise <img>/<audio>, sans en-tête `Authorization` (impossible à poser sur ces balises)."""
    if not rel_path:
        return None
    expires = int(time.time()) + ttl_seconds
    sig = _media_signature(rel_path, expires)
    return f"{media_url(rel_path)}?exp={expires}&sig={sig}"


def verify_media_signature(rel_path: str, expires: int, sig: str) -> bool:
    if expires < int(time.time()):
        return False
    return hmac.compare_digest(_media_signature(rel_path, expires), sig)


def save_upload(upload: UploadFile, dest_dir: Path, basename: str, expected: str, max_mb: int | None = None,
                strip_exif: bool = False) -> Path:
    """Enregistre un fichier envoyé après avoir vérifié sa taille et son type réel (pas seulement
    l'extension). `max_mb` remplace la limite globale (`max_upload_mb`) pour ce seul appel, utile pour
    un type de contenu avec une limite propre (ex. photo de signalement, 5 Mo). `strip_exif=True`
    ré-encode une image JPEG/PNG sans ses métadonnées EXIF (position GPS du téléphone, notamment --
    sensible pour la photo d'un signalement, dont l'auteur peut vouloir rester discret)."""
    limit = (max_mb or get_settings().max_upload_mb) * 1024 * 1024
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            f"Fichier trop volumineux (max {max_mb or get_settings().max_upload_mb} Mo).")
    if expected == "audio":
        ext = next((e for off, sig, e in _AUDIO_SIGS if data[off:off + len(sig)] == sig), None)
        if ext is None:
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                "Le fichier doit être un M4A, AAC ou MP3 valide.")
    else:
        magic = next((m for m in _MAGIC[expected] if data.startswith(m)), None)
        if magic is None:
            label = "PDF" if expected == "pdf" else "JPEG ou PNG"
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"Le fichier doit être un {label} valide.")
        ext = _EXT[magic]
        if strip_exif and expected == "image":
            data = _reencode_without_exif(data) or data
    dest = dest_dir / f"{basename}{ext}"
    for old in dest_dir.glob(f"{basename}.*"):
        old.unlink(missing_ok=True)
    dest.write_bytes(data)
    return dest


def _reencode_without_exif(data: bytes) -> bytes | None:
    """Renvoie `data` ré-encodé sans métadonnées, ou None si la ré-écriture échoue (image corrompue,
    format inattendu) -- l'appelant garde alors l'original plutôt que de faire échouer l'envoi pour
    un nettoyage best-effort."""
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(data))
        img.load()
        out = io.BytesIO()
        img.save(out, format=img.format)
        return out.getvalue()
    except Exception:  # noqa: BLE001 -- nettoyage best-effort, jamais bloquant
        return None
