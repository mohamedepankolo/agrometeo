"""generate_generic_bulletin.py — pour un bulletin dont le texte français est déjà extrait et
assemblé par un parseur de type (backend/app/scraping/parsers/*.py), génère les 3 audios
(FR/EN/mooré) et les 3 vidéos correspondantes, avec une image fixe affichée du début à la fin.

Contrairement à `generate_bulletin_all.py` (format décadaire, cartes extraites du PDF, vidéo
découpée en segments par section), ce module ne fait AUCUNE hypothèse de structure sur le texte :
il reçoit directement la narration finale (`narration_fr`) et ne fait que traduire + synthétiser +
assembler une vidéo à une seule image, comme `generate_alert_all.py` -- mais sans passer par
`alert_parser` (les alertes ont leur propre schéma situation/évolution/risques/conseils, qui ne
correspond pas aux autres types de bulletins)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from french_tts import tts_english, tts_french, translate_long_fr_to_english
from moore_client import translate_long_fr_to_moore, tts_moore_long

_TARGET_WIDTH = 1280


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _make_video(image_path: Path, audio_path: Path, out_path: Path) -> None:
    _run([
        "ffmpeg", "-y", "-loop", "1", "-i", str(image_path), "-i", str(audio_path),
        "-c:v", "libx264", "-tune", "stillimage", "-c:a", "aac", "-b:a", "192k",
        "-pix_fmt", "yuv420p", "-vf", f"scale={_TARGET_WIDTH}:-2", "-shortest", str(out_path),
    ])


def generate_generic_bulletin_all(narration_fr: str, image_path: str, out_dir: str | None = None,
                                  stem: str = "bulletin") -> dict:
    image_path = Path(image_path)
    out_dir = Path(out_dir) if out_dir else image_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    result: dict = {"text_fr": narration_fr}

    # Anglais (MyMemory à quota) et mooré (API CITADEL, réseau externe) : on livre quand même le
    # français si l'un des deux échoue, et on le signale dans result["skipped"] (même convention
    # que generate_bulletin_all.py / generate_alert_all.py).
    try:
        result["text_en"] = translate_long_fr_to_english(narration_fr)
    except Exception as exc:  # noqa: BLE001
        result.setdefault("skipped", {})["en"] = f"{type(exc).__name__}: {exc}"[:300]

    try:
        result["text_mos"] = translate_long_fr_to_moore(narration_fr)
    except Exception as exc:  # noqa: BLE001
        result.setdefault("skipped", {})["mos"] = f"{type(exc).__name__}: {exc}"[:300]

    audio_by_lang = {}
    tts = {"fr": tts_french, "en": tts_english, "mos": tts_moore_long}
    for lang, path in (("fr", out_dir / f"{stem}_fr.mp3"), ("en", out_dir / f"{stem}_en.mp3"), ("mos", out_dir / f"{stem}_mos.wav")):
        if f"text_{lang}" not in result:
            continue
        tts[lang](result[f"text_{lang}"], out_path=str(path))
        audio_by_lang[lang] = path
        result[f"audio_{lang}"] = path

    for lang, audio in audio_by_lang.items():
        video_path = out_dir / f"{stem}_{lang}.mp4"
        _make_video(image_path, audio, video_path)
        result[f"video_{lang}"] = video_path

    return result


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if len(sys.argv) < 3:
        print("Usage : python generate_generic_bulletin.py <texte_fr.txt> <image.jpg> [dossier_sortie]")
        sys.exit(1)

    text_fr = Path(sys.argv[1]).read_text(encoding="utf-8")
    out_dir_arg = sys.argv[3] if len(sys.argv) > 3 else None
    result = generate_generic_bulletin_all(text_fr, sys.argv[2], out_dir_arg)

    print("FR :", result["text_fr"])
    print("EN :", result.get("text_en", "(indisponible)"))
    print("MOS:", result.get("text_mos", "(indisponible)"))
    for key in ("audio_fr", "audio_en", "audio_mos", "video_fr", "video_en", "video_mos"):
        if key in result:
            print(f"{key:10s} -> {result[key]}")
    if "skipped" in result:
        print("Non générés :", result["skipped"])
