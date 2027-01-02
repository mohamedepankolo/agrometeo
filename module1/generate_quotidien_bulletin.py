"""generate_quotidien_bulletin.py — bulletin-quotidien (réf. ANAM PR_02, scrapé via
backend/app/scraping/parsers/quotidien.py) : réutilise l'extraction des cartes du PDF
(bulletin_parser.extract_bulletin_images) comme le pipeline décadaire RECLIM
(generate_bulletin_all.py), au lieu de l'image fixe du pipeline générique
(generate_generic_bulletin.py) -- F1.4 s'applique aussi à ce type, le plus diffusé.

Contrairement au décadaire RECLIM, la narration est déjà extraite par le parseur du
type (`observed`/`forecast`, section "observé" absente sur l'édition de 18h) : pas de
re-parsing du texte ici, seulement son découpage en segments (un par carte) et sa
traduction section par section -- même découpage que bulletin_parser.bulletin_narration_fr_parts,
mais sans l'intro/l'outro mooré fixes de RECLIM (MOORE_INTRO/MOORE_OUTRO), pour ne pas
changer le texte lu par rapport au pipeline générique actuel, seulement les images."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from bulletin_parser import extract_bulletin_images
from french_tts import tts_english, tts_french, translate_long_fr_to_english
from generate_bulletin_video import _fitted_size, _make_segment, _run
from moore_client import translate_long_fr_to_moore, tts_moore_long

_AUDIO_EXT = {"fr": "mp3", "en": "mp3", "mos": "wav"}
_TARGET_WIDTH = 1280


def _tts_part(lang: str, text: str, out_path: Path) -> None:
    if lang == "fr":
        tts_french(text, out_path=str(out_path))
    elif lang == "en":
        tts_english(text, out_path=str(out_path))
    else:
        tts_moore_long(text, out_path=str(out_path))


def _translate_part(lang: str, text_fr: str) -> str:
    return translate_long_fr_to_english(text_fr) if lang == "en" else translate_long_fr_to_moore(text_fr)


def _concat(paths: list[Path], out_path: Path) -> None:
    list_path = out_path.parent / f".{out_path.stem}_list.txt"
    list_path.write_text("".join(f"file '{p.as_posix()}'\n" for p in paths), encoding="utf-8")
    try:
        _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path), "-c", "copy", str(out_path)])
    finally:
        list_path.unlink(missing_ok=True)


def _fr_parts(date_text: str | None, observed: str, forecast: str) -> list[tuple[str, str]]:
    """Même texte que quotidien.py (`narration_fr`), découpé par section au lieu de concaténé."""
    intro = f"Bulletin météorologique du Burkina Faso, {date_text}." if date_text else "Bulletin météorologique du Burkina Faso."
    if observed:
        return [("observee", f"{intro} Temps des dernières 24 heures : {observed}"),
                ("prevision", f"Prévisions : {forecast}")]
    return [("prevision", f"{intro} Prévisions : {forecast}")]


def generate_quotidien_bulletin_all(pdf_path: str, date_text: str | None, observed: str, forecast: str,
                                    out_dir: str | None = None) -> dict:
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir) if out_dir else pdf_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = pdf_path.stem

    fr_parts = _fr_parts(date_text, observed, forecast)
    has_observed = fr_parts[0][0] == "observee"

    parts_by_lang: dict[str, list[tuple[str, str]]] = {"fr": fr_parts}
    skipped: dict[str, str] = {}
    for lang in ("en", "mos"):
        try:
            parts_by_lang[lang] = [(name, _translate_part(lang, text)) for name, text in fr_parts]
        except Exception as exc:  # noqa: BLE001 -- même convention que generate_bulletin_all.py
            skipped[lang] = f"{type(exc).__name__}: {exc}"[:300]

    result: dict = {f"text_{lang}": " ".join(text for _, text in parts) for lang, parts in parts_by_lang.items()}
    if skipped:
        result["skipped"] = skipped

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)

        images = extract_bulletin_images(pdf_path, out_dir=tmp, expect_observed=has_observed)
        target_w, target_h = _fitted_size(images["carte_prevision"], _TARGET_WIDTH, 10_000)
        image_for_part = {"observee": images.get("carte_observee"), "prevision": images["carte_prevision"]}

        for lang, parts in parts_by_lang.items():
            ext = _AUDIO_EXT[lang]
            part_audio_paths, segment_video_paths = [], []

            for i, (name, text) in enumerate(parts):
                audio_path = tmp / f"{lang}_{i}_{name}.{ext}"
                _tts_part(lang, text, audio_path)
                part_audio_paths.append(audio_path)

                video_path = tmp / f"{lang}_{i}_{name}.mp4"
                _make_segment(image_for_part[name], audio_path, video_path, target_w, target_h, target_w, target_h)
                segment_video_paths.append(video_path)

            audio_out = out_dir / f"{stem}_{lang}.{ext}"
            _concat(part_audio_paths, audio_out)
            result[f"audio_{lang}"] = audio_out

            video_out = out_dir / f"{stem}_{lang}.mp4"
            _concat(segment_video_paths, video_out)
            result[f"video_{lang}"] = video_out

    return result


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if len(sys.argv) < 5:
        print("Usage : python generate_quotidien_bulletin.py <bulletin.pdf> <date_text|-> <observed> <forecast> [dossier_sortie]")
        sys.exit(1)

    date_arg = None if sys.argv[2] == "-" else sys.argv[2]
    out_dir_arg = sys.argv[5] if len(sys.argv) > 5 else None
    result = generate_quotidien_bulletin_all(sys.argv[1], date_arg, sys.argv[3], sys.argv[4], out_dir_arg)
    for key in ("audio_fr", "audio_en", "audio_mos", "video_fr", "video_en", "video_mos"):
        if key in result:
            print(f"{key:10s} -> {result[key]}")
    if "skipped" in result:
        print("Non générés :", result["skipped"])
