"""tools.py — synthèse vocale mooré à la demande, pour un texte déjà traduit (pas lié à une entité
de contenu existante, contrairement à `POST /advisories/{id}/translate` ou
`/reference/prevention/{id}/translate`).

Les identifiants CITADEL (jeton du service parole) restent côté serveur (`module1_bridge`/
`config`) : jamais transmis au client, pour ne pas les exposer au back-office ou à l'app mobile.

`/translate` et `/transcribe` ont existé ici un temps (traduction/transcription à la demande pour
l'app mobile) mais ont été retirés : les besoins réels (audios de guidage fixes, météo/alertes
parlées) sont désormais couverts par du contenu pré-généré (voir `media_jobs.py`,
`forecast_jobs.py`), pas par des appels à la volée. `bridge.translate` reste utilisé ailleurs
(`routers/advisories.py`, `routers/reference.py`, `media_jobs.py`) : seuls les endpoints
génériques ont disparu, pas la fonction."""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import module1_bridge as bridge
from ..rbac import get_current_user

router = APIRouter(prefix="/tools", tags=["Outils (synthèse vocale)"])

# Appelé par l'app mobile pour synthétiser un texte déjà en mooré : connexion requise pour éviter
# qu'un appel anonyme depuis Internet consomme le quota CITADEL, mais pas de permission de
# gestion de contenu particulière.
_any_user = [Depends(get_current_user)]


class TtsIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000, description="Texte déjà en mooré (pas du français).")


@router.post("/tts", dependencies=_any_user, response_class=FileResponse)
def tts_text(body: TtsIn):
    """Synthèse vocale d'un texte déjà en mooré -> fichier audio .wav (CITADEL, service
    « parole »). Le texte doit déjà être en mooré : ce endpoint ne traduit pas."""
    tmp_path = Path(tempfile.gettempdir()) / f"tts_{uuid.uuid4().hex}.wav"
    try:
        bridge.tts_moore(body.text, tmp_path)
    except Exception as exc:  # noqa: BLE001
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Service de synthèse vocale indisponible : {exc}") from None
    return FileResponse(tmp_path, media_type="audio/wav", filename="tts.wav",
                         background=BackgroundTask(tmp_path.unlink, missing_ok=True))
