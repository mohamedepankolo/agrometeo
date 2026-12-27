"""tools.py — traduction, synthèse vocale et transcription mooré à la demande, pour un texte ou
un audio quelconque (pas liés à une entité de contenu existante, contrairement à `POST
/advisories/{id}/translate` ou `/reference/prevention/{id}/translate`).

Les identifiants CITADEL (compte de traduction, jeton du service parole) restent côté serveur
(`module1_bridge`/`config`) : jamais transmis au client, pour ne pas les exposer au back-office
ou à l'app mobile."""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import module1_bridge as bridge
from ..rbac import get_current_user, require_permission

router = APIRouter(prefix="/tools", tags=["Outils (traduction / transcription)"])

_auth = [Depends(require_permission("content:manage"))]
# /translate est appele par l'app mobile pour traduire du contenu a la volee pour l'utilisateur
# final (pas seulement par le staff) : connexion requise pour eviter qu'un appel anonyme depuis
# Internet consomme le quota CITADEL, mais pas de permission de gestion de contenu particuliere.
_any_user = [Depends(get_current_user)]


class TranslateIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    target_lang: Literal["en", "mos"] = "mos"


class TranslateOut(BaseModel):
    translation: str


class TranscribeOut(BaseModel):
    transcription: str


class TtsIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000, description="Texte déjà en mooré (pas du français).")


@router.post("/translate", response_model=TranslateOut, dependencies=_any_user)
def translate_text(body: TranslateIn):
    """Traduit un texte français libre vers l'anglais (MyMemory) ou le mooré (CITADEL/NLLB).
    Pas de limite pratique de longueur côté mooré : le texte est automatiquement découpé en
    segments traduisibles (cf. `moore_client.translate_long_fr_to_moore`). Résultat à faire
    relire par un locuteur avant diffusion."""
    try:
        return {"translation": bridge.translate(body.text, body.target_lang)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Service de traduction indisponible : {exc}") from None


@router.post("/tts", dependencies=_any_user, response_class=FileResponse)
def tts_text(body: TtsIn):
    """Synthèse vocale d'un texte déjà en mooré -> fichier audio .wav (CITADEL, service
    « parole »). Pour du français, appeler d'abord /tools/translate (target_lang=mos) : ce
    endpoint ne traduit pas, il attend du mooré en entrée."""
    tmp_path = Path(tempfile.gettempdir()) / f"tts_{uuid.uuid4().hex}.wav"
    try:
        bridge.tts_moore(body.text, tmp_path)
    except Exception as exc:  # noqa: BLE001
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Service de synthèse vocale indisponible : {exc}") from None
    return FileResponse(tmp_path, media_type="audio/wav", filename="tts.wav",
                         background=BackgroundTask(tmp_path.unlink, missing_ok=True))


@router.post("/transcribe", response_model=TranscribeOut, dependencies=_auth)
def transcribe_audio(file: UploadFile = File(description="Audio en mooré (wav, mp3, m4a, ogg...)")):
    """Transcrit un audio en mooré vers du texte mooré (ASR CITADEL, service « parole »)."""
    suffix = Path(file.filename or "audio").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(file.file.read())
        tmp_path = Path(tmp.name)
    try:
        return {"transcription": bridge.transcribe_moore(tmp_path)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Service de transcription indisponible : {exc}") from None
    finally:
        tmp_path.unlink(missing_ok=True)
